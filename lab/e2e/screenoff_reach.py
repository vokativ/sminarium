#!/usr/bin/env python3
"""Screen-off reachability of the PHONE path, overnight (issue #43; owner, 24 November 2026, D80).

The workstation is a paired phone (lab/client/phonelink.py, paired by the short code on the tablet's Pair screen, as lab/e2e/run.py pairs its
emulator). With the tablet's screen off and the lock screen showing, every INTERVAL seconds it calls two cheap routes of the host's listener
over TLS 1.3, on the tablet's Wi-Fi address and, when the workstation shares the tailnet, on its Tailscale address:

  GET /gw/v1/info   answered by the listener itself (the phone path alone)
  GET /v1/health    relayed to the job server on 127.0.0.1:8766 (the whole path)

No task is sent, so no model quota is used. Each cycle also samples the tablet read-only: wakefulness, lock screen, Doze (`dumpsys deviceidle get`),
the app's network state (`dumpsys netpolicy`), foreground service, held wake locks, power source, Wi-Fi signal; and pings the address from here.
A route that fails is tried twice more, 20 s apart; the first try's latency is what a phone would feel, the retries tell a lost cycle from a slow one.

  python3 lab/e2e/screenoff_reach.py run [--start-at 21:00] [--until 07:00 | --duration 900] [--interval 600]
        waits for START-AT (local time), queues on the tablet lock (scripts/tablet, up to the end of the window), then holds it until UNTIL
  scripts/tablet python3 lab/e2e/screenoff_reach.py recover --run-dir DIR       after a run that died: unpairs the id derived from the run folder's own certificate (a different saved id, or no certificate: exit 1, nothing unpaired), dashboard
  python3 lab/e2e/screenoff_reach.py summary --run-dir DIR                      the verdict again from cycles.jsonl

Nothing on the tablet is changed: no setting, no task, no sign-in. The screen is put to sleep with KEYCODE_SLEEP (again, and noted, if something wakes it).
The run's pairing is the one whose id (the first 16 hex characters of the SHA-256 of the probe certificate's pin, as PairingStore.idOf) is derived from the probe's own
certificate and saved before the code is submitted; only that id is unpaired at the end, never a phone matched by its display name, and the host's store is read back
to show it is gone and the other phones are still there. The pairing code is read from the screen into memory and never written anywhere. Results: <results>/screenoff-reach/<id>/
(cycles.jsonl, summary.json, notes.md), outside the repository.
Unit tests: python3 -m unittest lab/tests/test_screenoff_reach.py
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import ssl
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "lab" / "client"))
import run as E  # noqa: E402  (the e2e runner: the tablet guard, to_dashboard, the host's store, read_offer)
import phonelink as L  # noqa: E402

RESULTS = Path(os.environ.get("PBA_RESULTS", Path.home() / ".phone-based-agent-android-lab-auth" / "results")) / "screenoff-reach"
PACKAGE = E.PACKAGE
ROUTES = ("/gw/v1/info", "/v1/health")
ATTEMPTS, RETRY_SECONDS = 3, 20
SETTLE_SECONDS = 60  # after the sleep key, before the first cycle
MIN_CYCLES_FOR_VERDICT = 3
NAME_PREFIX = "Reach probe "
STOP = {"requested": False}


# ---------- pure logic (unit-tested in lab/tests/test_screenoff_reach.py) ----------

def next_local(hhmm, now=None):
    """The epoch second of the next HH:MM on the local clock, today if it is still ahead, else tomorrow."""
    now = time.time() if now is None else now
    hour, minute = (int(x) for x in hhmm.split(":"))
    local = time.localtime(now)
    target = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, hour, minute, 0, 0, 0, -1))
    return target if target > now else time.mktime((local.tm_year, local.tm_mon, local.tm_mday + 1, hour, minute, 0, 0, 0, -1))


def parse_power(power):
    """(wakefulness, [wake lock lines]) of `dumpsys power`: the active-lock section only (Android 13+ also prints a history that names released locks)."""
    wake = re.search(r"mWakefulness=(\w+)", power)
    section = re.search(r"^Wake Locks: size=\d+\n((?:[ \t]+\S.*\n)*)", power, re.M)
    return (wake.group(1) if wake else None), [line.strip() for line in (section.group(1).splitlines() if section else [])]


def parse_netpolicy(text, uid):
    """The app's line of `dumpsys netpolicy`: (procState, effective rules) or (None, None), and for the record the app's own line, `Device idle` and `Low Power Standby`."""
    line = re.search(r"procState=([A-Z_ ]+?),.*effective=([A-Z_,]+)\}", "\n".join(x for x in text.splitlines() if f"UID={uid} " in x))
    keep = [x.strip()[:300] for x in text.splitlines() if re.search(rf"^\s*UID={uid} |^\s*(Device idle|Low Power Standby)", x)][:6]
    return (line.group(1).strip() if line else None), (line.group(2) if line else None), keep


def parse_wifi(text):
    """RSSI (dBm), link speed (Mbps) and band frequency (MHz) from `dumpsys wifi`'s mWifiInfo line. The network name is never kept."""
    info = next((x for x in text.splitlines() if "mWifiInfo" in x), "")
    pick = lambda pattern: (lambda m: int(m.group(1)) if m else None)(re.search(pattern, info))  # noqa: E731
    return {"rssi": pick(r"RSSI: (-?\d+)"), "link_mbps": pick(r"Link speed: (\d+)Mbps"), "freq_mhz": pick(r"Frequency: (\d+)MHz")}


def classify(error):
    """A short category for a failed request: timeout, refused, not_paired, tls, unreachable, other."""
    if isinstance(error, L.NotPaired):
        return "not_paired"
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "timeout"
    text = str(error)
    if "timed out" in text:
        return "timeout"
    if "refused" in text:
        return "refused"
    if "no TLS service" in text or "not the paired device" in text:
        return "tls"
    if "could not reach" in text or "unreachable" in text.lower():
        return "unreachable"
    return "other"


def tailscale_peer(status, name):
    """The peer named `name` in `tailscale status --json` (its HostName, e.g. "Pixel Tablet", or the first label of its DNSName, "pixel-tablet"):
    {found, ip (first IPv4), online (the coordination server's view), last_seen, backend (this workstation's own state)}; found False and the rest None if the tailnet has no such peer."""
    for peer in (status.get("Peer") or {}).values():
        names = {str(peer.get("HostName", "")).lower(), str(peer.get("DNSName", "")).split(".")[0].lower()}
        if name.lower() in names:
            ips = [ip for ip in peer.get("TailscaleIPs", []) if "." in ip]
            return {"found": True, "ip": ips[0] if ips else None, "online": bool(peer.get("Online")), "last_seen": peer.get("LastSeen"), "backend": status.get("BackendState")}
    return {"found": False, "ip": None, "online": None, "last_seen": None, "backend": status.get("BackendState")}


def tailscale_target(status, name):
    """(ip, online) of that peer, (None, None) if the tailnet has no such peer."""
    peer = tailscale_peer(status, name)
    return peer["ip"], peer["online"]


def tailnet_summary(rows):
    """How often the tablet was online on the tailnet (the coordination server's view, read at every cycle) and when that changed: cycles online,
    offline and unknown, the state at the first and last cycle, and the cycle numbers where it flipped."""
    states = [(r["n"], r["tailnet"]["online"]) for r in rows if r.get("kind") == "cycle" and "tailnet" in r]
    flips = [nb for (_, a), (nb, b) in zip(states, states[1:]) if a is not None and b is not None and a != b]
    return {"online": sum(1 for _, s in states if s is True), "offline": sum(1 for _, s in states if s is False), "unknown": sum(1 for _, s in states if s is None),
            "first": states[0][1] if states else None, "last": states[-1][1] if states else None, "flipped_at_cycles": flips}


def percentile(values, share):
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


def screen_is_off(sample):
    return bool(sample) and sample.get("wakefulness") not in (None, "Awake") and bool(sample.get("keyguard"))


def summarise(rows, target):
    """Counts and latency for one address ("lan" or "tailscale") over the cycles whose screen was off and locked before and after the calls. A cycle is
    `answered` if every route got a 2xx within its attempts, `first_try` if every route did on its first attempt. Every cycle that sent a request is scored
    by its replies, whatever the tailnet's control plane said (review of #172: an offline-reported tablet that does not answer is a failure, not
    "not tested"); `peer_offline_cycles` reports the control plane's view beside it."""
    mine = [r for r in rows if r.get("kind") == "cycle" and target in r.get("probes", {})]
    off = [r for r in mine if r["screen_off"]]
    answered = [r for r in off if r["probes"][target]["answered"]]
    first = [r for r in off if r["probes"][target]["first_try"]]
    latencies = [a["ms"] for r in off for route in r["probes"][target]["routes"].values() for a in route[:1] if a["ok"]]
    out = {"cycles": len(mine), "screen_off_cycles": len(off), "screen_on_cycles": len(mine) - len(off),
           "peer_offline_cycles": sum(1 for r in off if r["probes"][target].get("peer_online") is False),
           "peer_offline_unanswered": sum(1 for r in off if r["probes"][target].get("peer_online") is False and not r["probes"][target]["answered"]),
           "answered": len(answered), "unanswered": len(off) - len(answered), "first_try": len(first),
           "first_try_ms": {"n": len(latencies), "p50": percentile(latencies, 0.5), "p95": percentile(latencies, 0.95), "max": max(latencies, default=None),
                            "mean": round(statistics.fmean(latencies), 1) if latencies else None}}
    if not mine:
        out["verdict"], out["why"] = "NOT_TESTED", "no call was made to this address (no such peer on the tailnet)"
    elif not off:
        out["verdict"], out["why"] = "NOT_TESTED", "no cycle had the screen off and locked"
    elif out["unanswered"]:
        out["verdict"], out["why"] = "FAIL", (f"{out['unanswered']} of {len(off)} cycles got no answer on some route after {ATTEMPTS} tries"
                                              + (f" ({out['peer_offline_unanswered']} of them with the tablet reported offline on the tailnet; "
                                                 f"{out['peer_offline_cycles']} cycles in all had that report)" if out["peer_offline_cycles"] else ""))
    elif len(off) < MIN_CYCLES_FOR_VERDICT:
        out["verdict"], out["why"] = "INCONCLUSIVE", f"only {len(off)} cycles with the screen off"
    elif out["first_try"] < 0.95 * len(off):
        out["verdict"], out["why"] = "FAIL", f"only {out['first_try']} of {len(off)} cycles answered on the first try (95% needed)"
    else:
        out["verdict"], out["why"] = "PASS", f"{len(answered)} of {len(off)} cycles answered, {out['first_try']} on the first try"
    return out


def pairing_id_of_pin(pin):
    """The host's id of the phone with this pin, as PairingStore.idOf: the first 16 hex characters of the SHA-256 of the pin string (UTF-8)."""
    return hashlib.sha256(pin.encode()).hexdigest()[:16]


def certificate_pairing_id(phone):
    """The id the host gives the pairing of the certificate already in the run folder's phone directory; StepFailed if there is none (a certificate is never
    made here: an id derived from a new one would belong to no pairing of this run)."""
    if not phone.cert.exists():
        raise E.StepFailed(f"the run folder holds no probe certificate ({phone.cert}), so the ownership of a pairing cannot be verified; nothing was unpaired")
    return pairing_id_of_pin(L.pin_of_der_certificate(ssl.PEM_cert_to_DER_cert(phone.cert.read_text())))


def expected_pairing_id(phone):
    """The id the host will give the probe's pairing, derived from the probe's own certificate before any code is submitted (review of #172: never from
    the display name, which the host does not keep unique)."""
    phone.ensure_identity()
    return certificate_pairing_id(phone)


def find_mine(phones, pid):
    """The id `pid` if the host's list [(id, name)] holds that id, else None. The match is by the certificate-derived id alone."""
    if not pid or not re.fullmatch(r"[0-9a-f]{16}", pid):
        raise E.StepFailed(f"not a pairing id: {pid!r}; nothing was unpaired")
    return pid if any(p == pid for p, _ in phones) else None


# ---------- the run ----------

class Probe:
    def __init__(self, folder, args):
        self.folder, self.args = Path(folder), args
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        self.state_path = self.folder / "state.json"
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        self.tablet = E.GuardedDevice(E.TABLET_SERIAL, "tablet")
        self.phone = L.Phone(self.folder / "phone")

    def save(self):
        temporary = self.folder / ".state.json.tmp"
        temporary.write_text(json.dumps(self.state, indent=1))
        os.replace(temporary, self.state_path)

    def note(self, text):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        print(line, flush=True)
        with open(self.folder / "notes.md", "a", encoding="utf-8") as out:
            out.write(line + "\n")

    def row(self, data):
        with open(self.folder / "cycles.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps({"t": round(time.time(), 1), "iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **data}) + "\n")

    # --- the tablet, read-only ---
    def uid(self):
        found = re.search(r"uid:(\d+)", self.tablet.shell(f"pm list packages -U {PACKAGE}"))
        return found.group(1) if found else None

    def facts(self, uid):
        t = self.tablet
        apk = t.shell(f"pm path {PACKAGE}").strip().splitlines()[:1]
        digest = (t.shell(f"sha256sum {apk[0].split(':', 1)[-1]}").split() or [None])[0] if apk else None
        package = t.shell(f"dumpsys package {PACKAGE}")
        return {"apk_sha256": digest, "version": (re.search(r"versionName=(\S+)", package) or [None, None])[1],
                "last_update": (re.search(r"lastUpdateTime=(.+)", package) or [None, None])[1],
                "android": t.shell("getprop ro.build.version.release").strip(),
                "on_battery_allowlist": PACKAGE in t.shell("dumpsys deviceidle whitelist"),
                "stay_on_while_plugged_in": t.shell("settings get global stay_on_while_plugged_in").strip(),
                "screen_off_timeout": t.shell("settings get system screen_off_timeout").strip(), "uid": uid}

    def sample(self, uid):
        t = self.tablet
        wakefulness, locks = parse_power(t.shell("dumpsys power"))
        procstate, effective, netlines = parse_netpolicy(t.shell("dumpsys netpolicy"), uid)
        idle = {k: t.shell(f"dumpsys deviceidle get {k}").strip() for k in ("deep", "light", "charging", "screen", "network")}
        battery = t.shell("dumpsys battery")
        return {"wakefulness": wakefulness, "keyguard": "isKeyguardShowing=true" in t.shell("dumpsys window | grep isKeyguardShowing"),
                "deviceidle": idle, "uid_state": t.shell(f"am get-uid-state {uid}").strip(), "net_procstate": procstate, "net_effective": effective,
                "net_lines": netlines, "foreground_service": "isForeground=true" in t.shell(f"dumpsys activity services {PACKAGE}"),
                "wake_locks_of_app": [x[:160] for x in locks if PACKAGE in x or "phoneagent" in x],
                "ac": "AC powered: true" in battery, "usb": "USB powered: true" in battery,
                "battery_level": int((re.search(r"level: (\d+)", battery) or [0, -1])[1]),
                "battery_temp_dc": int((re.search(r"temperature: (-?\d+)", battery) or [0, -1])[1]),
                "wifi": parse_wifi(t.shell("dumpsys wifi | grep mWifiInfo"))}

    def sleep_screen(self):
        """The sleep key until the screen is off with the lock screen showing (three tries); the last sample, whatever it shows."""
        sample = None
        for _ in range(3):
            self.tablet.shell("input keyevent KEYCODE_SLEEP")
            time.sleep(6)
            wakefulness, _ = parse_power(self.tablet.shell("dumpsys power"))
            sample = {"wakefulness": wakefulness, "keyguard": "isKeyguardShowing=true" in self.tablet.shell("dumpsys window | grep isKeyguardShowing")}
            if screen_is_off(sample):
                break
        return sample

    # --- the calls ---
    def request(self, address, route):
        """One GET on a fresh connection, as a phone would: (ok, status, ms, error category or None, body bytes)."""
        pairing = {**self.phone.pairing(), "addresses": [address]}
        start = time.monotonic()
        try:
            tls, _, _ = L.open_connection(self.phone, pairing)
            connected = time.monotonic()
            tls.settimeout(30)
            with tls:
                tls.sendall(f"GET {route} HTTP/1.0\r\nConnection: close\r\n\r\n".encode())
                status, _, body = L.read_reply(tls)
            done = time.monotonic()
            return {"ok": 200 <= status < 300, "status": status, "ms": round((done - start) * 1000), "connect_ms": round((connected - start) * 1000),
                    "error": None if 200 <= status < 300 else f"http_{status}", "body_bytes": len(body or b"")}
        except (L.LinkError, OSError) as error:
            return {"ok": False, "status": None, "ms": round((time.monotonic() - start) * 1000), "error": classify(error), "detail": str(error)[:160]}

    def call_target(self, address, tries=ATTEMPTS):
        routes, first_try, answered = {}, True, True
        for route in ROUTES:
            attempts = []
            for number in range(tries):
                if number:
                    self.sleep(RETRY_SECONDS)
                attempts.append(self.request(address, route))
                if attempts[-1]["ok"] or STOP["requested"]:
                    break
            routes[route] = attempts
            first_try &= attempts[0]["ok"]
            answered &= any(a["ok"] for a in attempts)
        return {"address_kind": None, "routes": routes, "first_try": first_try, "answered": answered}

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not STOP["requested"]:
            time.sleep(min(2, max(0, end - time.monotonic())))

    def ping(self, address):
        done = subprocess.run(["ping", "-c", "1", "-W", "2", address], capture_output=True, text=True, check=False)
        found = re.search(r"time=([\d.]+) ms", done.stdout)
        return float(found.group(1)) if found else None

    def lan_only(self):
        return bool(self.state.get("lan_only"))

    def tailnet_state(self):
        """The tablet's place on the tailnet, read-only from `tailscale status --json` on this workstation, for every cycle (the tablet's own Tailscale app
        can drop out, as it did on 24 November 2026): found, ip, online (the coordination server's view), last_seen, and this workstation's backend state.
        A --lan-only run never runs `tailscale` (review of #184): the state is unknown."""
        if self.lan_only():
            return {"found": None, "ip": None, "online": None, "last_seen": None, "backend": None}
        try:
            done = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=20, check=False)
            return tailscale_peer(json.loads(done.stdout), self.args.tailscale_name) if done.returncode == 0 else {"found": None, "ip": None, "online": None, "last_seen": None, "backend": None}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {"found": None, "ip": None, "online": None, "last_seen": None, "backend": None}

    def tailnet(self):
        state = self.tailnet_state()
        return state["ip"], state["online"]

    def cycle(self, number, uid, lan, tailscale_ip, baseline=False):
        before = self.sample(uid)
        woke = not baseline and not screen_is_off(before)
        if woke:
            self.note(f"cycle {number}: the screen was on or unlocked ({before['wakefulness']}, keyguard {before['keyguard']}); sleep key sent")
            self.sleep_screen()
            self.sleep(SETTLE_SECONDS)
            before = self.sample(uid)
        lan_only = self.lan_only()
        tailnet = self.tailnet_state()
        tailscale_ip = None if lan_only else (tailnet["ip"] or tailscale_ip)
        probes = {}
        targets = [("lan", lan)] + ([("tailscale", tailscale_ip)] if tailscale_ip and not lan_only else [])  # the selected routes alone: no Tailscale call, no retry budget
        for kind, address in targets:
            online = tailnet["online"] if kind == "tailscale" else None
            result = self.call_target(address, ATTEMPTS)  # the same retry budget whatever the control plane says; `online` is diagnostic only
            result.update(address_kind=kind, ping_ms=self.ping(address), peer_online=online)
            probes[kind] = result
        after = self.sample(uid)
        off = screen_is_off(before) and screen_is_off(after)
        self.row({"kind": "cycle", "n": number, "screen_off": off, "woke_before": woke, **({} if lan_only else {"tailnet": tailnet}),
                  "before": before, "after": after, "probes": probes})
        brief = " ".join(f"{k}={'ok' if p['answered'] else 'NO ANSWER'}{'' if p['first_try'] else '(retry)'}:{p['routes'][ROUTES[1]][0]['ms']}ms"
                         f" ping={p['ping_ms']}" for k, p in probes.items())
        shown = "" if lan_only else f" tablet-on-tailnet={ {True: 'online', False: 'offline', None: 'unknown'}[tailnet['online']] }"
        self.note(f"cycle {number}: screen_off={off} deep={before['deviceidle']['deep']} light={before['deviceidle']['light']} "
                  f"net={before['net_procstate']}{shown} {brief}")
        return off

    # --- pairing ---
    def pair(self):
        t = self.tablet
        name = NAME_PREFIX + secrets.token_hex(3)
        E.to_dashboard(t)
        before = [pid for pid, _ in E.host_phones(t)]
        expected = expected_pairing_id(self.phone)
        if expected in before:
            raise E.StepFailed(f"the host already holds a pairing with the probe's id {expected}; nothing was submitted")
        self.state.update(name=name, phones_before=before, phone_dir=str(self.phone.dir), pairing_id=expected)  # saved before the code is submitted
        self.save()
        code, address = E.read_offer(t)
        host, _, port = address.partition(":")
        self.state["submitted"] = True
        self.save()
        L.pair_with_code(self.phone, code.replace(" ", ""), host, int(port), name)
        pid = None
        for _ in range(15):
            pid = find_mine(E.host_phones(t), expected)
            if pid:
                break
            time.sleep(1)
        if not pid:
            raise E.StepFailed("the host stored no pairing for the workstation")
        self.state.update(lan=host)
        self.save()
        E.to_dashboard(t)  # the pairing screen closes its offer
        return host, pid

    def unpair(self):
        """Removes this run's pairing from the host by its id and checks that it is gone and the others are still there. Only a run that submitted a code
        is ever cleaned, and only the id derived from the certificate in its own run folder: a mistyped run folder, another phone with the same display
        name, or a saved id that differs from the certificate's (run folders of older versions kept an id picked by display name) is never touched
        (reviews of #172 and #184). A saved id is not needed: a run killed after the host stored its pairing but before the id was saved is found by the
        certificate. StepFailed when the ownership cannot be verified (no certificate, or a different saved id)."""
        t = self.tablet
        if not self.state.get("submitted"):
            self.note("cleanup: this run submitted no code, so it has no pairing; nothing was unpaired")
            return
        expected = certificate_pairing_id(self.phone)
        saved = self.state.get("pairing_id")
        if saved and saved != expected:
            raise E.StepFailed(f"the saved pairing id {saved!r} is not the id {expected} derived from this run's certificate (a run folder of an older version "
                               f"chose it by display name); nothing was unpaired")
        E.to_dashboard(t)
        phones = E.host_phones(t)
        pid = find_mine(phones, expected)
        before = self.state.get("phones_before", [])
        if not pid:
            self.note("cleanup: the host holds no pairing of this run")
        else:
            left = E.host_unpair(t, pid)
            kept = [p for p, _ in left]
            lost = [p for p in before if p not in kept]
            self.note(f"cleanup: unpaired the run's pairing {pid}; the host's store holds {len(left)} phone(s), none of them this run's"
                      + (f"; WARNING: {len(lost)} phone(s) paired before the run are gone" if lost else "; every phone paired before the run is still there"))
        self.phone.forget()
        E.to_dashboard(t)
        self.state["cleaned"] = True  # only once every required step has completed
        self.save()

    def summary(self):
        rows = [json.loads(line) for line in (self.folder / "cycles.jsonl").read_text().splitlines() if line] if (self.folder / "cycles.jsonl").exists() else []
        lan_only = bool(self.state.get("lan_only"))
        tailscale = summarise([], "tailscale") if lan_only else summarise(rows, "tailscale")  # a LAN-only run scores the LAN alone
        if lan_only:
            tailscale["why"] = "not tested: a --lan-only run"
        out = {"lan": summarise(rows, "lan"), "tailscale": tailscale, "tablet_on_tailnet": tailnet_summary(rows),
               "deep_idle_seen": sorted({r["before"]["deviceidle"]["deep"] for r in rows if r.get("kind") == "cycle"}),
               "light_idle_seen": sorted({r["before"]["deviceidle"]["light"] for r in rows if r.get("kind") == "cycle"}),
               "net_procstates": sorted({str(r["before"]["net_procstate"]) for r in rows if r.get("kind") == "cycle"}),
               "net_effective": sorted({str(r["before"]["net_effective"]) for r in rows if r.get("kind") == "cycle"}),
               "foreground_service_every_cycle": all(r["before"]["foreground_service"] for r in rows if r.get("kind") == "cycle"),
               "woke_cycles": sum(1 for r in rows if r.get("woke_before")),
               "charging_every_cycle": all(r["before"]["ac"] or r["before"]["usb"] for r in rows if r.get("kind") == "cycle"),
               # how the run ended (review of #172): "window" only when the loop reached the end of its window; "stopped" or "error" otherwise, so a
               # per-address PASS of a cut-short run is never read as a whole-window PASS; cleanup "ok" only once the run's pairing is gone
               "ended": self.state.get("ended"), "cleanup": "ok" if self.state.get("cleaned") else ("failed" if self.state.get("submitted") else "nothing to clean")}
        out["routes_required"] = ["lan"] if lan_only else ["lan", "tailscale"]
        verdicts = [out[k]["verdict"] for k in ("lan", "tailscale") if out[k]["verdict"] != "NOT_TESTED"]  # tailscale is NOT_TESTED in a LAN-only run
        covered = all(out[k]["verdict"] != "NOT_TESTED" for k in out["routes_required"])  # a dual-route run without Tailscale coverage is never a PASS
        out["run_verdict"] = ("PASS" if out["ended"] == "window" and out["cleanup"] != "failed" and covered and verdicts and all(v == "PASS" for v in verdicts)
                              else "FAIL" if "FAIL" in verdicts else "INCOMPLETE")
        out["lan_only"] = lan_only
        (self.folder / "summary.json").write_text(json.dumps(out, indent=1) + "\n")
        return out


def cmd_hold(args):
    E.require_lock("hold")
    folder = Path(args.run_dir)
    run = Probe(folder, args)
    deadline = args.deadline or time.time() + args.duration  # --duration counts from the moment the lock is held (the dry run)
    signal.signal(signal.SIGTERM, lambda *_: STOP.update(requested=True))
    signal.signal(signal.SIGHUP, lambda *_: STOP.update(requested=True))
    signal.signal(signal.SIGINT, lambda *_: STOP.update(requested=True))
    left = deadline - time.time()
    if left < SETTLE_SECONDS + MIN_CYCLES_FOR_VERDICT * args.interval:
        run.note(f"hold: only {int(left)} s left in the window: too little for {MIN_CYCLES_FOR_VERDICT} cycles; nothing was paired")
        return 3
    run.state["lan_only"] = bool(args.lan_only)
    run.save()
    uid = run.uid()
    paired = False
    try:
        E.to_dashboard(run.tablet)
        facts = run.facts(uid)
        tailscale_ip, online = run.tailnet()
        run.note(f"start: app {facts['version']} sha256 {str(facts['apk_sha256'])[:12]}, Android {facts['android']}, stay_on_while_plugged_in={facts['stay_on_while_plugged_in']}, "
                 f"tailscale peer {args.tailscale_name}: "
                 f"{'not used (--lan-only)' if run.lan_only() else 'no such peer' if online is None else ('online' if online else 'offline')} ({tailscale_ip}); window ends "
                 f"{time.strftime('%H:%M', time.localtime(deadline))}, interval {args.interval} s")
        lan, pid = run.pair()
        paired = True
        run.note(f"paired the workstation as {run.state['name']} (id {pid}); LAN address {lan}")
        run.row({"kind": "start", "facts": facts, "tailscale_ip": tailscale_ip, "tailscale_online": online, "lan": lan})
        run.cycle(0, uid, lan, tailscale_ip, baseline=True)  # screen on: the baseline the screen-off cycles are compared with; never counted
        shot = run.sleep_screen()
        run.note(f"screen: {shot}")
        run.sleep(SETTLE_SECONDS)
        start = time.monotonic()
        number = 1
        while not STOP["requested"]:
            due = start + (number - 1) * args.interval
            if time.time() + max(0, due - time.monotonic()) > deadline:
                break
            run.sleep(max(0, due - time.monotonic()))
            if STOP["requested"]:
                break
            tailscale_ip = run.tailnet()[0] or tailscale_ip
            run.cycle(number, uid, lan, tailscale_ip)
            number += 1
        run.state["ended"] = "stopped" if STOP["requested"] else "window"
        run.save()  # the outcome is kept before the cleanup, whatever the cleanup does
        run.note("loop ended" + (" (stop requested)" if STOP["requested"] else " (end of the window)"))
    except Exception as error:  # noqa: BLE001 - reported; the cleanup below still runs
        run.state["ended"] = "error"
        run.save()
        run.note(f"FAILED: {type(error).__name__}: {error}")
    finally:
        try:
            if paired or run.state.get("submitted"):
                run.unpair()
            else:
                E.to_dashboard(run.tablet)
        except Exception as error:  # noqa: BLE001
            run.note(f"cleanup FAILED: {type(error).__name__}: {error}; run `scripts/tablet python3 lab/e2e/screenoff_reach.py recover --run-dir {folder}`")
        result = run.summary()
        run.note("summary: " + json.dumps({k: (v["verdict"], v["why"]) for k, v in result.items() if isinstance(v, dict) and "verdict" in v}))
        run.note("tablet on the tailnet: " + json.dumps(result["tablet_on_tailnet"]))
        run.note(f"run: {result['run_verdict']} (ended: {result['ended']}, cleanup: {result['cleanup']})")
    return 0 if result["run_verdict"] == "PASS" else 1


def cmd_recover(args):
    E.require_lock("recover")
    folder = Path(args.run_dir) if args.run_dir else sorted(p for p in RESULTS.iterdir() if (p / "state.json").exists())[-1]
    run = Probe(folder, args)
    if run.state.get("cleaned"):
        print(f"{folder}: already cleaned up")
        return 0
    try:
        run.unpair()
    except Exception as error:  # noqa: BLE001 - ownership not verified, or the host did not unpair: a failure, never an exit 0
        run.note(f"recover FAILED: {type(error).__name__}: {error}")
        run.summary()
        return 1
    run.summary()
    return 0


def cmd_summary(args):
    print(json.dumps(Probe(args.run_dir, args).summary(), indent=1))
    return 0


def cmd_run(args):
    """Waits for START-AT, then execs scripts/tablet (queue on the lock) around `hold`: exec, so the lock holder is this process's replacement and a
    signal reaches the wrapper that keeps the tablet until the cleanup is done."""
    now = time.time()
    start = next_local(args.start_at, now) if args.start_at else now
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + "Z-" + secrets.token_hex(3)
    folder = RESULTS / stamp
    folder.mkdir(mode=0o700, parents=True)
    if args.duration:  # the dry run: the window is DURATION seconds from the moment the lock is held; the lock wait is LOCK_WAIT
        window, wait = ["--duration", str(args.duration)], args.lock_wait
        print(f"run folder {folder}; {args.duration} s from the moment the tablet lock is held (queue up to {wait} s)", flush=True)
    else:
        deadline = next_local(args.until, start)
        if deadline <= start:
            raise SystemExit("the window ends before it starts")
        window, wait = ["--deadline", str(deadline)], max(60, int(deadline - start - SETTLE_SECONDS - MIN_CYCLES_FOR_VERDICT * args.interval))
        print(f"run folder {folder}; start {time.strftime('%Y-%m-%d %H:%M', time.localtime(start))}, window ends "
              f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(deadline))} (queue up to {wait} s)", flush=True)
    while time.time() < start:
        time.sleep(min(30, max(0.5, start - time.time())))
    environ = dict(os.environ, TABLET_LOCK_WAIT=str(wait), TABLET_WHY="screen-off reachability of the phone path (lab/e2e/screenoff_reach.py, issue #43)")
    command = [str(REPO / "scripts" / "tablet"), sys.executable, str(Path(__file__).resolve()), "hold", "--run-dir", str(folder), *window,
               "--interval", str(args.interval), "--tailscale-name", args.tailscale_name, *(["--lan-only"] if args.lan_only else [])]
    os.chdir(REPO)
    os.execve(command[0], command, environ)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func in (("run", cmd_run), ("hold", cmd_hold), ("recover", cmd_recover), ("summary", cmd_summary)):
        p = sub.add_parser(name, help=argparse.SUPPRESS if name == "hold" else None)
        p.set_defaults(func=func)
        p.add_argument("--tailscale-name", default="pixel-tablet", help="the tablet's name on the tailnet (`tailscale status`)")
        p.add_argument("--interval", type=int, default=600)
        if name in ("run", "hold"):
            p.add_argument("--lan-only", action="store_true", help="a LAN-only run (no Tailscale coverage needed); its PASS is recorded as lan_only, not dual-route evidence")
        if name == "run":
            p.add_argument("--start-at", help="HH:MM local time to start queueing for the lock (default: now)")
            p.add_argument("--until", default="07:00", help="HH:MM local time the window ends")
            p.add_argument("--duration", type=int, help="seconds, counted from the moment the lock is held, instead of --until (the dry run: 900)")
            p.add_argument("--lock-wait", type=int, default=14400, help="with --duration: seconds to queue for the lock")
        if name == "hold":
            p.add_argument("--run-dir", required=True)
            p.add_argument("--deadline", type=float)
            p.add_argument("--duration", type=int)
        if name in ("recover", "summary"):
            p.add_argument("--run-dir")
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
