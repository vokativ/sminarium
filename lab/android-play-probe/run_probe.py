#!/usr/bin/env python3
"""Drive the Play probe app (docs/PRODUCT_PACKAGING.md section 8.8) and write every finding as JSON lines.

Two modes, one sequence:
  --mode local   bundletool --local-testing on a throwaway emulator: this script builds the device APKs from probe.aab and installs
                 them. Local testing is NOT Play: bundletool pushes the on-demand splits to the device and the Play library's fake
                 manager installs them from there; no Play server, no consent dialog, no real split install.
  --mode play    the probe app is already installed from Play (internal testing track or internal app sharing) on a test device
                 signed in with the owner's test Google account. A person answers Play's confirmation dialogs on the screen when asked.

The sequence, each trial matched to its own request and session: a baseline (the Play Store as installer in play mode, this build's
versionCode and build id, every on-demand module absent, the install-time control program running); ONE request for core + agenta +
agentb with the app in front (count the consent dialogs; whether a download goes on after leaving the app is not automated here: the
owner checks it by hand, README step 6); app
restart; an agent added later under 150 MB (agentc) and one over it (agentd), each its own request; a deferred removal of the
removable install-time module, observed after a restart. A trial that did not install stops the trials that depend on it; the exit
status is 1 when any trial did not end as planned.

    python3 lab/pba_avd.py run --name pba-playprobe --port 5660 -- \\
        python3 lab/android-play-probe/run_probe.py --mode local --output private-artifacts/play-probe/local-<date>.jsonl
    ANDROID_SERIAL=<test device> python3 lab/android-play-probe/run_probe.py --mode play --name play --output private-artifacts/play-probe/play-<date>.jsonl

Never the tablet. Every device action is ONE `adb -s <serial> shell` whose script first checks `ro.serialno` (and the AVD name of an
emulator) against what the start-up read found, and exits 91 before doing anything if they differ: an adb server restart or a
replacement device between steps cannot redirect an action, because the check and the action are the same shell. Installs and file
transfers go through that shell too (stdin into `cat`, `pm install-create/-write/-commit`); there is no host-side adb push, pull or
install. The device's log is read, never cleared.
"""
import argparse
import json
import os
import re
import shlex
from pathlib import Path
import subprocess
import sys
import time
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402

ADB = build.SDK / "platform-tools/adb"
REPORT = "lab.pbaprobe.ProbeActivity"   # read-only
DRIVER = "lab.pbaprobe.Driver"          # commands; needs android.permission.DUMP (adb shell)
TABLET = "TABLETSERIAL01"   # the shared Pixel Tablet holds the owner's sign-ins: never a probe target (AGENTS.md R6)
ON_DEMAND = [name for name, (delivery, _) in build.MODULES.items() if delivery == "on-demand"]
SERIAL = None   # the adb serial of the checked device
GUARD = None    # shell prefix: exits 91 unless this is the device (hardware serial, AVD name) the start-up check read
MISMATCH = 91


def run(script, stdin=None, check=True):
    """One guarded `adb -s SERIAL shell` invocation: the guard, then `script`, in the same shell. Returns the stdout bytes."""
    if GUARD is None:
        raise RuntimeError("no checked device")
    done = subprocess.run([str(ADB), "-s", SERIAL, "shell", GUARD + script], stdin=stdin or subprocess.DEVNULL,
                          capture_output=True, timeout=1800)
    if done.returncode == MISMATCH:
        raise SystemExit(f"the device behind {SERIAL} is not the one checked at the start: nothing was done")
    if check and done.returncode != 0:
        raise SystemExit(f"adb shell {script[:80]}: {(done.stderr or done.stdout).decode(errors='replace').strip()}")
    return done.stdout


def shell(*args, check=True):
    return run(shlex.join(args), check=check).decode(errors="replace")


def put(local, remote):
    """Copy a host file to the device through the guarded shell's stdin (a mismatching device receives nothing)."""
    with open(local, "rb") as stream:
        run(f"cat > {shlex.quote(remote)} && chmod 664 {shlex.quote(remote)}", stdin=stream)


def check_device(serial, mode):
    """Refuse the tablet by its transport name and by its hardware serial; local mode needs an emulator, and any emulator must be a
    pba- AVD. The read below only reads properties; it arms GUARD, which every later action carries. Returns the identity read."""
    global SERIAL, GUARD
    if not serial or serial == TABLET:
        raise SystemExit("set ANDROID_SERIAL to the test device (an emulator from lab/pba_avd.py, or a spare device); never the tablet")
    if mode == "local" and not serial.startswith("emulator-"):
        raise SystemExit("local mode runs under lab/pba_avd.py (ANDROID_SERIAL must be an emulator)")
    keys = ("ro.serialno", "ro.boot.serialno", "ro.kernel.qemu", "ro.boot.qemu", "ro.boot.qemu.avd_name")
    done = subprocess.run([str(ADB), "-s", serial, "shell", "; ".join(f'echo "$(getprop {key})"' for key in keys)],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    identity = dict(zip(keys, done.stdout.splitlines() + [""] * len(keys)))
    hardware = {identity["ro.serialno"], identity["ro.boot.serialno"]} - {""}
    if TABLET in hardware:
        raise SystemExit("this transport is the shared tablet (hardware serial): never a probe target")
    if not identity["ro.serialno"]:
        raise SystemExit("cannot read the device's hardware serial: refusing, the tablet cannot be ruled out")
    emulator = "1" in (identity["ro.kernel.qemu"], identity["ro.boot.qemu"])
    if mode == "local" and not emulator:
        raise SystemExit("local mode: the device is not an emulator")
    avd = identity["ro.boot.qemu.avd_name"]
    if emulator or serial.startswith("emulator-"):
        # Only a throwaway pba- AVD (lab/pba_avd.py) is a probe target; never the owner's Pixel_10_Pro_Fold or any other AVD.
        if not re.fullmatch(r"pba-[a-z0-9][a-z0-9-]*", avd):
            raise SystemExit(f"emulator AVD {avd or 'unknown'!r} is not a pba- AVD: refusing")
    SERIAL = serial
    GUARD = (f'[ "$(getprop ro.serialno)" = {shlex.quote(identity["ro.serialno"])} ] && '
             f'[ "$(getprop ro.boot.qemu.avd_name)" = {shlex.quote(avd)} ] || exit {MISMATCH}; ')
    return identity


def bundletool(*args):
    jar = build.pinned("bundletool")
    subprocess.run([str(build.JDK / "bin/java"), "-jar", str(jar), *map(str, args)], check=True, env=build.env())


def device_ms():
    """The device's clock in ms (the probe stamps its lines with System.currentTimeMillis)."""
    text = shell("date", "+%s%N", check=False).strip()
    if text.isdigit() and len(text) > 13:
        return int(text) // 1_000_000
    return int(shell("date", "+%s").strip()) * 1000 - 1000


def probe_lines(since):
    """The probe's lines stamped at or after `since` (a device ms cursor); the log itself is left alone."""
    lines = []
    for raw in shell("logcat", "-d", "-v", "raw", "-s", "pbaprobe:I").splitlines():
        raw = raw.strip()
        if raw.startswith("{"):
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if line.get("time_ms", 0) >= since:
                lines.append(line)
    return lines


def wait_for(since, predicate, timeout, announce_confirmation=False):
    """The first line since the cursor that matches, or None after `timeout` seconds."""
    deadline, told = time.monotonic() + timeout, set()
    while time.monotonic() < deadline:
        lines = probe_lines(since)
        if announce_confirmation:
            for line in lines:
                if line.get("status_name") == "REQUIRES_USER_CONFIRMATION" and line.get("time_ms") not in told:
                    told.add(line.get("time_ms"))
                    print(f"Play asks for confirmation (modules {line.get('modules')}): answer the dialog on the device", flush=True)
        for line in lines:
            if predicate(line):
                return line
        time.sleep(1)
    return None


def start(package, component, **extras):
    command = ["am", "start", "-n", f"{package}/{component}"]
    for key, value in extras.items():
        command += ["--es", key, value]
    shell(*command)


def apk_facts(path):
    tree = subprocess.run([str(build.BT / "aapt2"), "dump", "xmltree", "--file", "AndroidManifest.xml", str(path)],
                          capture_output=True, text=True).stdout
    with zipfile.ZipFile(path) as apk:
        programs = {info.filename: ("deflated" if info.compress_type == zipfile.ZIP_DEFLATED else "stored")
                    for info in apk.infolist() if info.filename.endswith(".so")}
    return {"extract_native_libs": [line.strip() for line in tree.splitlines() if "extractNativeLibs" in line], "programs": programs}


def inspect_apks(apks, record):
    """Local mode: what bundletool generated, per APK: the manifest's extractNativeLibs and each program's compression."""
    with zipfile.ZipFile(apks) as outer:
        names = sorted(name for name in outer.namelist() if name.endswith(".apk"))
        record({"event": "apks", "entries": names})
        work = Path(apks).with_suffix(".inspect")
        work.mkdir(exist_ok=True)
        for name in names:
            if "x86_64" not in name and "arm64" not in name and not name.endswith("-master.apk"):
                continue
            path = work / name.replace("/", "_")
            path.write_bytes(outer.read(name))
            record({"event": "apk", "name": name, "size": path.stat().st_size, **apk_facts(path)})


def pull_installed_apks(package, folder, record):
    """Play mode: the APKs the package manager holds (base and installed splits), with the same facts. The private SplitCompat
    copies are inspected by the app itself (its `private_apk` lines)."""
    folder.mkdir(parents=True, exist_ok=True)
    for entry in shell("pm", "path", package, check=False).split():
        remote = entry.removeprefix("package:")
        local = folder / Path(remote).name
        local.write_bytes(run(shlex.join(["cat", remote])))   # a failed copy stops the run, never an empty file as evidence
        if local.exists():
            record({"event": "installed_apk", "path": remote, "size": local.stat().st_size, **apk_facts(local)})


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("local", "play"), required=True)
    parser.add_argument("--output", required=True, help="JSON lines file (new name each run; under private-artifacts/)")
    parser.add_argument("--name", default="probe", help="the build to test: OUT/<name>.aab and OUT/<name>.provenance.json "
                        "(build.py --name; 'play' for the bundle handed to the owner)")
    parser.add_argument("--wait", type=int, default=1800, help="seconds to wait for each request (a person may have to confirm)")
    arguments = parser.parse_args()
    identity = check_device(os.environ.get("ANDROID_SERIAL", ""), arguments.mode)
    bundle = build.OUT / f"{arguments.name}.aab"
    provenance = json.loads((build.OUT / f"{arguments.name}.provenance.json").read_text())
    if arguments.mode == "local" and build.sha256(bundle) != provenance["output"]["sha256"]:
        raise SystemExit(f"{bundle} is not the bundle its provenance describes: rebuild with build.py --name {arguments.name}")
    package = provenance["package"]
    output = Path(arguments.output)
    if output.exists():
        raise SystemExit(f"{output} exists: use a new file name")
    output.parent.mkdir(parents=True, exist_ok=True)
    outcomes = {}

    def record(line):
        with output.open("a") as stream:
            stream.write(json.dumps(line, sort_keys=True) + "\n")

    record({"event": "run", "mode": arguments.mode, "serial": SERIAL, "identity": identity, "package": package,
            "provenance_version_code": provenance["version_code"], "play_sizes": provenance["play_sizes"],
            "device_abi": shell("getprop", "ro.product.cpu.abi").strip(),
            "device_sdk": shell("getprop", "ro.build.version.sdk").strip(),
            "page_size": shell("getconf", "PAGE_SIZE").strip(),
            "note": "bundletool --local-testing, not Play" if arguments.mode == "local"
                    else "expected from Play; see the baseline line's provenance_verified"})
    if arguments.mode == "local":
        record({"event": "bundle", "path": str(bundle), "sha256": provenance["output"]["sha256"]})
        apks = output.with_suffix(".apks")
        bundletool("build-apks", "--local-testing", f"--bundle={bundle}", f"--output={apks}", "--overwrite",
                   f"--ks={build.OUT / 'upload.keystore'}", f"--ks-pass=file:{build.OUT / 'upload.pass'}", "--ks-key-alias=upload",
                   f"--key-pass=file:{build.OUT / 'upload.pass'}")
        inspect_apks(apks, record)
        # Every action is a guarded shell. This does what bundletool install-apks --local-testing does: install the base and
        # install-time splits for this device (APKs staged in /data/local/tmp, then pm install-create/-write/-commit), then put every
        # split APK into the folder the Play library's local-testing manager reads.
        spec = output.with_suffix(".device-spec.json")
        spec.write_text(json.dumps({
            "supportedAbis": shell("getprop", "ro.product.cpu.abilist").strip().split(","),
            "supportedLocales": ["en-US"],
            "screenDensity": int(shell("getprop", "ro.sf.lcd_density").strip() or 420),
            "sdkVersion": int(shell("getprop", "ro.build.version.sdk").strip())}))
        extracted = output.with_suffix(".install")
        bundletool("extract-apks", f"--apks={apks}", f"--device-spec={spec}", f"--output-dir={extracted}")
        stage = "/data/local/tmp/pbaprobe-install"
        shell("rm", "-rf", stage)
        shell("mkdir", "-p", stage)
        parts = sorted(extracted.glob("*.apk"))
        for local in parts:
            put(local, f"{stage}/{local.name}")
        writes = " && ".join(f"pm install-write -S {local.stat().st_size} $sid {shlex.quote(local.name)} "
                             f"{stage}/{shlex.quote(local.name)}" for local in parts)
        try:
            run(f"sid=$(pm install-create -r | grep -o '[0-9]*') && {writes} && pm install-commit $sid")
        finally:
            shell("rm", "-rf", stage, check=False)
        remote = f"/sdcard/Android/data/{package}/files/local_testing"
        shell("mkdir", "-p", remote)
        # The splits of every module for this device only (extract-apks applies the device spec), as bundletool would push them.
        every = output.with_suffix(".splits")
        bundletool("extract-apks", f"--apks={apks}", f"--device-spec={spec}", f"--output-dir={every}", "--modules=_ALL_")
        for local in sorted(every.glob("*.apk")):
            put(local, f"{remote}/{local.name}")
        shell("chmod", "775", remote)

    def collect(name, since, outcome, **extra):
        time.sleep(2)
        for line in probe_lines(since):
            record({**line, "step": name})
        record({"event": "pm_path", "step": name, "paths": shell("pm", "path", package, check=False).split()})
        if arguments.mode == "play":
            pull_installed_apks(package, output.with_suffix("") / name, record)
        outcomes[name] = outcome
        record({"event": "step_done", "step": name, "outcome": outcome, **extra})
        print(f"{name}: {outcome}", flush=True)

    def report(name, expect=()):
        """A read-only report; returns its report line (None if it never came). Every module in `expect` must have its fixture found
        and printing its marker with exit 0, else the step's outcome is fixture_failed."""
        since = device_ms()
        start(package, REPORT, checkpoint=name)
        done = wait_for(since, lambda line: line.get("event") == "report_done" and line.get("checkpoint") == name, 120)
        head = next((line for line in probe_lines(since) if line.get("event") == "report" and line.get("checkpoint") == name), None)
        failed = fixtures_ok(since, name, list(expect)) if done else list(expect)
        collect(name, since, ("reported" if not failed else "fixture_failed") if done else "timeout", fixtures_failed=failed)
        return head


    def fixtures_ok(since, checkpoint, modules):
        """Every requested module's fixture was found and printed its marker with exit 0 through linker64 (or directly)."""
        execs = [line for line in probe_lines(since) if line.get("event") == "exec" and line.get("checkpoint") == checkpoint]
        missing = []
        for module in modules:
            program = f"lib{module}_exec.so"
            ran = [line for line in execs if line.get("program") == program and line.get("found")
                   and line.get("exit") == 0 and line.get("output") == f"pbaprobe {module} ran"]
            if not ran:
                missing.append(module)
        return missing

    def request(name, modules):
        """One request, matched by its trial name and then by its session id: installed, rejected, failed, canceled or timeout.
        The app stays in front: whether a download goes on after the user leaves is the owner's manual observation (README),
        not something this runner claims."""
        since = device_ms()
        start(package, DRIVER, step="request", modules=modules, trial=name)
        answer = wait_for(since, lambda line: line.get("trial") == name and line.get("event") in ("request_accepted", "request_failed"),
                          120)
        if answer is None or answer["event"] == "request_failed":
            collect(name, since, "rejected" if answer else "timeout")
            return outcomes[name]
        session = answer["session"]

        def terminal(line):
            return line.get("event") == "state" and line.get("session") == session and \
                line.get("status_name") in ("INSTALLED", "FAILED", "CANCELED")

        end = wait_for(since, terminal, arguments.wait, True)
        if end is None:
            collect(name, since, "timeout", session=session)
            return outcomes[name]
        if end["status_name"] != "INSTALLED":
            collect(name, since, end["status_name"].lower(), session=session)
            return outcomes[name]
        checkpoint = f"after_installed_{session}"
        reported = wait_for(since, lambda line: line.get("event") == "report_done" and line.get("checkpoint") == checkpoint, 120)
        if not reported:
            collect(name, since, "installed_no_report", session=session)
            return outcomes[name]
        missing = fixtures_ok(since, checkpoint, modules.split(","))
        collect(name, since, "installed" if not missing else "installed_fixture_failed", session=session, fixtures_failed=missing)
        return outcomes[name]

    def uninstall(name, module):
        since = device_ms()
        start(package, DRIVER, step="uninstall", modules=module, trial=name)
        answer = wait_for(since, lambda line: line.get("trial") == name and
                          line.get("event") in ("uninstall_accepted", "uninstall_failed", "uninstall_skipped"), 120)
        collect(name, since, answer["event"].removeprefix("uninstall_") if answer else "timeout")
        return outcomes[name]

    def restart(name, expect=()):
        shell("am", "force-stop", package)
        return report(name, expect)

    def finish():
        record({"event": "outcomes", "outcomes": outcomes})
        print(f"results: {output}")
        planned = {"installed", "reported", "accepted", "removed", "still present (deferred)"}
        return 0 if all(value in planned for value in outcomes.values()) else 1

    # Baseline: this very build (version code and build id), from the right source, every on-demand module absent, and the install-time
    # fixture present and running (the control: without it a later launch failure says nothing about on-demand delivery).
    installer = next((line.strip() for line in shell("pm", "list", "packages", "-i", package, check=False).splitlines()
                      if line.split()[:1] == [f"package:{package}"]), "")
    version = next((part.split("=", 1)[1] for line in shell("dumpsys", "package", package, check=False).splitlines()
                    for part in line.split() if part.startswith("versionCode=")), "")
    base_since = device_ms()
    head = report("baseline")
    problems = []
    if arguments.mode == "play" and installer.split()[-1:] != ["installer=com.android.vending"]:
        problems.append("not installed by the Play Store: " + (installer or "package missing"))
    if version != str(provenance["version_code"]):
        problems.append(f"versionCode {version or 'unknown'} is not the built probe's {provenance['version_code']}")
    if head is None:
        problems.append("no baseline report")
    else:
        if head.get("build_id") != provenance.get("build_id"):
            problems.append(f"build id {head.get('build_id')} is not this build's {provenance.get('build_id')}")
        present = sorted(set(head.get("installed_modules") or []) & set(ON_DEMAND))
        if present:
            problems.append("on-demand modules already present (use a fresh install): " + ", ".join(present))
        if fixtures_ok(base_since, "baseline", ["installtime"]):
            problems.append("the install-time control fixture did not run (missing or failed)")
    record({"event": "baseline", "installer": installer, "version_code": version, "build_id": head and head.get("build_id"),
            "installed_modules": head and head.get("installed_modules"), "problems": problems,
            "provenance_verified": not problems})
    if problems:
        print("baseline refused: " + "; ".join(problems))
        outcomes["baseline"] = "refused"
        return finish()

    if request("request_core_agents", "core,agenta,agentb") != "installed":
        record({"event": "skipped", "steps": ["after_restart", "agent_later_small", "agent_later_big", "removal"],
                "reason": "the core request did not install"})
        return finish()
    first = ["installtime", "core", "agenta", "agentb"]
    restart("after_restart", first)
    request("agent_later_small", "agentc")
    request("agent_later_big", "agentd")
    everything = [*first, "agentc", "agentd"]
    if uninstall("removal_installtime", "installtime") == "accepted":
        # The removed module's fixture may be gone; every other installed one must still run.
        after = restart("removal_check", [module for module in everything if module != "installtime"])
        if after is None or after.get("installed_modules") is None:
            state = "not observed"
        else:
            state = "removed" if "installtime" not in after["installed_modules"] else "still present (deferred)"
        outcomes["removal_result"] = state
        record({"event": "removal_result", "installtime": state})
    else:
        restart("after_restart_2", everything)

    summary = []
    for line in map(json.loads, output.read_text().splitlines()):
        if line.get("event") == "exec" and line.get("found"):
            result = line.get("output") or line.get("error") or ""
            summary.append(f"{line['checkpoint']:28} {line['program']:22} {line['method']:9} exit={line.get('exit')} :: {result[:90]}")
        elif line.get("event") == "exec":
            summary.append(f"{line['checkpoint']:28} {line['program']:22} NOT FOUND")
        elif line.get("event") == "step_done" and line.get("fixtures_failed"):
            summary.append(f"{line['step']:28} FIXTURES FAILED: {line['fixtures_failed']}")
        elif line.get("event") == "state":
            summary.append(f"{line['step']:28} {line['status_name']:28} session={line['session']} modules={line['modules']} "
                           f"bytes={line['bytes']}/{line['total_bytes']}")
        elif line.get("event") in ("window", "background_not_measured", "removal_result"):
            summary.append(json.dumps(line, sort_keys=True))
    print("\n".join(summary))
    return finish()


if __name__ == "__main__":
    sys.exit(main())
