#!/usr/bin/env python3
"""Run a command against a throwaway emulator: make a `pba-` AVD, boot it headless, run the command, delete everything on every exit path.

Agent-made emulators were never deleted (about 13 GB left in ~/.android/avd on 10 November 2026). Every emulator an agent makes
goes through here, or does the same by hand: the name starts with `pba-`, and the AVD is deleted on exit, failure and signal included.

  python3 lab/pba_avd.py run --name pba-updrestore --port 5590 -- python3 lab/android-auth-lab/restore_test.py --serial emulator-5590 ...
  python3 lab/pba_avd.py list            # every AVD with its size, `pba-` ones marked; a .avd directory with no .ini is listed as an orphan
  python3 lab/pba_avd.py delete pba-foo  # a leftover `pba-` AVD (refuses any other name, and an AVD whose emulator is running)

`run` makes ~/.android/avd/<name>.ini and <name>.avd/config.ini by hand (avdmanager is not installed here) from a system image of the
SDK (`--api N` / `--image PACKAGE` pick an older one; default: the image installed first, android-37.2 google_apis_playstore_ps16k x86_64, 4 GB RAM, 1080 x 2400, no SD card,
6 GB data disk: --data-size 22G for the full APK), starts `emulator -avd NAME -port PORT -wipe-data -no-snapshot -no-window -no-audio
-no-boot-anim -gpu swiftshader_indirect`, waits for sys.boot_completed, runs the command with ANDROID_SERIAL=emulator-PORT, then asks the
emulator to exit (`adb emu kill`; SIGTERM then SIGKILL to its process group if it lingers) and deletes the AVD: `avdmanager delete avd -n NAME`
when avdmanager is found, else the .avd directory and the .ini file are removed directly. The command runs in its own process group: when it
ends (any status, a signal to this script, an error) every process left in that group gets SIGTERM, then SIGKILL after 5 s, before the
emulator is stopped. Only names matching `pba-[a-z0-9-]+` are ever deleted, and only when NAME.ini is a regular file (no symlink) whose
path= is NAME.avd, a real directory (else nothing is deleted, avdmanager is not called); the owner's AVDs and ~/Android/Sdk are never touched.
SIGINT, SIGTERM and SIGHUP are caught (the clean-up runs, then exit status 128 + the signal). A SIGKILL of this script cannot be caught:
`list` then `delete` finish the job.

Lifecycle lock: `run` creates <avd home>/<name>.pba-lock (a regular file, never a symlink, mode 0600) and takes an exclusive flock on it before
it makes the AVD, holds it until the AVD is deleted (every exit path), then unlinks it while still holding it. `delete` takes the same lock
without waiting and refuses when another process holds it; lab/clean.py --apply skips an AVD whose lock is held. A failed deletion keeps the
.ini, says what is left and exits non-zero (`run` too), so `list` and a second `delete` can finish the job.

Before it makes anything it refuses (exit 2) a port that is taken: `emulator-PORT` already in `adb devices`, or the console port or the adb
port (PORT + 1) already bound. After the boot it asks `adb -s emulator-PORT emu avd name` and runs the command only when the answer is
the AVD it started: any other answer means another emulator holds that serial (the owner's Pixel_10_Pro_Fold is on 5554, say) and nothing
is run on it. `adb emu kill` goes only to a serial that still reports this AVD's name, so a refused run never stops someone else's emulator.

The command's exit status is this script's (128 + N for a command killed by signal N). 2: refused or the emulator never booted; the AVD is
deleted anyway.
"""
import argparse
import errno
import fcntl
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

NAME = re.compile(r"pba-[a-z0-9][a-z0-9-]*\Z")
GROUP_GRACE = 5  # seconds the wrapped command's group gets after SIGTERM before SIGKILL
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
IMAGE = "system-images/android-37.2/google_apis_playstore_ps16k/x86_64/"
# Screen profiles (14 November 2026, for checking the art on a tablet-sized screen): width x height in pixels in the natural orientation, and density.
# `phone` is the Pixel-class screen every AVD had before; `tablet` is the Pixel Tablet's 2560 x 1600 (landscape; `adb shell wm user-rotation lock 1`
# turns it, or the test does).
PROFILES = {"phone": (1080, 2400, 420), "tablet": (2560, 1600, 276)}
CONFIG = """AvdId={name}
PlayStore.enabled={playstore}
abi.type=x86_64
avd.ini.displayname={name}
avd.ini.encoding=UTF-8
disk.dataPartition.size={data_size}
hw.arc=false
hw.cpu.arch=x86_64
hw.cpu.ncore=2
hw.device.manufacturer=Google
hw.gpu.enabled=yes
hw.gpu.mode=swiftshader_indirect
hw.keyboard=yes
hw.lcd.density={density}
hw.lcd.height={height}
hw.lcd.width={width}
hw.mainKeys=no
hw.ramSize=4096
hw.sdCard=no
image.sysdir.1={image}
runtime.network.latency=none
runtime.network.speed=full
{tags}target={target}
vm.heapSize=288
"""
DEFAULT_TAGS = """tag.display=Google APIs PlayStore
tag.displaynames=Google APIs PlayStore,Page Size 16KB
tag.id=google_apis_playstore
tag.ids=google_apis_playstore,page_size_16kb
"""
# Older images (22 November 2026, owner): `--api N` or
# `--image system-images;android-N;TAG;x86_64`. Only these tags and x86_64 (the workstation's CPU) are accepted.
TAGS = {"google_apis": "Google APIs", "google_apis_playstore": "Google APIs PlayStore", "default": "Default Android System Image"}
IMAGE_PACKAGE = re.compile(r"system-images;android-(\d{2,3});(" + "|".join(TAGS) + r");x86_64\Z")


def image_spec(api=None, image=None):
    """(sysdir relative to the SDK, target, PlayStore flag, tag lines of config.ini) for `--api`/`--image`; both None is today's default image."""
    if api is not None and image is not None:
        raise Refused("give --api or --image, not both")
    if api is None and image is None:
        return IMAGE, "android-37.2", "true", DEFAULT_TAGS
    if api is not None:
        image = f"system-images;android-{api};google_apis;x86_64"
    found = IMAGE_PACKAGE.match(image)
    if not found:
        raise Refused(f"image {image!r}: expected system-images;android-<API>;<google_apis|google_apis_playstore|default>;x86_64")
    level, tag = found.groups()
    tags = f"tag.display={TAGS[tag]}\ntag.displaynames={TAGS[tag]}\ntag.id={tag}\ntag.ids={tag}\n"
    return f"system-images/android-{level}/{tag}/x86_64/", f"android-{level}", "true" if tag == "google_apis_playstore" else "false", tags


class Refused(Exception):
    """The run or deletion must not happen; the message says why."""


class DeleteFailed(Refused):
    """The AVD directory could not be removed completely; the .ini is kept. `freed` is the number of bytes that were removed."""

    def __init__(self, message, freed=0):
        super().__init__(message)
        self.freed = freed


class Interrupted(BaseException):
    def __init__(self, number):
        super().__init__(number)
        self.number = number


def avd_home(environ=os.environ):
    return Path(environ.get("ANDROID_AVD_HOME") or Path.home() / ".android" / "avd")


def sdk_root(environ=os.environ):
    return Path(environ.get("ANDROID_SDK_ROOT") or environ.get("ANDROID_HOME") or Path.home() / "Android" / "Sdk")


def check_name(name):
    if not NAME.match(name):
        raise Refused(f"{name!r}: agent-made AVDs must be named pba-<lowercase letters, digits, dashes>; other names are never made or deleted here")


def find_avdmanager(environ=os.environ):
    found = shutil.which("avdmanager")
    if found:
        return found
    for candidate in sdk_root(environ).glob("cmdline-tools/*/bin/avdmanager"):
        return str(candidate)
    return None


PROC = Path("/proc")
EMULATOR_PROGRAMS = ("emulator", "qemu-system")  # basenames (prefixes) of the emulator launcher and of the qemu binary it starts
LOCK_SUFFIX = ".pba-lock"


def process_arguments():
    """The argv list of every process, parsed from /proc/<pid>/cmdline (NUL separated). Refused when the process list cannot be read: nobody can
    then tell whether an emulator is running an AVD."""
    try:
        entries = [entry for entry in os.listdir(PROC) if entry.isdigit()]
    except OSError as problem:
        raise Refused(f"cannot read the process list {PROC}: {problem.strerror or problem}; cannot tell whether an emulator is running, so treating it as running") from None
    if not entries:
        raise Refused(f"the process list {PROC} is empty; cannot tell whether an emulator is running, so treating it as running")
    listed = []
    for entry in entries:
        try:
            raw = (PROC / entry / "cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue  # the process ended meanwhile
        except OSError as problem:
            raise Refused(f"cannot read {PROC / entry / 'cmdline'}: {problem.strerror or problem}; cannot tell whether an emulator is running, so treating it as running") from None
        if raw:
            listed.append([os.fsdecode(part) for part in raw.rstrip(b"\0").split(b"\0")])
    return listed


def running_emulators(name):
    """True when an emulator or qemu process runs the AVD `name`: its argv has `-avd` followed by exactly `name`, or exactly `@name` (both
    syntaxes the emulator accepts). The program is argv[0] or argv[1] (a script run by an interpreter). Refused when the process list cannot be read."""
    for argv in process_arguments():
        if not any(os.path.basename(part).startswith(EMULATOR_PROGRAMS) for part in argv[:2]):
            continue
        if f"@{name}" in argv or any(first == "-avd" and second == name for first, second in zip(argv, argv[1:])):
            return True
    return False


def size_of(path):
    total = 0
    for directory, _, names in os.walk(path):
        for item in names:
            try:
                total += os.lstat(os.path.join(directory, item)).st_size
            except OSError:
                pass
    return total


def create(name, data_size, home, sdk, environ=os.environ, profile="phone", api=None, image=None):
    check_name(name)
    if profile not in PROFILES:
        raise Refused(f"unknown screen profile {profile!r}: one of {sorted(PROFILES)}")
    ini, directory = home / f"{name}.ini", home / f"{name}.avd"
    if ini.exists() or directory.exists():
        raise Refused(f"{name} already exists: `python3 lab/pba_avd.py delete {name}` first, or pick another name")
    sysdir, target, playstore, tags = image_spec(api, image)
    if not (sdk / sysdir).is_dir():
        raise Refused(f"system image {sdk / sysdir} is not installed (sdkmanager \"{sysdir.rstrip('/').replace('/', ';')}\")")
    home.mkdir(parents=True, exist_ok=True)
    directory.mkdir()
    try:
        (directory / "config.ini").write_text(CONFIG.format(name=name, data_size=data_size, image=sysdir, playstore=playstore, tags=tags, target=target, **dict(zip(("width", "height", "density"), PROFILES[profile]))))
        ini.write_text(f"avd.ini.encoding=UTF-8\npath={directory}\npath.rel=avd/{name}.avd\ntarget={target}\n")
    except BaseException:  # a full disk, a signal: what this call made must not stay (up to the data disk's size when the emulator ran)
        shutil.rmtree(directory, ignore_errors=True)
        ini.unlink(missing_ok=True)
        raise


def configured_paths(ini):
    """The values of the `path=` entries of the AVD ini file `ini` (not `path.rel`)."""
    paths = []
    for line in ini.read_text(errors="replace").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == "path":
            paths.append(value.strip())
    return paths


def check_configured_path(name, home):
    """Refused unless `home/name.ini` is a regular file (no symlink) whose `path=` is exactly `home/name.avd` (canonicalised) and `home/name.avd` is a
    real directory (no symlink): avdmanager empties the directory the ini names, so an ini that names another AVD would delete the owner's AVD."""
    ini, directory = home / f"{name}.ini", home / f"{name}.avd"
    if ini.is_symlink() or not ini.is_file():
        raise Refused(f"{ini} is not a regular file (missing or a symlink): nothing deleted; check it and remove {name} by hand")
    if directory.is_symlink() or not directory.is_dir():
        raise Refused(f"{directory} is not a real directory (missing or a symlink): nothing deleted; check it and remove {name} by hand")
    paths = configured_paths(ini)
    expected = os.path.realpath(directory)
    if not paths or any(os.path.realpath(value) != expected for value in paths):
        raise Refused(f"{ini} names {paths or 'no path'} instead of {expected}: it may point at another AVD, so nothing is deleted (avdmanager would "
                      f"delete the directory the ini names); check it and remove {name} by hand")


def lock_path(name, home):
    return home / f"{name}{LOCK_SUFFIX}"


def acquire_lock(name, home):
    """Creates (if needed) `home/name.pba-lock` and takes an exclusive flock on it without waiting; returns the open file descriptor. Refused when
    another process holds it (a run or a delete of this AVD) or the path is not a regular file (a symlink is never followed)."""
    check_name(name)
    path = lock_path(name, home)
    for _ in range(5):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as problem:
            raise Refused(f"cannot open the lifecycle lock {path}: {problem.strerror or problem} (a symlink is never followed); check it by hand") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise Refused(f"{path} is not a regular file: check it and remove it by hand")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as problem:
                if problem.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise Refused(f"{name}: another pba_avd.py holds the lifecycle lock {path} (a run or a delete of this AVD is in progress)") from None
                raise Refused(f"cannot lock {path}: {problem.strerror or problem}") from None
            try:
                current = os.lstat(path)
            except FileNotFoundError:
                current = None  # the previous holder unlinked it after we opened it: this lock guards nothing, try again
            if current is not None and (current.st_dev, current.st_ino) == (info.st_dev, info.st_ino):
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise Refused(f"{path} keeps being replaced by another process")


def release_lock(fd, name, home):
    """Unlinks the lock file while its flock is still held, then drops the lock."""
    try:
        lock_path(name, home).unlink(missing_ok=True)
    finally:
        os.close(fd)


def delete(name, home, environ=os.environ):
    """Deletes a `pba-` AVD (avdmanager when found, else the directory and the ini by hand). Returns the bytes freed. The directory goes first and
    must be gone before the ini is removed: when it cannot be removed completely DeleteFailed (a Refused) is raised, the ini stays and `freed` says
    how many bytes did go. The caller holds the lifecycle lock (acquire_lock)."""
    check_name(name)
    ini, directory = home / f"{name}.ini", home / f"{name}.avd"
    if not ini.exists() and not directory.exists() and not ini.is_symlink() and not directory.is_symlink():
        return 0
    check_configured_path(name, home)
    if running_emulators(name):
        raise Refused(f"{name}: an emulator is running it; stop it first")
    total = size_of(directory)
    saved_ini = ini.read_bytes()
    manager = find_avdmanager(environ)
    if manager:
        subprocess.run([manager, "delete", "avd", "-n", name], capture_output=True, env={**environ, "ANDROID_AVD_HOME": str(home)})
    problem = None
    if directory.is_dir() and not directory.is_symlink():
        try:
            shutil.rmtree(directory)
        except OSError as error:
            problem = error
    if problem is None and os.path.lexists(directory):
        problem = OSError(f"{directory} still exists")
    if problem is not None:
        freed = max(total - size_of(directory), 0)
        if not ini.exists():  # avdmanager may have removed it before it failed on the directory: the ini is what lets a retry find the AVD
            ini.write_bytes(saved_ini)
        raise DeleteFailed(f"{name}: could not remove {directory} ({problem}); {freed} of {total} bytes were removed and {ini} was kept: fix the cause "
                           f"(permissions, a busy file) and run `python3 lab/pba_avd.py delete {name}` again", freed)
    try:
        ini.unlink(missing_ok=True)
    except OSError as error:
        raise DeleteFailed(f"{name}: {directory} was removed ({total} bytes) but {ini} could not be: {error}; remove it by hand", total) from None
    return total


def ignore_signals():
    """Once a signal is being handled, a further one must not cut the clean-up short."""
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)


def exit_status(status):
    """A command killed by a signal has the negative status -N from subprocess; report it as a shell does, 128 + N."""
    return status if status >= 0 else 128 - status


def adb_call(adb, arguments, timeout=30):
    """Standard output of `adb arguments` when it exits 0 within `timeout` seconds, else None (adb missing, hung or failing)."""
    try:
        done = subprocess.run([adb, *arguments], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def avd_name(serial, adb="adb", timeout=30):
    """The AVD name the emulator behind `serial` reports (`adb emu avd name`: the name, then OK), or None when it cannot be asked."""
    lines = (adb_call(adb, ["-s", serial, "emu", "avd", "name"], timeout) or "").splitlines()
    return lines[0].strip() if lines else None


def check_port_free(port, serial, adb="adb"):
    """Refused unless nothing holds the emulator's ports: `serial` not in `adb devices`, console port and adb port (port + 1) not bound."""
    listing = adb_call(adb, ["devices"])
    if listing is None:
        raise Refused(f"`{adb} devices` failed or hung: cannot tell whether {serial} is taken")
    if any(line.split()[:1] == [serial] for line in listing.splitlines()[1:]):
        raise Refused(f"{serial} is already attached: another emulator holds port {port} (the owner's Pixel_10_Pro_Fold is on 5554); pick another even port")
    for number in (port, port + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a closed emulator's lingering connections do not count, a listener does
            try:
                probe.bind(("127.0.0.1", number))
            except (OSError, OverflowError) as problem:
                raise Refused(f"port {number} (emulator-{port} uses {port} and {port + 1}) cannot be used: {problem}") from None


def stop_emulator(process, serial, name, adb="adb", timeout=30):
    """Stops the emulator `process` (AVD `name`, adb serial `serial`): `adb emu kill` when `serial` still reports `name` (after a port clash it
    is someone else's emulator, which must not be killed), then SIGTERM and SIGKILL to the process group; adb missing or hung changes nothing."""
    if avd_name(serial, adb, timeout) == name:
        try:
            subprocess.run([adb, "-s", serial, "emu", "kill"], capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, number)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=15)
            return
        except subprocess.TimeoutExpired:
            pass


def wait_for_boot(process, serial, name, seconds, adb="adb", interval=3):
    """Returns once `serial` is the emulator of AVD `name` and reports sys.boot_completed; Refused when it runs another AVD (a port clash),
    the emulator exits, or `seconds` pass."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise Refused(f"the emulator exited with status {process.returncode} before it booted")
        reported = avd_name(serial, adb)
        if reported is not None and reported != name:
            raise Refused(f"{serial} is the emulator of {reported}, not {name}: another emulator holds the port; nothing was run on it")
        if reported == name and (adb_call(adb, ["-s", serial, "shell", "getprop", "sys.boot_completed"]) or "").strip() == "1":
            return
        time.sleep(interval)
    raise Refused(f"{serial} did not finish booting in {seconds} s")


def group_alive(process):
    """True while any process of `process`'s group (its own session, so never the wrapper's group) exists; the leader is reaped on the way."""
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_group(process, grace=None, interval=0.05):
    """Ends every process of `process`'s group: SIGTERM, up to `grace` seconds (GROUP_GRACE) for the group to be gone, then SIGKILL and the same wait.
    Returns whether the group is gone. The group is the one `process` leads (start_new_session), never the wrapper's own."""
    grace = GROUP_GRACE if grace is None else grace
    if process.pid == os.getpgrp():
        return False
    for number in (signal.SIGTERM, signal.SIGKILL):
        if not group_alive(process):
            return True
        try:
            os.killpg(process.pid, number)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + grace
        while group_alive(process) and time.monotonic() < deadline:
            time.sleep(interval)
    return not group_alive(process)


def run_command(command, environ):
    """Runs `command` as the leader of its own session and process group and returns its exit status (128 + N for signal N). Whatever way this
    ends (exit, any status, a signal to the wrapper, an error), every process left in the command's group is stopped (stop_group) before it returns."""
    process = subprocess.Popen(command, env=environ, start_new_session=True)
    try:
        return exit_status(process.wait())
    finally:
        ignore_signals()  # a signal during the group's teardown must not skip it
        if not stop_group(process):
            print(f"pba_avd: processes of the command's group (pgid {process.pid}) are still running after SIGKILL", file=sys.stderr)


def run(arguments, command, environ=os.environ, adb="adb"):
    home, sdk = avd_home(environ), sdk_root(environ)
    serial = f"emulator-{arguments.port}"
    process = None
    created = False
    lock = None
    leftover = False
    status = 0

    def interrupted(number, frame):
        ignore_signals()
        raise Interrupted(number)

    previous = {number: signal.signal(number, interrupted) for number in SIGNALS}
    try:
        try:
            check_port_free(arguments.port, serial, adb)
            home.mkdir(parents=True, exist_ok=True)
            lock = acquire_lock(arguments.name, home)  # before create(), held until after delete(): lab/clean.py leaves a locked AVD alone
            create(arguments.name, arguments.data_size, home, sdk, environ, arguments.profile, arguments.api, arguments.image)
            created = True
            emulator = sdk / "emulator" / "emulator"
            process = subprocess.Popen(
                [str(emulator), "-avd", arguments.name, "-port", str(arguments.port), "-wipe-data", "-no-snapshot", "-no-window", "-no-audio",
                 "-no-boot-anim", "-gpu", "swiftshader_indirect"],
                env={**environ, "ANDROID_AVD_HOME": str(home), "ANDROID_SDK_ROOT": str(sdk)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            wait_for_boot(process, serial, arguments.name, arguments.boot_timeout, adb)
        except Refused as problem:
            print(f"pba_avd: {problem}", file=sys.stderr)
            status = 2
        else:
            status = run_command(command, {**environ, "ANDROID_SERIAL": serial})
    except Interrupted as stop:
        status = 128 + stop.number
    finally:
        ignore_signals()  # a second signal during the clean-up must not skip it
        try:
            try:
                if process is not None:
                    stop_emulator(process, serial, arguments.name, adb)
            finally:
                if created:
                    try:
                        delete(arguments.name, home, environ)
                    except (Refused, OSError) as problem:
                        leftover = True
                        print(f"pba_avd: {problem}; delete it with `python3 lab/pba_avd.py delete {arguments.name}`", file=sys.stderr)
        finally:
            try:
                if lock is not None:
                    release_lock(lock, arguments.name, home)
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
    return 2 if leftover and status == 0 else status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    runner = sub.add_parser("run", help="make, boot, run a command, delete")
    runner.add_argument("--name", required=True, help="AVD name, pba-<...>")
    runner.add_argument("--port", type=int, default=5590, help="emulator console port (any even port, 5554-5584, 5590, 5600 ...; serial emulator-PORT)")
    runner.add_argument("--data-size", default="6G", help="data disk size (6G for payload-stripped APKs, 22G for the full APK)")
    runner.add_argument("--profile", default="phone", choices=sorted(PROFILES), help="screen: phone (1080 x 2400, 420 dpi) or tablet (2560 x 1600, 276 dpi, the Pixel Tablet's)")
    runner.add_argument("--api", type=int, help="Android API level of the google_apis x86_64 image, e.g. 29 (Android 10, minSdk) or 31 (Android 12); default: the 37.2 PlayStore image")
    runner.add_argument("--image", help="SDK package id instead of --api, e.g. system-images;android-32;google_apis_playstore;x86_64")
    runner.add_argument("--boot-timeout", type=int, default=300, metavar="SECONDS")
    runner.add_argument("command", nargs=argparse.REMAINDER, help="after `--`: the command to run")
    sub.add_parser("list", help="every AVD with its size")
    deleter = sub.add_parser("delete", help="delete a leftover pba- AVD")
    deleter.add_argument("name")
    arguments = parser.parse_args(argv)
    home = avd_home()
    if arguments.action == "list":
        listed = set()
        for ini in sorted(home.glob("*.ini")):
            directory = home / f"{ini.stem}.avd"
            listed.add(directory.name)
            size = size_of(directory) / 1e9 if directory.is_dir() else 0
            print(f"{ini.stem}\t{size:.2f} GB\t{'agent-made (pba-)' if NAME.match(ini.stem) else 'not ours: never deleted here'}")
        for directory in sorted(home.glob("*.avd")):
            if directory.name not in listed and directory.is_dir() and not directory.is_symlink():
                print(f"{directory.stem}\t{size_of(directory) / 1e9:.2f} GB\torphan: {directory.name} has no .ini (a failed delete?); "
                      f"{'remove the directory by hand: delete needs the .ini' if NAME.match(directory.stem) else 'not ours: never deleted here'}")
        return 0
    if arguments.action == "delete":
        lock = None
        try:
            check_name(arguments.name)
            if home.is_dir():
                lock = acquire_lock(arguments.name, home)
            freed = delete(arguments.name, home)
        except (Refused, OSError) as problem:
            print(f"pba_avd: {problem}", file=sys.stderr)
            return 2
        finally:
            if lock is not None:
                release_lock(lock, arguments.name, home)
        print(f"deleted {arguments.name} ({freed / 1e9:.2f} GB)")
        return 0
    command = arguments.command[1:] if arguments.command[:1] == ["--"] else arguments.command
    if not command:
        parser.error("give a command after --")
    if not NAME.match(arguments.name):
        parser.error(f"{arguments.name!r}: the name must match pba-[a-z0-9-]+")
    return run(arguments, command)


if __name__ == "__main__":
    sys.exit(main())
