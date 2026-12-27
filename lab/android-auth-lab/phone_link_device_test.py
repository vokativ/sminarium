"""The phone link on the tablet (docs/PHONE_CLIENT.md section 7.2, the [device] items), with the workstation as the phone.

Run it through the tablet lock, with the APK installed by install-and-test:

    scripts/install-and-test --apk <auth-lab.apk> --keep-awake -- python3 lab/android-auth-lab/phone_link_device_test.py \
        --lan 192.168.50.31 --tailscale 100.101.2.40 --output <new-file>.jsonl

What it does, in order, each a row in the output (PASS, FAIL or SKIP with a reason):
  1. turns Always on on (the listener starts with the job server) and reads the listener's port and pin;
  2. opens an offer (the QR text goes to a private file on the tablet, read with run-as, never printed or logged);
  3. pairs this workstation over the LAN address, with the pin from the offer, and gets /v1/health (200);
  4. an off-list path is 404;
  5. the same paired key reaches the listener over the Tailscale address (200);
  6. a second, UNPAIRED key connecting over the Tailscale address gets 403 before any request is read: this is the launch gate's
     "a device that only shares the tailnet is refused", measured with a real peer of the owner's tailnet;
  7. conformance.py through the bridge against the app in test mode (11 of 12; `auth` differs by design), with test mode switched off again;
  8. unpairs; the next request is refused (403);
  9. --probe-minutes N: with the screen off, one handshake and GET /v1/health per minute, all answered.

It never reads or lists a credential, never touches the vault (it reports the mode and refuses to run if it is not off), never sends
action=logout, and puts back every switch it changes (Always on, test mode). The tablet lock is held by the caller.
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "client"))
import phonelink  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
ACTIVITY = f"{PACKAGE}/.AuthLabActivity"


def adb(*args, timeout=60, check=True):
    serial = os.environ.get("ANDROID_SERIAL")
    command = ["adb"] + (["-s", serial] if serial else []) + list(args)
    done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise RuntimeError(f"adb {' '.join(args[:3])} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def start(extras):
    adb("shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY, *extras)


def read_private(path):
    return adb("exec-out", "run-as", PACKAGE, "cat", path, check=False)


def logcat_answer(match):
    """The last PhoneAgent line that contains `match` (the phonelink answers carry no code and only a pin prefix)."""
    for line in reversed(adb("logcat", "-d", "-s", "PhoneAgent:I", check=False).splitlines()):
        if match in line:
            try:
                return json.loads(line[line.index("{"):])
            except ValueError:
                continue
    return None


class Report:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        if self.path.exists():
            sys.exit(f"{path} exists: this test appends, so use a new file name")
        self.rows = []

    def add(self, check, result, detail=None, **extra):
        row = {"check": check, "result": result, "detail": detail, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}
        self.rows.append(row)
        with self.path.open("a") as out:
            out.write(json.dumps(row) + "\n")
        print(f"{result:5} {check}" + (f": {detail}" if detail else ""), flush=True)
        return result == "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--lan", required=True, help="the tablet's Wi-Fi address")
    parser.add_argument("--tailscale", help="the tablet's Tailscale address; this workstation must be on the same tailnet")
    parser.add_argument("--output", required=True)
    parser.add_argument("--probe-minutes", type=int, default=0, help="screen-off probe length; 0 skips it")
    parser.add_argument("--no-conformance", action="store_true")
    args = parser.parse_args()
    report = Report(args.output)
    state = pathlib.Path(tempfile.mkdtemp(prefix="phonelink-device-"))
    changed = []  # undo steps, run in reverse at the end
    was_on = False
    try:
        vault = json.loads(read_private("files/sessions/vault-switch.json") or "{}").get("mode")
        if vault not in (None, "off"):
            report.add("preflight", "FAIL", f"the vault mode is {vault!r}: this test runs only with the vault off (D30)")
            return 1
        sha = os.environ.get("INSTALLED_APK_SHA256")
        report.add("preflight", "PASS", f"vault {vault or 'off'}; installed apk sha256 {sha[:12] if sha else 'unknown'}", apk_sha256=sha)

        # 1. Always on, the listener. What was there is recorded first, so the end puts back what was found, not a guess.
        start(["--es", "action", "alwayson", "--es", "state", "status"])
        time.sleep(4)
        before = logcat_answer('"service"') or logcat_answer('"always_on"') or {}
        was_on = bool(before.get("always_on", (before.get("service") or {}).get("always_on", False)))
        granted = "POST_NOTIFICATIONS: granted=true" in adb("shell", "dumpsys", "package", PACKAGE, check=False)
        report.add("found_state", "PASS", f"Always on was {'on' if was_on else 'off'}; notifications {'granted' if granted else 'NOT granted (a system dialog may appear on the tablet)'}")
        start(["--es", "action", "alwayson", "--es", "state", "on"])
        if not was_on:
            changed.append(lambda: start(["--es", "action", "alwayson", "--es", "state", "off"]))
        time.sleep(8)
        start(["--es", "action", "phonelink", "--es", "phonelink", "status"])
        time.sleep(5)
        status = logcat_answer('"listener_port"')
        port = (status or {}).get("listener_port", 0)
        if not report.add("listener_started", "PASS" if port else "FAIL", f"port {port}" if port else f"answer: {status}"):
            return 1

        # 2. an offer, read privately
        start(["--es", "action", "phonelink", "--es", "phonelink", "offer"])
        time.sleep(5)
        answer = logcat_answer('"offer_file"')
        offer_text = read_private("files/phonelink/offer.txt").strip()
        if not report.add("offer_opened", "PASS" if answer and offer_text else "FAIL", "the QR text was read from the app's private file, not logged"):
            return 1
        offer = phonelink.parse_offer(offer_text)
        leaked = [line for line in adb("logcat", "-d", "-s", "PhoneAgent:I", check=False).splitlines() if offer["code"] in line]
        report.add("offer_not_in_logcat", "PASS" if not leaked else "FAIL", f"{len(leaked)} PhoneAgent lines hold the code")

        # 3. pair over the LAN
        phone = phonelink.Phone(state / "phone")
        try:
            record = phonelink.pair(phone, offer, "Workstation (device test)", host=args.lan, port=port, pairing_port=answer["pairing_port"])
            report.add("pair_over_lan", "PASS", f"paired with {record['device_name']}; pin matched the offer's", device_pin_prefix=record["device_pin"][:8])
        except phonelink.LinkError as error:
            report.add("pair_over_lan", "FAIL", str(error))
            return 1
        pairing = phone.pairing()
        status_code, _, body = phonelink.request(phone, pairing, "GET", "/v1/health")
        report.add("health_over_lan", "PASS" if status_code == 200 and b'"ok":true' in body else "FAIL", f"HTTP {status_code}")
        status_code, _, _ = phonelink.request(phone, pairing, "GET", "/v1/nope")
        report.add("off_list_404", "PASS" if status_code == 404 else "FAIL", f"HTTP {status_code}")

        # 5 and 6. over Tailscale, paired and unpaired
        if args.tailscale:
            tail = dict(pairing, addresses=[args.tailscale])
            try:
                status_code, _, _ = phonelink.request(phone, tail, "GET", "/v1/health")
                report.add("paired_key_over_tailscale", "PASS" if status_code == 200 else "FAIL", f"HTTP {status_code}")
            except phonelink.LinkError as error:
                report.add("paired_key_over_tailscale", "FAIL", str(error))
            stranger = phonelink.Phone(state / "stranger")
            stranger.ensure_identity()
            try:
                phonelink.request(stranger, tail, "GET", "/v1/health")
                report.add("unpaired_tailnet_peer_refused", "FAIL", "an unpaired key on the tailnet was served")
            except phonelink.NotPaired:
                report.add("unpaired_tailnet_peer_refused", "PASS", "403 before any request was read, from a real peer of the tailnet with an unpaired key")
            except phonelink.LinkError as error:
                report.add("unpaired_tailnet_peer_refused", "FAIL", f"not a 403: {error}")
        else:
            report.add("tailnet_checks", "SKIP", "no --tailscale address given")

        # 7. conformance through the bridge
        if not args.no_conformance:
            start(["--es", "action", "jobserver", "--es", "test_mode", "1"])
            changed.append(lambda: start(["--es", "action", "jobserver", "--es", "test_mode", "0"]))
            time.sleep(4)
            token = state / "any-token"
            token.write_text("not-the-job-token\n")
            os.chmod(token, 0o600)
            import conformance
            import jobclient
            from http.server import ThreadingHTTPServer  # noqa: F401
            bridge = phonelink.Bridge(("127.0.0.1", 0), phonelink.make_handler(phone))
            threading.Thread(target=bridge.serve_forever, daemon=True).start()
            client = jobclient.JobClient(f"http://127.0.0.1:{bridge.server_address[1]}", token_file=str(token))
            results = conformance.run(conformance.Context(client))
            bridge.shutdown()
            failed = {r["check"]: r["detail"] for r in results if r["result"] != "PASS"}
            ok = len(results) == 12 and list(failed) == ["auth"]
            report.add("conformance_through_bridge", "PASS" if ok else "FAIL",
                       f"{len(results) - len(failed)} of {len(results)} pass; failing: {sorted(failed)}", expected="11 of 12, only auth differs")
            start(["--es", "action", "jobserver", "--es", "test_mode", "0"])

        # 9. the screen-off probe
        if args.probe_minutes:
            adb("shell", "input", "keyevent", "KEYCODE_SLEEP")
            misses, answered = 0, 0
            for minute in range(args.probe_minutes):
                try:
                    code, _, _ = phonelink.request(phone, pairing, "GET", "/v1/health")
                    answered += code == 200
                    misses += code != 200
                except phonelink.LinkError:
                    misses += 1
                if minute + 1 < args.probe_minutes:
                    time.sleep(60)
            adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
            report.add("screen_off_probe", "PASS" if misses == 0 else "FAIL", f"{answered} of {args.probe_minutes} answered, screen off, over Wi-Fi")

        # 8. unpair
        try:
            phonelink.request(phone, pairing, "POST", "/gw/v1/unpair", b"{}", {"Content-Type": "application/json"})
            phone.forget()
            phone2 = pairing
            try:
                phonelink.request(phone, phone2, "GET", "/v1/health")
                report.add("refused_after_unpair", "FAIL", "served after unpairing")
            except phonelink.NotPaired:
                report.add("refused_after_unpair", "PASS", "403 after the phone unpaired itself")
        except phonelink.LinkError as error:
            report.add("refused_after_unpair", "FAIL", str(error))
        return 0 if all(r["result"] != "FAIL" for r in report.rows) else 1
    finally:
        for undo in reversed(changed):
            try:
                undo()
                time.sleep(2)
            except Exception as error:  # noqa: BLE001: cleanup must not hide the result
                print(f"cleanup step failed: {error}", file=sys.stderr)
        time.sleep(3)
        vault_after = json.loads(read_private("files/sessions/vault-switch.json") or "{}").get("mode")
        start(["--es", "action", "alwayson", "--es", "state", "status"])
        time.sleep(4)
        after = logcat_answer('"always_on"') or {}
        now_on = bool(after.get("always_on", (after.get("service") or {}).get("always_on", False)))
        report.add("left_as_found", "PASS" if (vault_after in (None, "off") and now_on == was_on) else "FAIL",
                   f"Always on {'on' if now_on else 'off'} (found {'on' if was_on else 'off'}); vault {vault_after or 'off'}")


if __name__ == "__main__":
    sys.exit(main())
