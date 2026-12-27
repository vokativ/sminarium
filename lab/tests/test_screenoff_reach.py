"""lab/e2e/screenoff_reach.py without the tablet: the window clock, the parsers of the tablet's read-only dumps, the failure classes, the tailnet peer, the
cycle summary and its verdict, finding the run's own pairing, and one real call of the probe against a throwaway TLS 1.3 listener.
Run: python3 -m unittest lab/tests/test_screenoff_reach.py"""
import hashlib
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

E2E = Path(__file__).resolve().parents[1] / "e2e"
sys.path.insert(0, str(E2E))
import screenoff_reach as S  # noqa: E402

POWER = """Power Manager State:
  mWakefulness=Asleep
Wake Locks: size=2
  PARTIAL_WAKE_LOCK              'phoneagent:session' ACQ=-3s (uid=10234 pid=99)
  PARTIAL_WAKE_LOCK              'WindowManager' ACQ=-9s (uid=1000 pid=1)

Wake Locks history:
  PARTIAL_WAKE_LOCK 'old' released
"""
NETPOLICY = """Network policy:
  Device idle: false
UID=10234 procState=FGS ,x,y effective=NONE}
UID=10999 procState=CACHED, effective=BACKGROUND}
"""


def row(n, off, answered=True, first=True, ms=40, online=None, kind="lan"):
    attempt = {"ok": answered, "status": 200 if answered else None, "ms": ms}
    probe = {"answered": answered, "first_try": first, "peer_online": online, "routes": {"/gw/v1/info": [attempt], "/v1/health": [attempt]}}
    return {"kind": "cycle", "n": n, "screen_off": off, "probes": {kind: probe}}


class PureTest(unittest.TestCase):
    def test_next_local_is_today_when_ahead_and_tomorrow_when_past(self):
        noon = time.mktime((2026, 11, 24, 12, 0, 0, 0, 0, -1))
        self.assertEqual(S.next_local("21:00", noon), time.mktime((2026, 11, 24, 21, 0, 0, 0, 0, -1)))
        self.assertEqual(S.next_local("07:00", noon), time.mktime((2026, 11, 25, 7, 0, 0, 0, 0, -1)))
        self.assertEqual(S.next_local("12:00", noon), time.mktime((2026, 11, 25, 12, 0, 0, 0, 0, -1)))

    def test_power_reads_the_active_locks_only(self):
        wake, locks = S.parse_power(POWER)
        self.assertEqual(wake, "Asleep")
        self.assertEqual(len(locks), 2)
        self.assertTrue(any("phoneagent:session" in x for x in locks))
        self.assertFalse(any("old" in x for x in locks))

    def test_netpolicy_reads_this_apps_line(self):
        state, effective, lines = S.parse_netpolicy(NETPOLICY, "10234")
        self.assertEqual((state, effective), ("FGS", "NONE"))
        self.assertTrue(any("Device idle" in x for x in lines))
        self.assertEqual(S.parse_netpolicy(NETPOLICY, "1")[:2], (None, None))

    def test_wifi_keeps_numbers_and_no_name(self):
        info = S.parse_wifi('  mWifiInfo SSID: "Home", BSSID: aa:bb, RSSI: -58, Link speed: 866Mbps, Frequency: 5180MHz, Net ID: 3')
        self.assertEqual(info, {"rssi": -58, "link_mbps": 866, "freq_mhz": 5180})
        self.assertNotIn("Home", json.dumps(info))

    def test_failures_are_classed(self):
        self.assertEqual(S.classify(S.L.NotPaired("x")), "not_paired")
        self.assertEqual(S.classify(socket.timeout()), "timeout")
        self.assertEqual(S.classify(S.L.LinkError("could not reach the device (timed out)")), "timeout")
        self.assertEqual(S.classify(S.L.LinkError("could not reach the device ([Errno 111] Connection refused)")), "refused")
        self.assertEqual(S.classify(S.L.LinkError("no TLS service at 1.2.3.4:8771 (x)")), "tls")
        self.assertEqual(S.classify(S.L.LinkError("could not reach the device (No route to host)")), "unreachable")

    def test_tailnet_peer_by_name(self):
        status = {"Peer": {"a": {"HostName": "Pixel Tablet", "DNSName": "pixel-tablet.example.ts.net.", "TailscaleIPs": ["100.101.2.40", "fd7a::1"], "Online": False},
                           "b": {"HostName": "other", "TailscaleIPs": ["100.1.1.1"], "Online": True}}}
        self.assertEqual(S.tailscale_target(status, "pixel-tablet"), ("100.101.2.40", False))
        self.assertEqual(S.tailscale_target(status, "none"), (None, None))
        self.assertEqual(S.tailscale_target({}, "x"), (None, None))
        peer = S.tailscale_peer({"BackendState": "Running", "Peer": {"a": {"HostName": "Pixel Tablet", "TailscaleIPs": ["100.101.2.40"], "Online": False,
                                                                         "LastSeen": "2026-11-23T17:48:02Z"}}}, "Pixel Tablet")
        self.assertEqual(peer, {"found": True, "ip": "100.101.2.40", "online": False, "last_seen": "2026-11-23T17:48:02Z", "backend": "Running"})
        self.assertEqual(S.tailscale_peer({"BackendState": "Stopped"}, "x"), {"found": False, "ip": None, "online": None, "last_seen": None, "backend": "Stopped"})

    def test_tailnet_summary_counts_states_and_flips(self):
        rows = [{"kind": "cycle", "n": n, "tailnet": {"online": s}} for n, s in enumerate([False, False, True, True, None, False])]
        self.assertEqual(S.tailnet_summary(rows), {"online": 2, "offline": 3, "unknown": 1, "first": False, "last": False, "flipped_at_cycles": [2]})
        self.assertEqual(S.tailnet_summary([])["first"], None)

    def test_percentile(self):
        self.assertIsNone(S.percentile([], 0.5))
        self.assertEqual(S.percentile([5, 1, 3], 0.5), 3)
        self.assertEqual(S.percentile(list(range(101)), 0.95), 95)

    def test_screen_off_needs_the_lock_screen_too(self):
        self.assertTrue(S.screen_is_off({"wakefulness": "Asleep", "keyguard": True}))
        self.assertFalse(S.screen_is_off({"wakefulness": "Asleep", "keyguard": False}))
        self.assertFalse(S.screen_is_off({"wakefulness": "Awake", "keyguard": True}))
        self.assertFalse(S.screen_is_off(None))

    def test_the_pairing_id_is_derived_as_the_host_does(self):
        self.assertEqual(S.pairing_id_of_pin("a" * 43), hashlib.sha256(b"a" * 43).hexdigest()[:16])  # PairingStore.idOf: 16 hex of SHA-256 of the pin

    def test_the_run_finds_only_the_certificate_derived_id(self):
        mine = ("aaaaaaaaaaaaaaaa", "Reach probe 12a4b6")
        twin = ("bbbbbbbbbbbbbbbb", "Reach probe 12a4b6")  # an earlier pairing with the same display name
        self.assertEqual(S.find_mine([twin, mine], mine[0]), mine[0])
        self.assertIsNone(S.find_mine([twin], mine[0]))  # the same name is never the run's phone
        self.assertIsNone(S.find_mine([("cccccccccccccccc", "renamed")], mine[0]))
        self.assertRaises(S.E.StepFailed, lambda: S.find_mine([twin], ""))  # an empty state names nothing
        self.assertRaises(S.E.StepFailed, lambda: S.find_mine([twin], "Reach probe 12a4b6"))

    def probe_in(self, folder, **state):
        probe = S.Probe(Path(folder) / "run", type("A", (), {"tailscale_name": "x", "interval": 1, "run_dir": str(Path(folder) / "run")})())
        probe.tablet = object()
        probe.state.update(state)
        return probe

    def host(self, phones):
        """Replaces the tablet calls of the cleanup: returns the list of unpaired ids and the number of times the dashboard was opened."""
        calls, dashboard = [], []
        S.E.to_dashboard = lambda t: dashboard.append(1)
        S.E.host_phones = lambda t: list(phones)
        S.E.host_unpair = lambda t, pid: calls.append(pid) or [p for p in phones if p[0] != pid]
        return calls, dashboard

    def setUp(self):
        self.originals = (S.E.to_dashboard, S.E.host_phones, S.E.host_unpair, S.E.require_lock)

    def tearDown(self):
        S.E.to_dashboard, S.E.host_phones, S.E.host_unpair, S.E.require_lock = self.originals

    def test_cleanup_revokes_exactly_the_certificate_id_not_a_twin_name(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            mine = S.expected_pairing_id(probe.phone)
            probe.state.update(submitted=True, name="Reach probe 12a4b6", pairing_id=mine)
            twin = ("bbbbbbbbbbbbbbbb", "Reach probe 12a4b6")
            calls, _ = self.host([twin])  # only a twin: the run's submission never stored
            probe.unpair()
            self.assertEqual(calls, [])
            calls, _ = self.host([twin, (mine, "Reach probe 12a4b6")])
            probe.unpair()
            self.assertEqual(calls, [mine])

    def test_recovery_rejects_a_saved_id_that_is_not_the_certificates(self):
        """Run folders of older versions kept an id chosen by display name: the twin's id must never be unpaired (review of #184)."""
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            mine = S.expected_pairing_id(probe.phone)
            twin = "bbbbbbbbbbbbbbbb"
            probe.state.update(submitted=True, name="Reach probe 12a4b6", pairing_id=twin)
            calls, dashboard = self.host([(twin, "Reach probe 12a4b6"), (mine, "Reach probe 12a4b6")])
            self.assertRaises(S.E.StepFailed, probe.unpair)
            self.assertEqual((calls, dashboard), ([], []))
            self.assertNotIn("cleaned", probe.state)

    def test_recovery_finds_the_certificates_pairing_when_the_id_was_never_saved(self):
        """The process died after the host stored the pairing and before the id reached the state file."""
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            mine = S.expected_pairing_id(probe.phone)
            probe.state.update(submitted=True, name="Reach probe 12a4b6")
            calls, _ = self.host([("bbbbbbbbbbbbbbbb", "Reach probe 12a4b6"), (mine, "Reach probe 12a4b6")])
            probe.unpair()
            self.assertEqual(calls, [mine])
            self.assertTrue(probe.state["cleaned"])
            # and nothing stored for the certificate: nothing to unpair, the run is clean
            probe.state.pop("cleaned")
            calls, _ = self.host([("bbbbbbbbbbbbbbbb", "Reach probe 12a4b6")])
            probe.unpair()
            self.assertEqual(calls, [])
            self.assertTrue(probe.state["cleaned"])

    def test_a_submitted_run_without_its_certificate_cannot_be_verified(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            probe.state.update(submitted=True, name="Reach probe 12a4b6", pairing_id="aaaaaaaaaaaaaaaa")
            calls, dashboard = self.host([("aaaaaaaaaaaaaaaa", "Reach probe 12a4b6")])
            self.assertFalse(probe.phone.cert.exists())
            self.assertRaises(S.E.StepFailed, probe.unpair)
            self.assertFalse(probe.phone.cert.exists())  # no certificate is made to verify against
            self.assertEqual((calls, dashboard), ([], []))
            self.assertNotIn("cleaned", probe.state)

    def test_recover_exits_non_zero_when_ownership_cannot_be_verified(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            mine = S.expected_pairing_id(probe.phone)
            probe.state.update(submitted=True, pairing_id="bbbbbbbbbbbbbbbb")
            probe.save()
            S.E.require_lock = lambda what: None
            calls, _ = self.host([(mine, "Reach probe 12a4b6")])
            args = type("A", (), {"tailscale_name": "x", "interval": 1, "run_dir": str(probe.folder)})()
            self.assertEqual(S.cmd_recover(args), 1)
            self.assertEqual(calls, [])
            probe.state.pop("pairing_id")
            probe.save()
            self.assertEqual(S.cmd_recover(args), 0)
            self.assertEqual(calls, [mine])

    def test_a_run_that_submitted_no_code_unpairs_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = self.probe_in(folder)
            probe.tablet = None
            probe.state.update(name="Reach probe 12a4b6", pairing_id="aaaaaaaaaaaaaaaa")
            probe.unpair()
            self.assertNotIn("cleaned", probe.state)

    def test_cleanup_of_a_run_that_submitted_nothing_touches_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            probe = S.Probe(Path(folder) / "typo", type("A", (), {"tailscale_name": "x", "interval": 1})())
            probe.tablet = None  # any call to the tablet would fail
            probe.unpair()
            self.assertNotIn("cleaned", probe.state)
            self.assertEqual(probe.summary()["run_verdict"], "INCOMPLETE")


class SummaryTest(unittest.TestCase):
    def test_pass_when_every_screen_off_cycle_answers_first_time(self):
        out = S.summarise([row(n, True) for n in range(1, 6)] + [row(0, False)], "lan")
        self.assertEqual(out["verdict"], "PASS")
        self.assertEqual((out["screen_off_cycles"], out["screen_on_cycles"], out["answered"], out["first_try"]), (5, 1, 5, 5))
        self.assertEqual(out["first_try_ms"]["p50"], 40)

    def test_one_unanswered_cycle_fails(self):
        rows = [row(n, True) for n in range(1, 6)] + [row(6, True, answered=False, first=False)]
        out = S.summarise(rows, "lan")
        self.assertEqual(out["verdict"], "FAIL")
        self.assertEqual(out["unanswered"], 1)

    def test_a_slow_start_counts_against_the_first_try_rate(self):
        rows = [row(n, True, first=n > 3) for n in range(1, 11)]  # 3 of 10 needed a retry
        self.assertEqual(S.summarise(rows, "lan")["verdict"], "FAIL")
        rows = [row(n, True, first=n > 0) for n in range(1, 41)]
        rows[0] = row(1, True, first=False)  # 1 of 40: within 5%
        self.assertEqual(S.summarise(rows, "lan")["verdict"], "PASS")

    def test_screen_on_cycles_are_no_evidence(self):
        out = S.summarise([row(n, False) for n in range(1, 8)], "lan")
        self.assertEqual(out["verdict"], "NOT_TESTED")

    def test_too_few_cycles_is_inconclusive(self):
        self.assertEqual(S.summarise([row(1, True), row(2, True)], "lan")["verdict"], "INCONCLUSIVE")

    def test_an_offline_peer_that_does_not_answer_is_a_failure(self):
        rows = [row(n, True, answered=False, first=False, online=False, kind="tailscale") for n in range(1, 6)]
        out = S.summarise(rows, "tailscale")
        self.assertEqual(out["verdict"], "FAIL")  # the replies decide, the control plane's view is reported beside them (review of #172)
        self.assertEqual((out["peer_offline_cycles"], out["peer_offline_unanswered"]), (5, 5))
        self.assertIn("after 3 tries", out["why"])
        self.assertEqual(S.summarise(rows, "lan")["verdict"], "NOT_TESTED")  # no call to that address at all


class RunVerdictTest(unittest.TestCase):
    def verdict(self, rows, **state):
        with tempfile.TemporaryDirectory() as folder:
            probe = S.Probe(Path(folder) / "run", type("A", (), {"tailscale_name": "x", "interval": 1})())
            probe.state.update(state)
            (probe.folder / "cycles.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            for r in rows:
                r.setdefault("before", {"deviceidle": {"deep": "IDLE", "light": "IDLE"}, "net_procstate": "FGS", "net_effective": "NONE",
                                        "foreground_service": True, "ac": True, "usb": False})
            (probe.folder / "cycles.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            return probe.summary()

    def both(self, n):
        a, b = row(n, True), row(n, True, kind="tailscale")
        a["probes"].update(b["probes"])
        return a

    def test_dual_route_run_needs_tailscale_coverage(self):
        lan = [row(n, True) for n in range(1, 6)]
        self.assertEqual(self.verdict(lan, ended="window", submitted=True, cleaned=True)["run_verdict"], "INCOMPLETE")
        self.assertEqual(self.verdict(lan, ended="window", submitted=True, cleaned=True, lan_only=True)["run_verdict"], "PASS")
        both = [self.both(n) for n in range(1, 6)]
        self.assertEqual(self.verdict(both, ended="window", submitted=True, cleaned=True)["run_verdict"], "PASS")

    def test_cleanup_failure_and_a_stopped_window_are_not_a_pass(self):
        both = [self.both(n) for n in range(1, 6)]
        self.assertEqual(self.verdict(both, ended="window", submitted=True)["run_verdict"], "INCOMPLETE")
        self.assertEqual(self.verdict(both, ended="stopped", submitted=True, cleaned=True)["run_verdict"], "INCOMPLETE")


class LanOnlyTest(unittest.TestCase):
    """--lan-only (review of #184): a healthy LAN with a failing Tailscale peer passes, and Tailscale is neither probed nor retried nor read."""
    SAMPLE = {"wakefulness": "Asleep", "keyguard": True, "deviceidle": {"deep": "IDLE", "light": "IDLE"}, "net_procstate": "FGS", "net_effective": "NONE",
              "foreground_service": True, "ac": True, "usb": False}

    def run_cycles(self, lan_only):
        with tempfile.TemporaryDirectory() as folder:
            probe = S.Probe(Path(folder) / "run", type("A", (), {"tailscale_name": "x", "interval": 1})())
            probe.state.update(lan_only=lan_only, ended="window", submitted=True, cleaned=True)
            asked, tailscale_commands = [], []
            probe.sample = lambda uid: dict(self.SAMPLE)
            probe.ping = lambda address: 1.0
            probe.sleep = lambda seconds: None

            def call_target(address, tries=S.ATTEMPTS):
                asked.append((address, tries))
                good = address == "192.168.1.5"
                attempt = {"ok": good, "status": 200 if good else None, "ms": 30}
                return {"routes": {route: [attempt] * (1 if good else tries) for route in S.ROUTES}, "first_try": good, "answered": good}

            def tailscale(command, **kwargs):
                tailscale_commands.append(command)
                return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"BackendState": "Running", "Peer": {"k": {
                    "HostName": "x", "TailscaleIPs": ["100.64.0.9"], "Online": False}}}), stderr="")

            probe.call_target = call_target
            original = S.subprocess.run
            S.subprocess.run = tailscale
            try:
                for n in range(1, 5):
                    probe.cycle(n, "10123", "192.168.1.5", "100.64.0.9" if n > 1 else None)
            finally:
                S.subprocess.run = original
            return probe.summary(), asked, tailscale_commands, [json.loads(l) for l in (probe.folder / "cycles.jsonl").read_text().splitlines()]

    def test_lan_only_never_probes_or_reads_tailscale_and_passes_on_a_healthy_lan(self):
        summary, asked, commands, rows = self.run_cycles(True)
        self.assertEqual({address for address, _ in asked}, {"192.168.1.5"})
        self.assertEqual(commands, [])
        self.assertTrue(all(list(r["probes"]) == ["lan"] and "tailnet" not in r for r in rows))
        self.assertEqual((summary["lan"]["verdict"], summary["tailscale"]["verdict"], summary["run_verdict"]), ("PASS", "NOT_TESTED", "PASS"))
        self.assertEqual(summary["routes_required"], ["lan"])

    def test_lan_only_does_not_score_tailscale_rows_a_run_somehow_holds(self):
        _, _, _, rows = self.run_cycles(False)
        with tempfile.TemporaryDirectory() as folder:
            probe = S.Probe(Path(folder) / "run", type("A", (), {"tailscale_name": "x", "interval": 1})())
            probe.state.update(lan_only=True, ended="window", submitted=True, cleaned=True)
            (probe.folder / "cycles.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            summary = probe.summary()
        self.assertEqual((summary["tailscale"]["verdict"], summary["run_verdict"]), ("NOT_TESTED", "PASS"))

    def test_a_dual_route_run_still_probes_tailscale_and_fails_on_it(self):
        summary, asked, commands, _ = self.run_cycles(False)
        self.assertIn(("100.64.0.9", S.ATTEMPTS), asked)
        self.assertTrue(commands)
        self.assertEqual((summary["tailscale"]["verdict"], summary["run_verdict"]), ("FAIL", "FAIL"))


class ListenerTest(unittest.TestCase):
    """The probe's request against a TLS 1.3 server with a self-signed key: answers a 200, a 503, and nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        key, cert = self.dir / "k.pem", self.dir / "c.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(cert),
                        "-days", "2", "-subj", "/CN=device"], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(str(cert), str(key))
        context.verify_mode = ssl.CERT_NONE  # the client key is not checked here; the probe's concern is the reply
        context.check_hostname = False
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        self.answers = []  # status per accepted request, "" to close without a reply
        self.context = context
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        pin = S.L.pin_of_der_certificate(ssl.PEM_cert_to_DER_cert(cert.read_text()))
        self.probe = S.Probe(self.dir / "run", type("A", (), {"tailscale_name": "x", "interval": 1})())
        self.probe.phone.ensure_identity()
        self.probe.phone.save({"device_name": "T", "device_pin": pin, "addresses": ["127.0.0.1"], "last_port": self.port})
        self.saved_ports = S.L.PORTS
        S.L.PORTS = (self.port,)

    def tearDown(self):
        S.L.PORTS = self.saved_ports
        self.server.close()
        self.tmp.cleanup()

    def serve(self):
        while True:
            try:
                raw, _ = self.server.accept()
            except OSError:
                return
            try:
                with self.context.wrap_socket(raw, server_side=True) as tls:
                    tls.recv(4096)
                    status = self.answers.pop(0) if self.answers else 200
                    if status:
                        body = b'{"ok":true}'
                        tls.sendall(f"HTTP/1.0 {status} X\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            except (ssl.SSLError, OSError):
                pass

    def test_an_answer_is_timed(self):
        result = self.probe.request("127.0.0.1", "/v1/health")
        self.assertTrue(result["ok"])
        self.assertEqual((result["status"], result["body_bytes"]), (200, 11))
        self.assertGreaterEqual(result["ms"], result["connect_ms"])

    def test_an_error_status_is_a_failure_with_its_class(self):
        self.answers.append(503)
        result = self.probe.request("127.0.0.1", "/v1/health")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "http_503")

    def test_a_closed_connection_is_a_failure(self):
        self.answers.append("")
        result = self.probe.request("127.0.0.1", "/gw/v1/info")
        self.assertFalse(result["ok"])
        self.assertIsNotNone(result["error"])

    def test_a_retry_that_answers_is_an_answered_cycle_but_not_a_first_try(self):
        self.answers.extend([503, 200, 200])
        original = S.RETRY_SECONDS
        S.RETRY_SECONDS = 0
        try:
            result = self.probe.call_target("127.0.0.1")
        finally:
            S.RETRY_SECONDS = original
        self.assertTrue(result["answered"])
        self.assertFalse(result["first_try"])
        self.assertEqual(len(result["routes"]["/gw/v1/info"]), 2)
        self.assertEqual(len(result["routes"]["/v1/health"]), 1)

    def test_a_single_try_budget_is_honoured(self):
        self.answers.extend([503, 503])
        result = self.probe.call_target("127.0.0.1", 1)
        self.assertFalse(result["answered"])
        self.assertEqual([len(v) for v in result["routes"].values()], [1, 1])


if __name__ == "__main__":
    unittest.main()
