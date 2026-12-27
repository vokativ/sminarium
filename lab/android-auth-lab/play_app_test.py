#!/usr/bin/env python3
"""The Google Play app (build.py --play) without Google Play: its screens on an emulator, its agents on an ARM device (docs/PLAY_MODULES.md section 0).

    python3 lab/pba_avd.py run --name pba-play37 --port 5592 --data-size 22G -- \\
        python3 lab/android-auth-lab/play_app_test.py screens --bundle <play.aab> --output <new dir>
    scripts/oppo python3 lab/android-auth-lab/play_app_test.py agents --bundle <play.aab> --output <new dir>

The bundle is the test one (no --release): debuggable, lab key. Both modes refuse to start when the Play app is already installed and uninstall
what they installed on every way out; no other package is touched.

screens (emulators only): pick Codex and Pi, download with bundletool's local testing, then the error when Play cannot serve the app, then really
installed modules: "Your agents are here", step 1, Settings. Local testing never puts files into the library folder (PRODUCT_PACKAGING.md 8.8), so
the download stays at "putting them in place" until the app gives up after a minute; a job sent meanwhile must wait, and start after that. Where bundletool cannot push its files (Android 11 emulator) the download part shows the error instead.
agents: installs every module but Antigravity's, runs the toolset, asks each agent for its sign-in status (it runs the agent; nobody signs in, no
quota) and checks the agent's own output, because a crash also reads as "not signed in". Then it adds Antigravity to the running app, as Play
does, which moves the library folder, and runs the toolset and Codex again.

Not covered: Google Play itself (the internal testing track). One JSON line per check in <output>/results.jsonl; exit 1 if one failed.
"""
import argparse
import html
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bundle  # noqa: E402

PACKAGE, CLASSES = "com.vulcanusholdings.phoneisenough", "com.vokativ.phoneagent.authlab"
APP_PORT = 8766
TOOLS = 'set -e; python3 -c "import numpy; print(numpy.__version__)"; git --version; rg --version'
# What each agent itself prints when nobody is signed in.
SAYS = {"codex": "Not logged in", "claude": '"configDirectory"', "pi": '"event":"done"', "vibe": "Not signed in."}


class Device:
    def __init__(self, serial, output, jar):
        self.serial, self.output, self.jar, self.failed, self.shots = serial, output, jar, 0, 0
        self.port = None    # the workstation's end of the connection to the app's server
        self.ours = False   # this run has begun to install the app, after it saw that it was not there

    def adb(self, *arguments):
        return subprocess.run(["adb", "-s", self.serial, *map(str, arguments)], capture_output=True, stdin=subprocess.DEVNULL, timeout=600)

    def shell(self, command):
        return self.adb("shell", command).stdout.decode("utf-8", "replace")

    def check(self, name, holds, detail=""):
        self.failed += not holds
        line = json.dumps({"check": name, "result": "PASS" if holds else "FAIL", "detail": str(detail)[:600]})
        print(line, flush=True)
        with open(self.output / "results.jsonl", "a") as out:
            out.write(line + "\n")

    def installed(self):
        listed = self.adb("shell", "pm list packages")
        packages = listed.stdout.decode("utf-8", "replace").split()
        if listed.returncode or "package:android" not in packages:
            raise RuntimeError(f"the package list of {self.serial} could not be read: nothing was touched")
        return f"package:{PACKAGE}" in packages

    def apks(self, aab, target, *flags):
        keystore = pathlib.Path.home() / ".phone-based-agent-android-lab-auth/lab-debug.keystore"
        subprocess.run([bundle_java(), "-jar", self.jar, "build-apks", f"--bundle={aab}", f"--output={target}", f"--ks={keystore}", "--ks-pass=pass:android",
                        "--ks-key-alias=auth-lab", "--key-pass=pass:android", *flags], check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        return target

    def install(self, apks, modules=None):
        code = subprocess.run([bundle_java(), "-jar", self.jar, "install-apks", f"--apks={apks}", f"--device-id={self.serial}", f"--adb={shutil.which('adb')}",
                               "--timeout-millis=1800000",  # the OPPO can take more than 10 minutes to commit the install
                               *([f"--modules={modules}"] if modules else [])], stdin=subprocess.DEVNULL, stdout=sys.stderr).returncode
        self.ours |= code == 0   # only an install of ours that went through is removed again
        return code

    def no_crash(self):
        text = self.adb("logcat", "-d", "-b", "crash").stdout.decode("utf-8", "replace")
        self.check("no crash of the app", PACKAGE not in text, text[-600:] if PACKAGE in text else "")


def bundle_java():
    home = os.environ.get("JAVA_HOME") or pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"
    return pathlib.Path(home) / "bin/java"


# --- the screens ---

def nodes(device):
    for _ in range(5):
        device.shell("uiautomator dump /sdcard/play-app.xml")
        text = device.shell("cat /sdcard/play-app.xml")
        if "<hierarchy" in text:
            return [dict(re.findall(r'([a-z-]+)="([^"]*)"', node)) for node in re.findall(r"<node[^>]*>", text)]
        time.sleep(1)
    return []


def words(device):
    return html.unescape(" | ".join(node["text"] for node in nodes(device) if node.get("text")))


def tap(device, pattern):
    for _ in range(6):
        for node in nodes(device):
            if re.fullmatch(pattern, html.unescape(node.get("text", ""))):
                left, top, right, bottom = map(int, re.findall(r"\d+", node["bounds"]))
                device.shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")
                time.sleep(1.2)
                return
        device.shell("input swipe 500 1700 500 900 300")
        time.sleep(1)
    raise RuntimeError(f"nothing to tap for {pattern!r}: {words(device)}")


def see(device, name, *expected, seconds=20):
    """Waits until one of the expected texts is on the screen, keeps a picture, and returns the words."""
    end, shown = time.time() + seconds, ""
    while time.time() < end:
        shown = words(device)
        if any(text in shown for text in expected):
            break
        time.sleep(1)
    device.shots += 1
    (device.output / f"{device.shots:02d}-{name}.png").write_bytes(device.adb("exec-out", "screencap", "-p").stdout)
    device.check(name, any(text in shown for text in expected), shown)
    return shown


def open_app(device):
    device.shell(f"am start -n {PACKAGE}/{CLASSES}.FirstRunActivity")


def screens(device, aab, work):
    local = device.install(device.apks(aab, work / "local.apks", "--local-testing")) == 0
    server = Server(device)
    open_app(device)
    see(device, "role", "Medium download. You pick your agents next.")
    tap(device, "This is my spare phone or tablet")
    see(device, "pick", "Pick at least one")
    tap(device, "Agent: Codex")
    tap(device, "Agent: Pi")
    see(device, "picked", "Download now: about")
    tap(device, r"Download \d+ MB")
    if local:
        see(device, "downloading", "Downloading your agents")
        see(device, "in place", "is putting them in place", seconds=90)
        made = server.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": "true", "timeout": 30})[1]
        time.sleep(8)
        job = server.call("GET", "/v1/jobs/" + made["id"])[1]
        device.check("a job sent during the download waits", job["state"] == "queued", job)
        see(device, "never in place", "Android did not put them in place", seconds=90)
        job = server.wait("/v1/jobs/" + made["id"], ("queued",))
        device.check("the job starts when the download has ended", job["state"] != "queued" and job.get("started"), job)   # it then fails: local testing leaves no tools
    else:
        see(device, "download refused", "Google Play cannot download", "The download did not finish")
    device.adb("uninstall", PACKAGE)
    plain = device.apks(aab, work / "plain.apks")
    device.check("install the base alone", device.install(plain) == 0)
    open_app(device)
    tap(device, "This is my spare phone or tablet")
    tap(device, "Agent: Codex")
    tap(device, r"Download \d+ MB")
    see(device, "not from Play", "Google Play cannot download", "The download did not finish")
    device.check("install modules", device.install(plain, "base,host_core,harness_codex,harness_pi") == 0)
    open_app(device)
    shown = see(device, "ready", "Your agents are here")
    device.check("only the installed agents are listed", "Codex" in shown and "Pi" in shown and "Claude Code" not in shown, shown)
    tap(device, "Continue")
    see(device, "step 1", "Step 1 of 4")
    device.shell(f"am start -n {PACKAGE}/{CLASSES}.HostSettingsActivity")
    see(device, "settings", "Add an agent")
    tap(device, "Add an agent")
    see(device, "add an agent", "On this device")


# --- the agents ---

class Server:
    """The app's job server in test mode, through adb. The token is never printed."""

    def __init__(self, device):
        self.device, self.token = device, ""
        device.shell(f"am start -n {PACKAGE}/{CLASSES}.AuthLabActivity --es action jobserver --es test_mode 1")
        device.port = int(device.adb("forward", "tcp:0", f"tcp:{APP_PORT}").stdout)   # a free one: two devices may be tested at once
        for _ in range(40):
            time.sleep(2)
            self.token = device.adb("exec-out", "run-as", PACKAGE, "cat", "files/jobserver/token").stdout.decode("utf-8", "replace").strip()
            try:
                if self.token and self.call("GET", "/v1/health")[0] == 200:
                    return
            except OSError:
                pass
        raise RuntimeError("the job server did not answer")

    def call(self, method, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.device.port}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def wait(self, path, running):
        for _ in range(150):
            time.sleep(1)
            answer = self.call("GET", path)[1]
            if answer["state"] not in running:
                break
        return answer

    def sessions(self):
        return set(self.device.shell(f"run-as {PACKAGE} ls files/sessions").split())

    def output_since(self, before, part=""):
        return "".join(self.device.shell(f"run-as {PACKAGE} cat files/sessions/{folder}/output.log") for folder in sorted(self.sessions() - before) if part in folder)

    def tools(self, name):
        before = self.sessions()
        status, made = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": TOOLS, "timeout": 120})
        ended = self.wait("/v1/jobs/" + made["id"], ("queued", "starting", "running")) if "id" in made else made
        (self.device.output / (name.replace(" ", "-") + ".log")).write_text(self.output_since(before))  # whole: the API gives only the tail
        self.device.check(name, ended.get("state") == "exited" and ended.get("exit") == 0 and not ended.get("timed_out"), ended)

    def agent(self, harness, name):
        before, ended = self.sessions(), {}
        status, made = self.call("POST", "/v1/logins", {"harness": harness, "action": "status", "provider": "openai" if harness == "pi" else None})
        if "id" in made:
            ended = self.wait("/v1/logins/" + made["id"], ("starting", "waiting", "finishing"))
        said = self.output_since(before, f"-{harness}-")
        records = [json.loads(self.device.shell(f"run-as {PACKAGE} cat files/sessions/{folder}/status.json") or "{}") for folder in self.sessions() - before if f"-{harness}-" in folder]
        clean = bool(records) and all(record.get("exit_code") is not None and not record.get("surviving_processes") for record in records)
        self.device.check(name, status < 300 and ended.get("state") == "done" and clean and SAYS[harness] in said,
                          {"status": status, "ended": ended, "exits": [(r.get("exit_code"), r.get("surviving_processes")) for r in records], "said": said[-300:]})

    def missing(self):
        return [entry["harness"] for entry in self.call("GET", "/v1/accounts")[1]["accounts"] if entry.get("installed") is False]


def library_folder(device):
    return re.search(r"legacyNativeLibraryDir=(\S+)", device.shell(f"dumpsys package {PACKAGE}")).group(1)


def agents(device, aab, work):
    plain = device.apks(aab, work / "plain.apks")
    device.check("install", device.install(plain, "base,host_core,harness_codex,harness_claude,harness_pi,harness_vibe") == 0)
    server = Server(device)
    device.check("only Antigravity is missing", server.missing() == ["agy"], server.missing())
    status, answer = server.call("POST", "/v1/logins", {"harness": "agy"})
    device.check("a sign-in to it says how to add it", status == 400 and "Add an agent" in answer.get("error", ""), answer)
    server.tools("the toolset runs")
    for harness in SAYS:
        server.agent(harness, harness + " runs")
    process, folder = device.shell(f"pidof {PACKAGE}").strip(), library_folder(device)
    with zipfile.ZipFile(plain) as archive:
        splits = [archive.extract(name, work) for name in archive.namelist() if re.fullmatch(r"splits/harness_agy-(master|arm64_v8a)\.apk", name)]
    added = device.adb("install-multiple", "-p", PACKAGE, "--dont-kill", *splits)
    device.check("Antigravity joins the running app", added.returncode == 0 and len(splits) == 2 and device.shell(f"pidof {PACKAGE}").strip() == process, added.stdout)
    device.check("the library folder moved (else the next checks show nothing)", library_folder(device) != folder)
    device.check("nothing is missing now", server.missing() == [], server.missing())
    server.tools("the toolset runs after the move")
    server.agent("codex", "codex runs after the move")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("screens", "agents"))
    parser.add_argument("--bundle", required=True, type=pathlib.Path)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    arguments = parser.parse_args()
    serial = os.environ.get("ANDROID_SERIAL") or parser.error("run it through lab/pba_avd.py or scripts/oppo (ANDROID_SERIAL is not set)")
    if arguments.mode == "screens" and not serial.startswith("emulator-"):
        parser.error("screens runs on an emulator only")
    arguments.output.mkdir(parents=True)
    device = Device(serial, arguments.output, bundle.bundletool_jar())
    if device.installed():
        parser.error(f"{PACKAGE} is already on {serial}: not touched")
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))   # a time limit around this script: the clean-up below still runs
    with tempfile.TemporaryDirectory(prefix="play-app-", dir=arguments.output) as work:   # about 3 GB: beside the results, not in /tmp
        try:
            device.adb("logcat", "-b", "crash", "-c")
            (screens if arguments.mode == "screens" else agents)(device, arguments.bundle.resolve(), pathlib.Path(work).resolve())
            device.no_crash()
        finally:
            if device.port:
                device.adb("forward", "--remove", f"tcp:{device.port}")
            if device.ours:
                device.adb("uninstall", PACKAGE)
    print(f"{device.failed} failed" if device.failed else "ALL PASS")
    return 1 if device.failed else 0


if __name__ == "__main__":
    sys.exit(main())
