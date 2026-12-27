package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The away-from-home state of the phone (src/AwaySetup.java, D31) over an in-memory store, run on the workstation with no Android classes:
 * when the card appears, what each answer stores, which checklist rows the app may tick, the at-home test's gate, the failure wording's
 * choice, the key-expiry reminder's days, another device, a write that fails and data that cannot be read. Prints PASS or FAIL per check
 * (tests/test_away_setup.py reads them) and ALL PASS at the end.
 */
public final class AwaySetupCheck {
    interface Body { void run() throws Exception; }

    static class MemoryStore implements AwaySetup.Store {
        Map<String, String> kept = new HashMap<>();
        boolean failWrites;

        @Override public String get(String name) { return kept.get(name); }

        @Override public boolean commit(Map<String, String> values) {
            if (failWrites) return false;
            kept = new HashMap<>(values);
            return true;
        }
    }

    static final String PIN = "pinOfDeviceA", OTHER = "pinOfDeviceB";
    static final long DAY = 24L * 60 * 60 * 1000, T0 = 1_800_000_000_000L;

    static int failures;

    /** Mobile data; Android validates it when it has internet, unless a check says otherwise (a captive portal, no route out). */
    static AwaySetup.Net cellular(boolean internet) { return cellular(internet, internet); }

    static AwaySetup.Net cellular(boolean internet, boolean validated) { return new AwaySetup.Net(false, true, internet, validated, Arrays.asList(new AwaySetup.Addr("10.20.30.40", 30))); }

    static AwaySetup.Net wifi(boolean internet, String ip, int prefix) { return new AwaySetup.Net(true, false, internet, internet, Arrays.asList(new AwaySetup.Addr(ip, prefix))); }

    /** What a screen shows under a button: the last sentence, or null when the note is hidden. */
    static class Said implements AwayAnswers.Note {
        String text;

        @Override public void show(String sentence) { text = sentence; }

        @Override public void clear() { text = null; }
    }

    static class Count implements Runnable {
        int times;

        @Override public void run() { times++; }
    }

    /** A phone's networks that a check can change in the middle of a request. */
    static class FakeNetwork implements AwaySetup.Network {
        List<AwaySetup.Net> nets;
        long changes;
        boolean observing = true;

        FakeNetwork(AwaySetup.Net... nets) { this.nets = Arrays.asList(nets); }

        @Override public List<AwaySetup.Net> networks() { return nets; }

        @Override public long changes() { return changes; }

        @Override public boolean observing() { return observing; }

        /** This phone's own Tailscale (connected, own address 100.101.2.9) and what Tailscale's resolver says about an address: nothing set means silent. */
        TailscaleState tailscale = TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.9"), Arrays.asList(MagicDns.RESOLVER), "tail1234.ts.net")));
        final java.util.Map<String, MagicDns.Reply> names = new java.util.HashMap<>();
        int lookups;

        @Override public TailscaleState tailscale() { return tailscale; }

        @Override public MagicDns.Reply reverse(String ipv4) {
            lookups++;
            MagicDns.Reply known = names.get(ipv4);
            return known == null ? MagicDns.Reply.SILENT : known;
        }
    }

    /** The device as AwayTest sees it: answers at 100.101.2.3 unless a check overrides a method. */
    static class FakeDevice implements AwayTest.Device {
        boolean hasAddress, otherRoute; // otherRoute: its home address answers through another Tailscale device's subnet route
        int learned, reached;

        FakeDevice(boolean hasAddress) { this.hasAddress = hasAddress; }

        @Override public boolean hasTailscaleAddress() { return hasAddress; }

        @Override public void learnTailscaleAddress() throws IOException { learned++; }

        @Override public String reachViaTailscale() throws IOException {
            reached++;
            if (hasAddress) return "100.101.2.3";
            if (otherRoute) return "192.168.1.20";
            throw new IOException("no address answers"); // as PhoneLink: nothing of its own, and the home address does not answer from away
        }

        @Override public List<String> tailscaleAddresses() { return Arrays.asList("100.101.2.3"); }
    }

    static String plainReady(AwayReady.State state, String device) { return Marked.plain(AwayWording.readiness(state, device)); }

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    public static void main(String[] args) throws Exception {
        check("the card appears after the first successful task and not before, and later successes change nothing", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            expect(setup.status(PIN) == AwaySetup.Status.NOT_OFFERED && !setup.cardVisible(PIN), "no task yet: no card");
            expect(setup.taskSucceeded(PIN, T0), "saved");
            expect(setup.status(PIN) == AwaySetup.Status.OFFER && setup.cardVisible(PIN), "card after the first success");
            expect(setup.taskSucceeded(PIN, T0 + DAY) && setup.get().firstTask == T0, "a second success keeps the first time");
            AwaySetup again = new AwaySetup(store);
            expect(again.cardVisible(PIN), "the card is still offered after the app restarts");
        } });

        check("Only at home is a stored answer: the card goes, the entry stays, and the setup can still be started", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            setup.taskSucceeded(PIN, T0);
            expect(setup.chooseOnlyAtHome(PIN) && !setup.cardVisible(PIN) && setup.status(PIN) == AwaySetup.Status.ONLY_HOME, "answered");
            expect(new AwaySetup(store).onlyAtHome(PIN), "kept across a restart");
            expect(setup.start(PIN) && setup.status(PIN) == AwaySetup.Status.NOT_TESTED && !setup.onlyAtHome(PIN), "changing your mind starts it");
            expect(setup.chooseOnlyAtHome(PIN) && setup.status(PIN) == AwaySetup.Status.NOT_TESTED, "Only at home never undoes a started setup");
        } });

        check("Show me starts the setup: the card goes and the state reads not yet tested until the test passes", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            setup.taskSucceeded(PIN, T0);
            setup.start(PIN);
            expect(!setup.cardVisible(PIN) && setup.status(PIN) == AwaySetup.Status.NOT_TESTED && !setup.setUp(PIN), "started, not tested");
            expect(setup.testPassed(PIN, "100.101.2.3", T0 + 1000), "test saved");
            expect(setup.status(PIN) == AwaySetup.Status.WORKS && setup.setUp(PIN) && "100.101.2.3".equals(setup.get().address), "works");
        } });

        check("rows 3 and 4 are only ever confirmed by the user; rows 1, 2 and 5 are ticked by the app only after the test passes", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(setup.battery(PIN) == AwaySetup.Mark.TO_DO && setup.expiry(PIN) == AwaySetup.Mark.TO_DO, "manual rows start to do");
            expect(setup.tested(PIN) == AwaySetup.Mark.WAITING, "app rows wait");
            expect(setup.confirm(PIN, AwaySetup.Row.BATTERY, T0), "confirmed");
            expect(setup.battery(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER && setup.expiry(PIN) == AwaySetup.Mark.TO_DO, "only the battery row");
            expect(setup.tested(PIN) == AwaySetup.Mark.WAITING, "confirming a manual row never ticks the test");
            setup.confirm(PIN, AwaySetup.Row.EXPIRY, T0);
            setup.testPassed(PIN, "100.64.0.9", T0);
            expect(setup.tested(PIN) == AwaySetup.Mark.CHECKED_BY_APP, "the test ticks the app rows");
            expect(setup.battery(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER && setup.expiry(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER, "and the manual ones stay the user's");
            expect(setup.unconfirm(PIN, AwaySetup.Row.BATTERY) && setup.battery(PIN) == AwaySetup.Mark.TO_DO && setup.expiry(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER, "undo one row");
        } });

        check("the gate: Wi-Fi of any kind stops the test, even one with no INTERNET capability; only cellular with INTERNET is mobile data", new Body() { @Override public void run() {
            AwaySetup.Net data = cellular(true), wifiLan = wifi(false, "192.168.1.30", 24), wifiNet = wifi(true, "192.168.1.30", 24), noDataCellular = cellular(false);
            expect(AwaySetup.gate(Arrays.asList(data)) == AwaySetup.Gate.OPEN, "cellular only");
            expect(AwaySetup.gate(Arrays.asList(wifiLan, data)) == AwaySetup.Gate.WIFI_ON, "local-only Wi-Fi next to mobile data must refuse the test");
            expect(AwaySetup.gate(Arrays.asList(wifiNet, data)) == AwaySetup.Gate.WIFI_ON, "Wi-Fi with internet");
            expect(AwaySetup.gate(Arrays.asList(wifiLan)) == AwaySetup.Gate.WIFI_ON, "Wi-Fi is reported before missing data");
            expect(AwaySetup.gate(Arrays.<AwaySetup.Net>asList()) == AwaySetup.Gate.NO_MOBILE_DATA, "no network at all");
            expect(AwaySetup.gate(Arrays.asList(noDataCellular)) == AwaySetup.Gate.NO_MOBILE_DATA, "cellular without INTERNET is not mobile data");
        } });

        check("place: no Wi-Fi is not home; Wi-Fi counts by its real prefix, so a /23 home is home and a visited network that merely resembles it is only maybe", new Body() { @Override public void run() {
            List<String> device = Arrays.asList("100.101.2.3", "192.168.0.20");
            expect(AwaySetup.place(Arrays.asList(cellular(true)), device) == AwaySetup.Place.NOT_HOME, "mobile data only");
            expect(AwaySetup.place(Arrays.<AwaySetup.Net>asList(), device) == AwaySetup.Place.NOT_HOME, "no network");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "192.168.0.55", 24), cellular(true)), device) == AwaySetup.Place.MAYBE_HOME, "same /24");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "192.168.1.30", 23)), device) == AwaySetup.Place.MAYBE_HOME, "a /23 home: 192.168.1.30 is on 192.168.0.0/23 with the device at 192.168.0.20");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "192.168.1.30", 24)), device) == AwaySetup.Place.NOT_HOME, "the same address on a /24 is a different network");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "10.20.30.40", 24)), device) == AwaySetup.Place.NOT_HOME, "another private range");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "192.168.0.55", 24)), Arrays.asList("192.168.0.20")) == AwaySetup.Place.MAYBE_HOME,
                "a visited network that reuses the device's addresses cannot be told from home: it stays MAYBE_HOME, never claimed to be home");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "100.101.2.9", 10)), Arrays.asList("100.101.2.3")) == AwaySetup.Place.MAYBE_HOME, "a device with no LAN address on record: not enough to say");
            expect(AwaySetup.place(Arrays.asList(new AwaySetup.Net(true, false, true, true, Arrays.<AwaySetup.Addr>asList())), device) == AwaySetup.Place.MAYBE_HOME, "Wi-Fi with no addresses read: not enough to say");
            expect(AwaySetup.place(Arrays.asList(wifi(true, "192.168.0.55", 24)), null) == AwaySetup.Place.MAYBE_HOME, "no device addresses at all");
        } });

        check("sameSubnet uses the prefix length, and refuses what is not an address or prefix", new Body() { @Override public void run() {
            expect(AwaySetup.sameSubnet("192.168.1.30", 23, "192.168.0.20") && !AwaySetup.sameSubnet("192.168.1.30", 24, "192.168.0.20"), "23 versus 24");
            expect(AwaySetup.sameSubnet("10.1.2.3", 8, "10.200.0.1") && AwaySetup.sameSubnet("1.2.3.4", 0, "200.1.1.1") && AwaySetup.sameSubnet("1.2.3.4", 32, "1.2.3.4") && !AwaySetup.sameSubnet("1.2.3.4", 32, "1.2.3.5"), "edges");
            expect(!AwaySetup.sameSubnet("1.2.3.4", 33, "1.2.3.4") && !AwaySetup.sameSubnet("1.2.3.4", -1, "1.2.3.4") && !AwaySetup.sameSubnet("x", 24, "1.2.3.4") && !AwaySetup.sameSubnet("1.2.3.4", 24, "999.1.1.1"), "bad input");
        } });

        check("the failure choice: on the device's Wi-Fi the ordinary sentence (with one conditional hint while nothing is set up), off it the three away sentences", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, true) == AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT, "maybe home, never set up: ordinary plus the hint");
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_NEVER_SET_UP, "not home, never set up");
            setup.taskSucceeded(PIN, T0);
            setup.chooseOnlyAtHome(PIN);
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_ONLY_HOME, "not home, Only at home");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, true) == AwaySetup.Failure.ORDINARY, "maybe home, Only at home: nothing to point to");
            setup.start(PIN);
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_NEVER_SET_UP, "started but not tested is not set up");
            setup.testPassed(PIN, "100.101.2.3", T0);
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_SET_UP, "not home, set up");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, true) == AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT, "maybe home, set up: ordinary checks plus the Tailscale hint");
            expect(setup.failure(OTHER, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_NEVER_SET_UP, "another device is not set up");
        } });

        check("a phone that is plainly away and has no validated internet is told so instead of being pointed to Tailscale; a phone that may be on the device's Wi-Fi keeps the ordinary checks", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, false) == AwaySetup.Failure.NO_INTERNET, "not home, never set up, offline");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, false) == AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT, "maybe home, never set up, no public internet: the home LAN may still reach the device, so the ordinary checks stay");
            setup.taskSucceeded(PIN, T0);
            setup.chooseOnlyAtHome(PIN);
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, false) == AwaySetup.Failure.NO_INTERNET, "not home, Only at home, offline: say so");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, false) == AwaySetup.Failure.ORDINARY, "maybe home, Only at home, no public internet: the ordinary sentence");
            setup.start(PIN);
            setup.testPassed(PIN, "100.101.2.3", T0);
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, false) == AwaySetup.Failure.NO_INTERNET, "not home, set up, offline: not Tailscale, this phone");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, false) == AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT, "maybe home, set up, no public internet: the same ordinary checks plus the Tailscale hint as with internet");
            expect(setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, true) == setup.failure(PIN, AwaySetup.Place.MAYBE_HOME, false), "validation changes nothing for a phone that may be on the device's Wi-Fi");
            expect(setup.failure(PIN, AwaySetup.Place.NOT_HOME, true) == AwaySetup.Failure.AWAY_SET_UP && setup.failure(PIN, AwaySetup.Place.NOT_HOME, false) == AwaySetup.Failure.NO_INTERNET, "and decides the not-home case");
            expect(AwaySetup.phoneHasInternet(Arrays.<AwaySetup.Net>asList()) == false, "no network is offline");
            expect(!AwaySetup.phoneHasInternet(Arrays.asList(cellular(true, false))), "INTERNET without validation (a captive portal) is offline");
            expect(AwaySetup.phoneHasInternet(Arrays.asList(wifi(false, "192.168.0.55", 24), cellular(true))), "one validated network is enough");
        } });

        check("the wait before the long sentence: 30 seconds off the home Wi-Fi, 5 minutes on it or when unsure, and nothing is read as offline too early", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            List<String> device = Arrays.asList("192.168.0.20", "100.101.2.3");
            List<AwaySetup.Net> away = Arrays.asList(cellular(true));
            expect(setup.outage(PIN, 29_999, away, device) == null, "away, online: nothing at 29.999 s");
            expect(setup.outage(PIN, 30_000, away, device) == AwaySetup.Failure.AWAY_NEVER_SET_UP, "away, online: the setup sentence at 30 s");
            expect(setup.outage(PIN, 30_000, Arrays.asList(cellular(true), wifi(true, "10.9.8.7", 24)), device) == AwaySetup.Failure.AWAY_NEVER_SET_UP, "another Wi-Fi network that is not the device's counts as away");
            List<AwaySetup.Net> home = Arrays.asList(wifi(true, "192.168.0.55", 24), cellular(true));
            expect(setup.outage(PIN, 30_000, home, device) == null && setup.outage(PIN, 299_999, home, device) == null, "on the device's Wi-Fi: nothing before 5 minutes");
            expect(setup.outage(PIN, 300_000, home, device) == AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT, "on the device's Wi-Fi: the ordinary sentence at 5 minutes");
            List<AwaySetup.Net> offline = Arrays.asList(cellular(true, false));
            expect(setup.outage(PIN, 29_999, offline, device) == null, "offline: nothing at 29.999 s either");
            expect(setup.outage(PIN, 30_000, offline, device) == AwaySetup.Failure.NO_INTERNET, "away and offline: the no-internet sentence at 30 s");
            expect(setup.outage(PIN, 30_000, Arrays.<AwaySetup.Net>asList(), device) == AwaySetup.Failure.NO_INTERNET, "no network at all (airplane mode): the no-internet sentence at 30 s");
            List<AwaySetup.Net> homeLanOnly = Arrays.asList(new AwaySetup.Net(true, false, true, false, Arrays.asList(new AwaySetup.Addr("192.168.0.55", 24))));
            expect(setup.outage(PIN, 60_000, homeLanOnly, device) == null, "Wi-Fi that may be home, no public internet: still 5 minutes");
            expect(setup.outage(PIN, 300_000, homeLanOnly, device) == AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT, "at 5 minutes, a home LAN without public internet gets the ordinary checks, not 'no internet' (fix check 2)");
            List<AwaySetup.Net> otherWifiOnly = Arrays.asList(new AwaySetup.Net(true, false, true, false, Arrays.asList(new AwaySetup.Addr("10.9.8.7", 24))));
            expect(setup.outage(PIN, 30_000, otherWifiOnly, device) == AwaySetup.Failure.NO_INTERNET, "a Wi-Fi that is not the device's and has no internet: 'no internet' at 30 s");
            setup.taskSucceeded(PIN, T0);
            setup.testPassed(PIN, "100.101.2.3", T0);
            expect(setup.outage(PIN, 30_000, away, device) == AwaySetup.Failure.AWAY_SET_UP, "set up, away, online: the Tailscale sentence at 30 s");
            expect(setup.outage(PIN, 30_000, offline, device) == AwaySetup.Failure.NO_INTERNET, "set up, away, offline: not the Tailscale sentence");
            expect(setup.outage(PIN, 300_000, home, device) == AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT, "set up, device's Wi-Fi: the 5-minute path with the Tailscale hint");
            // Owner, 25 November 2026: this phone's own Tailscale decides whose side to name. On: the device's side ("open Tailscale on it"); off, not installed or not read: this phone's side as before.
            TailscaleState.Presence on = TailscaleState.Presence.CONNECTED, off = TailscaleState.Presence.INSTALLED_NOT_CONNECTED, none = TailscaleState.Presence.NOT_INSTALLED;
            expect(setup.outage(PIN, 30_000, away, device, on) == AwaySetup.Failure.AWAY_DEVICE_TAILSCALE, "set up, away, this phone's Tailscale on: the device's Tailscale at 30 s");
            expect(setup.outage(PIN, 29_999, away, device, on) == null, "...and nothing before 30 s");
            expect(setup.outage(PIN, 30_000, away, device, off) == AwaySetup.Failure.AWAY_SET_UP && setup.outage(PIN, 30_000, away, device, none) == AwaySetup.Failure.AWAY_SET_UP
                && setup.outage(PIN, 30_000, away, device, null) == AwaySetup.Failure.AWAY_SET_UP, "this phone's Tailscale off, not installed or not read: this phone's side first");
            expect(setup.outage(PIN, 30_000, offline, device, on) == AwaySetup.Failure.NO_INTERNET, "offline: still the no-internet sentence");
            expect(setup.outage(PIN, 300_000, home, device, on) == AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT, "on the device's Wi-Fi: never the away sentence, the phone's Tailscale on or not");
            expect(setup.outage(PIN, 30_000, home, device, on) == null, "on the device's Wi-Fi: nothing at 30 s");
        } });

        check("the checklist says to turn Wi-Fi off only once the device's Tailscale address is on record: the address that appears after the first attempt, with no resume, is learned by the next one while Wi-Fi is on", new Body() { @Override public void run() {
            final boolean[] wifiOn = {true}, tailscaleUpOnDevice = {false};
            FakeDevice device = new FakeDevice(false) {
                @Override public void learnTailscaleAddress() throws IOException {
                    learned++;
                    if (!wifiOn[0]) throw new IOException("the stored home addresses cannot answer now");
                    if (tailscaleUpOnDevice[0]) hasAddress = true; // the device lists the address only once Tailscale is installed and signed in there
                }
            };
            AwayReady ready = new AwayReady();
            expect(ready.state() == AwayReady.State.CHECKING && !plainReady(ready.state(), "Tablet").contains("Wi-Fi off"), "before anything: no Wi-Fi-off instruction");
            expect(plainReady(ready.state(), "Tablet").contains("Keep Wi-Fi on"), "before anything: keep Wi-Fi on");
            long first = ready.step(device);
            expect(first == 5_000 && ready.state() == AwayReady.State.WAITING_FOR_DEVICE && !plainReady(ready.state(), "Tablet").contains("Wi-Fi off") && plainReady(ready.state(), "Tablet").contains("Keep Wi-Fi on") && plainReady(ready.state(), "Tablet").contains("Not ready yet"), "the first attempt finds nothing: wait, keep Wi-Fi on, ask again in 5 s: " + first);
            long second = ready.step(device);
            long third = ready.step(device);
            long fourth = ready.step(device);
            long fifth = ready.step(device);
            expect(second == 10_000 && third == 15_000 && fourth == 30_000 && fifth == 30_000, "the waits grow and stop at 30 s: " + second + " " + third + " " + fourth + " " + fifth);
            tailscaleUpOnDevice[0] = true; // the user finishes the steps on the other device; this screen was never resumed
            expect(ready.step(device) == -1 && ready.state() == AwayReady.State.READY && device.hasAddress && device.learned == 6, "the next attempt, with Wi-Fi still on, learns it: ready, nothing more to ask");
            expect(plainReady(ready.state(), "Tablet").contains("Turn Wi-Fi off. Tap Test."), "only now does it say to turn Wi-Fi off");
            wifiOn[0] = false;
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(AwayTest.run(device, new FakeNetwork(cellular(true)), setup, PIN, T0) == AwayTest.Outcome.PASSED && device.learned == 6, "with Wi-Fi off the test passes and asks nothing more");
            ready.restart();
            expect(ready.step(device) == -1 && device.learned == 6 && ready.state() == AwayReady.State.READY, "coming back to the screen with the address on record asks nothing and stays ready");
            // The same order without the readiness (what Greptile found): learned too late.
            FakeDevice late = new FakeDevice(false) {
                @Override public void learnTailscaleAddress() throws IOException { learned++; if (!wifiOn[0]) throw new IOException("the stored home addresses cannot answer now"); hasAddress = true; }
            };
            expect(AwayTest.run(late, new FakeNetwork(cellular(true)), new AwaySetup(new MemoryStore()), PIN, T0) == AwayTest.Outcome.NO_ADDRESS, "with Wi-Fi already off and no address on record the test says no address");
            FakeDevice known = new FakeDevice(true);
            expect(AwayTest.prepare(known) == null && known.learned == 0, "an address already on record is not asked for again");
            FakeDevice silent = new FakeDevice(false) { @Override public void learnTailscaleAddress() throws IOException { throw new IOException("no route"); } };
            expect(AwayTest.prepare(silent) == AwayTest.Outcome.NO_ADDRESS, "no answer leaves the address unknown, without throwing");
        } });

        check("a refusal seen by a background attempt is shown: the pairing record stays, so the screen is chosen from the refusal, not from the record", new Body() { @Override public void run() {
            FakeDevice refused = new FakeDevice(false) { @Override public void learnTailscaleAddress() throws IOException { throw new AwayTest.Unpaired("403"); } };
            AwayReady ready = new AwayReady();
            expect(AwayTest.prepare(refused) == AwayTest.Outcome.UNPAIRED, "a refusal is UNPAIRED, not a missing address");
            expect(ready.step(refused) == -1 && ready.state() == AwayReady.State.UNPAIRED, "the attempt ends in UNPAIRED and asks no more");
            expect(AwayReady.screen(true, false, ready.state()) == AwayReady.Screen.UNPAIRED, "a pairing record is still present, the connection state has not been read yet: the refusal alone shows the unpaired screen");
            expect(AwayReady.screen(true, true, AwayReady.State.CHECKING) == AwayReady.Screen.UNPAIRED, "a pairing record that the link says is UNPAIRED shows the unpaired screen");
            expect(AwayReady.screen(true, false, AwayReady.State.READY) == AwayReady.Screen.CHECKLIST && AwayReady.screen(true, false, AwayReady.State.WAITING_FOR_DEVICE) == AwayReady.Screen.CHECKLIST, "otherwise the checklist");
            expect(AwayReady.screen(false, true, AwayReady.State.UNPAIRED) == AwayReady.Screen.NOT_PAIRED, "no record at all: not paired");
            expect(Wording.UNPAIRED.startsWith("This phone was unpaired"), "the sentence the unpaired screen shows");
        } });

        check("an answer that could not be saved says so under the button and changes nothing: the card, the reminder and the checklist rows", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            expect(setup.taskSucceeded(PIN, T0) && setup.cardVisible(PIN), "the card is offered");
            store.failWrites = true;
            Said said = new Said();
            Count changed = new Count(), opened = new Count();
            expect(!AwayAnswers.showMe(setup, PIN, said, opened, changed) && said.text.equals(Wording.AWAY_NOT_SAVED) && opened.times == 0 && changed.times == 0 && setup.cardVisible(PIN), "Show me: not opened, card stays, sentence shown");
            said.text = null;
            expect(!AwayAnswers.onlyAtHome(setup, PIN, said, changed) && said.text.equals(Wording.AWAY_NOT_SAVED) && changed.times == 0 && setup.status(PIN) == AwaySetup.Status.OFFER, "Only at home: card stays, sentence shown");
            expect(!AwayAnswers.toggleRow(setup, PIN, AwaySetup.Row.BATTERY, T0, said, changed) && setup.battery(PIN) == AwaySetup.Mark.TO_DO && changed.times == 0, "a battery confirmation that failed is not one");
            store.failWrites = false;
            expect(setup.start(PIN) && setup.testPassed(PIN, "100.101.2.3", T0), "setup finished");
            store.failWrites = true;
            said.text = null;
            expect(!AwayAnswers.expiryOff(setup, PIN, T0 + 151 * DAY, said, changed) && said.text.equals(Wording.AWAY_NOT_SAVED) && setup.expiry(PIN) == AwaySetup.Mark.TO_DO && setup.reminderDue(PIN, T0 + 151 * DAY), "I turned key expiry off: the reminder is still due");
            said.text = null;
            expect(!AwayAnswers.remindLater(setup, PIN, T0 + 151 * DAY, said, changed) && said.text.equals(Wording.AWAY_NOT_SAVED) && setup.reminderDue(PIN, T0 + 151 * DAY), "Remind me tomorrow: still due");
            said.text = null;
            expect(!AwayAnswers.signedInAgain(setup, PIN, T0 + 151 * DAY, said, changed) && said.text.equals(Wording.AWAY_NOT_SAVED) && setup.reminderDue(PIN, T0 + 151 * DAY), "I signed in again: the clock did not restart");
            expect(changed.times == 0 && opened.times == 0, "no screen moved on after a failed save");
            store.failWrites = false;
            expect(AwayAnswers.toggleRow(setup, PIN, AwaySetup.Row.BATTERY, T0, said, changed) && setup.battery(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER && said.text == null && changed.times == 1, "saved: the row is confirmed, the note goes, the screen moves on");
            store.failWrites = true;
            expect(!AwayAnswers.toggleRow(setup, PIN, AwaySetup.Row.BATTERY, T0, said, changed) && setup.battery(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER && said.text != null && changed.times == 1, "an undo that failed leaves the row confirmed and says so");
            store.failWrites = false;
            said.text = "an old sentence";
            expect(AwayAnswers.remindLater(setup, PIN, T0 + 151 * DAY, said, changed) && said.text == null && !setup.reminderDue(PIN, T0 + 151 * DAY) && changed.times == 2, "saved: the reminder is snoozed and the old note is cleared");
            expect(AwayAnswers.expiryOff(setup, PIN, T0 + 152 * DAY, said, changed) && setup.expiry(PIN) == AwaySetup.Mark.CONFIRMED_BY_USER && changed.times == 3, "saved: expiry off");
            expect(AwayAnswers.signedInAgain(setup, PIN, T0 + 153 * DAY, said, changed) && changed.times == 4, "saved: signed in again");
            MemoryStore fresh = new MemoryStore();
            AwaySetup second = new AwaySetup(fresh);
            second.taskSucceeded(PIN, T0);
            Count open2 = new Count(), changed2 = new Count();
            expect(AwayAnswers.showMe(second, PIN, said, open2, changed2) && open2.times == 1 && changed2.times == 1 && second.status(PIN) == AwaySetup.Status.NOT_TESTED, "saved: Show me opens the screens and hides the card");
            expect(AwayAnswers.onlyAtHome(second, PIN, said, changed2) && second.status(PIN) == AwaySetup.Status.NOT_TESTED, "Only at home never undoes a started setup, and still counts as saved");
        } });

        // --- the whole test (AwayTest.run) on fakes ---
        check("the whole test passes on mobile data with no Wi-Fi, stores the pass and the answering address, and ticks the app's rows", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            FakeDevice device = new FakeDevice(true);
            FakeNetwork network = new FakeNetwork(cellular(true));
            expect(AwayTest.run(device, network, setup, PIN, T0) == AwayTest.Outcome.PASSED, "passed");
            expect(device.reached == 1 && device.learned == 0, "one request, and nothing to learn");
            expect(setup.setUp(PIN) && "100.101.2.3".equals(setup.get().address) && setup.tested(PIN) == AwaySetup.Mark.CHECKED_BY_APP, "stored");
        } });

        check("the whole test refuses with Wi-Fi on (also a Wi-Fi with no INTERNET), without mobile data, and sends no request in either case", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            FakeDevice device = new FakeDevice(true);
            expect(AwayTest.run(device, new FakeNetwork(wifi(true, "192.168.1.30", 24), cellular(true)), setup, PIN, T0) == AwayTest.Outcome.WIFI_ON, "Wi-Fi on");
            expect(AwayTest.run(device, new FakeNetwork(wifi(false, "192.168.1.30", 24), cellular(true)), setup, PIN, T0) == AwayTest.Outcome.WIFI_ON, "local-only Wi-Fi on");
            expect(AwayTest.run(device, new FakeNetwork(), setup, PIN, T0) == AwayTest.Outcome.NO_MOBILE_DATA, "no data");
            expect(device.reached == 0 && !setup.setUp(PIN), "nothing sent, nothing stored");
        } });

        check("a network that changes during the request is not a pass, whether Wi-Fi comes back, comes and goes, or the data goes", new Body() { @Override public void run() {
            final AwaySetup setup = new AwaySetup(new MemoryStore());
            final FakeNetwork back = new FakeNetwork(cellular(true));
            FakeDevice during = new FakeDevice(true) {
                @Override public String reachViaTailscale() throws IOException { back.nets = Arrays.asList(wifi(true, "192.168.1.30", 24), cellular(true)); back.changes++; return super.reachViaTailscale(); }
            };
            expect(AwayTest.run(during, back, setup, PIN, T0) == AwayTest.Outcome.NETWORK_CHANGED, "Wi-Fi came back and stayed");
            final FakeNetwork flap = new FakeNetwork(cellular(true));
            FakeDevice flapped = new FakeDevice(true) {
                @Override public String reachViaTailscale() throws IOException { flap.changes += 2; return super.reachViaTailscale(); } // Wi-Fi appeared and went, nothing left to see afterwards
            };
            expect(AwayTest.run(flapped, flap, setup, PIN, T0) == AwayTest.Outcome.NETWORK_CHANGED, "Wi-Fi came and went during the request");
            final FakeNetwork lost = new FakeNetwork(cellular(true));
            FakeDevice dropped = new FakeDevice(true) {
                @Override public String reachViaTailscale() throws IOException { lost.nets = Arrays.<AwaySetup.Net>asList(); return super.reachViaTailscale(); }
            };
            expect(AwayTest.run(dropped, lost, setup, PIN, T0) == AwayTest.Outcome.NETWORK_CHANGED, "mobile data went without a counted event: the second reading still refuses");
            expect(!setup.setUp(PIN), "none of them was stored");
        } });

        check("the test refuses to count, and sends nothing, while the network watching is not running; a watch that stops during the request is no pass", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            FakeDevice device = new FakeDevice(true);
            FakeNetwork blind = new FakeNetwork(cellular(true));
            blind.observing = false;
            expect(AwayTest.run(device, blind, setup, PIN, T0) == AwayTest.Outcome.NOT_OBSERVING, "not observing");
            expect(device.reached == 0 && !setup.setUp(PIN), "no request, nothing stored");
            final FakeNetwork stops = new FakeNetwork(cellular(true));
            FakeDevice lost = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { stops.observing = false; return super.reachViaTailscale(); } };
            expect(AwayTest.run(lost, stops, setup, PIN, T0) == AwayTest.Outcome.NETWORK_CHANGED && !setup.setUp(PIN), "watching lost during the request");
        } });

        check("NetworkWatch is ready only when both registrations worked; any failure, either one, leaves it not ready, and a not-ready watch makes the test refuse", new Body() { @Override public void run() {
            NetworkWatch.Registration ok = new NetworkWatch.Registration() { @Override public void register() { } };
            NetworkWatch.Registration fails = new NetworkWatch.Registration() { @Override public void register() { throw new IllegalStateException("too many callbacks"); } };
            expect(new NetworkWatch(ok, ok).ready(), "both worked");
            expect(!new NetworkWatch(fails, ok).ready(), "the Wi-Fi registration failed");
            expect(!new NetworkWatch(ok, fails).ready(), "the cellular registration failed");
            expect(!new NetworkWatch(fails, fails).ready(), "both failed");
            final int[] tried = {0};
            NetworkWatch.Registration counting = new NetworkWatch.Registration() { @Override public void register() { tried[0]++; } };
            new NetworkWatch(fails, counting);
            expect(tried[0] == 1, "the second is still attempted after the first failed");
            final NetworkWatch partial = new NetworkWatch(ok, fails);
            partial.event();
            expect(partial.changes() == 1, "events are counted");
            AwaySetup.Network net = new AwaySetup.Network() {
                @Override public List<AwaySetup.Net> networks() { return Arrays.asList(cellular(true)); }
                @Override public long changes() { return partial.changes(); }
                @Override public boolean observing() { return partial.ready(); }
                @Override public TailscaleState tailscale() { return TailscaleState.of(TailscaleState.Presence.CONNECTED); }
                @Override public MagicDns.Reply reverse(String ipv4) { return MagicDns.Reply.SILENT; }
            };
            FakeDevice device = new FakeDevice(true);
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(AwayTest.run(device, net, setup, PIN, T0) == AwayTest.Outcome.NOT_OBSERVING && device.reached == 0 && !setup.setUp(PIN), "a partially registered watch never yields a pass");
        } });

        check("with no Tailscale address on record the test learns it first, once, and changes nothing else; a refusal is UNPAIRED, not a missing address", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            FakeDevice learns = new FakeDevice(false) { @Override public void learnTailscaleAddress() { learned++; hasAddress = true; } };
            expect(AwayTest.run(learns, new FakeNetwork(cellular(true)), setup, PIN, T0) == AwayTest.Outcome.PASSED && learns.learned == 1 && learns.reached == 1, "learned then reached");
            FakeDevice offline = new FakeDevice(false) { @Override public void learnTailscaleAddress() throws IOException { learned++; throw new IOException("no route"); } };
            expect(AwayTest.run(offline, new FakeNetwork(cellular(true)), new AwaySetup(new MemoryStore()), PIN, T0) == AwayTest.Outcome.NO_ADDRESS && offline.reached == 1, "no address of its own and no other route answers: no address");
            FakeDevice routed = new FakeDevice(false) { @Override public void learnTailscaleAddress() throws IOException { learned++; throw new IOException("no route"); } };
            routed.otherRoute = true;
            AwaySetup routedSetup = new AwaySetup(new MemoryStore());
            expect(AwayTest.run(routed, new FakeNetwork(cellular(true)), routedSetup, PIN, T0) == AwayTest.Outcome.PASSED && routedSetup.setUp(PIN) && "192.168.1.20".equals(routedSetup.get().address),
                "no Tailscale address of its own, but its home address answers through another Tailscale device: it passes (owner, 28 November 2026)");
            expect(!routedSetup.reminderDue(PIN, T0 + 400 * DAY) && routedSetup.get().keyFrom == 0, "a pass through another device starts no key-expiry clock: the tablet has no Tailscale key of its own (review of #199)");
            FakeDevice revoked = new FakeDevice(false) { @Override public void learnTailscaleAddress() throws IOException { learned++; throw new AwayTest.Unpaired("403"); } };
            expect(AwayTest.run(revoked, new FakeNetwork(cellular(true)), new AwaySetup(new MemoryStore()), PIN, T0) == AwayTest.Outcome.UNPAIRED && revoked.reached == 0, "a 403 while learning");
            FakeDevice unpairedLater = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { reached++; throw new AwayTest.Unpaired("403"); } };
            expect(AwayTest.run(unpairedLater, new FakeNetwork(cellular(true)), new AwaySetup(new MemoryStore()), PIN, T0) == AwayTest.Outcome.UNPAIRED, "a 403 on the request");
        } });

        check("a request with no answer, a missing address and a result that cannot be saved are each their own end, and store nothing", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            FakeDevice silent = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { reached++; throw new IOException("timeout"); } };
            FakeNetwork both = new FakeNetwork(cellular(true));
            both.names.put("100.101.2.9", new MagicDns.Reply(true, "phone.tail1234.ts.net"));
            both.names.put("100.101.2.3", new MagicDns.Reply(true, "tablet.tail1234.ts.net"));
            expect(AwayTest.run(silent, both, setup, PIN, T0) == AwayTest.Outcome.DEVICE_NO_ANSWER, "no answer");
            FakeDevice gone = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { throw new AwayTest.NoAddress("none"); } };
            expect(AwayTest.run(gone, new FakeNetwork(cellular(true)), setup, PIN, T0) == AwayTest.Outcome.NO_ADDRESS, "address gone");
            store.failWrites = true;
            expect(AwayTest.run(new FakeDevice(true), new FakeNetwork(cellular(true)), setup, PIN, T0) == AwayTest.Outcome.NOT_KEPT, "could not be saved");
            expect(!setup.setUp(PIN), "nothing counts");
        } });

        check("a request with no answer names the broken side (R6-53): this phone's Tailscale (not installed, off, no tunnel), the other tailnet, or the device", new Body() { @Override public void run() {
            final FakeDevice silent = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { reached++; throw new IOException("timeout"); } };
            AwaySetup setup = new AwaySetup(new MemoryStore());
            FakeNetwork net = new FakeNetwork(cellular(true));
            net.tailscale = TailscaleState.read(false, new java.util.ArrayList<TailscaleState.Vpn>());
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.PHONE_NO_APP && net.lookups == 0, "no Tailscale app on this phone: no lookups needed");
            net.tailscale = TailscaleState.read(true, new java.util.ArrayList<TailscaleState.Vpn>());
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.PHONE_OFF && net.lookups == 0, "installed, no VPN: off");
            net.tailscale = new FakeNetwork().tailscale;
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.PHONE_NO_TUNNEL, "connected, but Tailscale's resolver is silent: the tunnel carries nothing");
            net.names.put("100.101.2.9", new MagicDns.Reply(true, "phone.tail1234.ts.net"));
            net.names.put("100.101.2.3", new MagicDns.Reply(true, null));
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.DEVICE_NO_ANSWER, "a reply with no name that is not NXDOMAIN (REFUSED, SERVFAIL) is not evidence of another tailnet");
            net.names.put("100.101.2.3", new MagicDns.Reply(true, null, true));
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.DEVICE_OTHER_TAILNET, "this phone has a name and the resolver says the device's address does not exist: another tailnet");
            net.names.clear();
            net.names.put("100.101.2.3", new MagicDns.Reply(true, null));
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.DEVICE_NO_ANSWER, "resolver answers but this phone has no name either (MagicDNS off?): the device did not answer, never 'another account'");
            net.names.put("100.101.2.3", new MagicDns.Reply(true, "tablet.tail1234.ts.net"));
            expect(AwayTest.run(silent, net, setup, PIN, T0) == AwayTest.Outcome.DEVICE_NO_ANSWER, "both known: the device did not answer");
            // A network that changed during the request explains the failure better than any blame.
            final FakeNetwork changing = new FakeNetwork(cellular(true));
            FakeDevice wifiBack = new FakeDevice(true) { @Override public String reachViaTailscale() throws IOException { reached++; changing.changes++; throw new IOException("timeout"); } };
            expect(AwayTest.run(wifiBack, changing, setup, PIN, T0) == AwayTest.Outcome.NETWORK_CHANGED, "a network change during a failed request is NETWORK_CHANGED, not a blame");
            expect(AwayTest.phoneSide(AwayTest.Outcome.PASSED) == AwayTest.Side.OK && AwayTest.deviceSide(AwayTest.Outcome.PASSED) == AwayTest.Side.OK, "pass: both sides");
            expect(AwayTest.phoneSide(AwayTest.Outcome.PHONE_OFF) == AwayTest.Side.FAILED && AwayTest.deviceSide(AwayTest.Outcome.PHONE_OFF) == AwayTest.Side.NOT_CHECKED, "phone side failed: the device's is not checked");
            expect(AwayTest.phoneSide(AwayTest.Outcome.DEVICE_NO_ANSWER) == AwayTest.Side.OK && AwayTest.deviceSide(AwayTest.Outcome.DEVICE_NO_ANSWER) == AwayTest.Side.FAILED, "device side failed, this phone fine");
            expect(AwayTest.phoneSide(AwayTest.Outcome.WIFI_ON) == AwayTest.Side.NOT_CHECKED && AwayTest.deviceSide(AwayTest.Outcome.WIFI_ON) == AwayTest.Side.NOT_CHECKED, "a gate stops before either check");
            for (AwayTest.Outcome each : AwayTest.Outcome.values()) {
                String words = Marked.plain(AwayWording.outcome(each, "Tablet"));
                expect(!words.isEmpty() && !words.contains("**"), "every end has words: " + each);
            }
            expect(Marked.plain(AwayWording.outcome(AwayTest.Outcome.PHONE_OFF, "Tablet")).startsWith("The problem is on this phone."), "the phone side is named first");
            expect(Marked.plain(AwayWording.outcome(AwayTest.Outcome.DEVICE_NO_ANSWER, "Tablet")).startsWith("The problem is on Tablet."), "the device side is named by its name");
            expect(Marked.plain(AwayWording.outcome(AwayTest.Outcome.DEVICE_NO_ANSWER, null)).startsWith("The problem is on your spare phone or tablet."), "or by 'your spare phone or tablet'");
        } });

        check("Tailscale on this device is read from what Android shows: the app, and a VPN with a Tailscale address (never a plain network's 100.x, which carriers use)", new Body() { @Override public void run() {
            List<TailscaleState.Vpn> none = new java.util.ArrayList<>();
            expect(TailscaleState.read(false, none).presence == TailscaleState.Presence.NOT_INSTALLED, "no app, no VPN");
            expect(TailscaleState.read(true, none).presence == TailscaleState.Presence.INSTALLED_NOT_CONNECTED, "app, no VPN");
            TailscaleState on = TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.9"), Arrays.asList("100.100.100.100"), "tail1234.ts.net, example.com")));
            expect(on.presence == TailscaleState.Presence.CONNECTED && "100.101.2.9".equals(on.address) && "tail1234.ts.net".equals(on.tailnetDomain), "connected, with its address and tailnet");
            expect(TailscaleState.read(false, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.9"), Arrays.asList("100.100.100.100"), ""))).presence == TailscaleState.Presence.CONNECTED, "Tailscale's resolver is certain even if the app is not visible (a work profile, a sideload)");
            expect(TailscaleState.read(false, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.88.0.2"), Arrays.asList("10.0.0.1"), ""))).presence == TailscaleState.Presence.NOT_INSTALLED, "another VPN in 100.64/10 (NetBird, WARP) without the Tailscale app is not Tailscale");
            expect(TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("10.8.0.2"), Arrays.asList("10.8.0.1"), ""))).presence == TailscaleState.Presence.INSTALLED_NOT_CONNECTED, "another VPN is on, Tailscale is not");
            expect(TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.88.0.2"), Arrays.asList("10.0.0.1"), ""))).presence == TailscaleState.Presence.CONNECTED, "with the app installed a 100.x VPN counts");
            expect(!TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.88.0.2"), Arrays.asList("10.0.0.1"), ""))).certain
                && TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.9"), Arrays.asList("100.100.100.100"), ""))).certain
                && TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.88.0.2"), Arrays.asList("10.0.0.1"), "tail1.ts.net"))).certain, "certain only with Tailscale's resolver or a ts.net domain (PR #182: another VPN must not make the warning name the device)");
            expect("tail1234.ts.net".equals(TailscaleState.tailnetDomain(".tail1234.ts.net")) && TailscaleState.tailnetDomain("example.com") == null && TailscaleState.tailnetDomain(null) == null, "the tailnet domain");
            expect(TailscaleState.tailscaleAddresses(Arrays.asList("192.168.1.20", "100.101.2.3", "100.200.0.1", "8.8.8.8")).equals(Arrays.asList("100.101.2.3")), "100.64.0.0/10 only: 100.101.x yes, 100.200.x (outside the range) no");
        } });

        check("the reverse lookup of Tailscale's resolver: the query's bytes, a name read through compression, an error answer still counts as an answer, a foreign packet does not", new Body() { @Override public void run() throws Exception {
            byte[] query = MagicDns.reverseQuery(0x1234, "100.101.2.3");
            expect((query[0] & 0xff) == 0x12 && (query[1] & 0xff) == 0x34 && query[5] == 1 && query[2] == 1, "id, one question, recursion desired");
            String asked = new String(query, 12, query.length - 12, "ISO-8859-1");
            expect(asked.contains("\u0001" + "3" + "\u0001" + "2" + "\u0003" + "101" + "\u0003" + "100" + "\u0007in-addr\u0004arpa"), "PTR name d.c.b.a.in-addr.arpa");
            // A reply the way a resolver writes it: the question echoed, one PTR answer whose name starts with a pointer back into the packet.
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            out.write(query, 0, 2); out.write(0x81); out.write(0x80); out.write(0); out.write(1); out.write(0); out.write(1); out.write(0); out.write(0); out.write(0); out.write(0);
            out.write(query, 12, query.length - 12);
            out.write(0xc0); out.write(12); out.write(0); out.write(12); out.write(0); out.write(1); out.write(0); out.write(0); out.write(0); out.write(60);
            byte[] fixed = "\u000cpixel-tablet\u0008tail1234\u0002ts\u0003net\u0000".getBytes("ISO-8859-1");
            out.write(0); out.write(fixed.length); out.write(fixed);
            byte[] reply = out.toByteArray();
            MagicDns.Reply parsed = MagicDns.parse(reply, reply.length, 0x1234);
            expect(parsed != null && parsed.answered && "pixel-tablet.tail1234.ts.net".equals(parsed.name), "the name: " + (parsed == null ? null : parsed.name));
            expect(MagicDns.parse(reply, reply.length, 0x1235) == null, "another question's reply is not ours");
            byte[] asQuery = reply.clone(); asQuery[2] = 0x01;
            expect(MagicDns.parse(asQuery, asQuery.length, 0x1234) == null, "a query is not a reply");
            expect(MagicDns.parse(reply, 20, 0x1234) == null || MagicDns.parse(reply, 20, 0x1234).name == null, "a cut-short packet gives no name");
            byte[] refused = Arrays.copyOf(reply, 12); refused[3] = (byte) 0x85; refused[7] = 0; refused[5] = 0;
            MagicDns.Reply no = MagicDns.parse(refused, refused.length, 0x1234);
            expect(no != null && no.answered && no.name == null, "REFUSED is an answer with no name: the tunnel works");
            expect(!no.notFound, "REFUSED is not NXDOMAIN");
            byte[] nx = Arrays.copyOf(reply, 12 + query.length - 12); nx[3] = (byte) 0x83; nx[7] = 0; // NXDOMAIN, the PTR question echoed, no answer
            MagicDns.Reply gone = MagicDns.parse(nx, nx.length, 0x1234);
            expect(gone != null && gone.notFound, "a whole NXDOMAIN reply echoing the PTR question says the name does not exist");
            byte[] cut = Arrays.copyOf(nx, 12); cut[5] = 1; // advertises a question, ends at the header
            MagicDns.Reply broken = MagicDns.parse(cut, cut.length, 0x1234);
            expect(broken == null || !broken.notFound, "a cut-short NXDOMAIN is never taken as 'not found'");
            // On the wire: a local UDP socket plays the resolver.
            final java.net.DatagramSocket server = new java.net.DatagramSocket(0, java.net.InetAddress.getByName("127.0.0.1"));
            Thread resolver = new Thread(new Runnable() { @Override public void run() {
                try {
                    byte[] buffer = new byte[512];
                    java.net.DatagramPacket in = new java.net.DatagramPacket(buffer, buffer.length);
                    server.receive(in);
                    byte[] answer = Arrays.copyOf(buffer, in.getLength());
                    answer[2] = (byte) 0x81; answer[3] = (byte) 0x83; // a response, NXDOMAIN
                    server.send(new java.net.DatagramPacket(answer, answer.length, in.getAddress(), in.getPort()));
                } catch (java.io.IOException ended) { }
            } });
            resolver.start();
            MagicDns.Reply wire = MagicDns.reverse("127.0.0.1", server.getLocalPort(), "100.101.2.3", 2_000);
            expect(wire.answered && wire.name == null, "over UDP: an NXDOMAIN is an answer with no name");
            server.close();
            java.net.DatagramSocket nobody = new java.net.DatagramSocket(0, java.net.InetAddress.getByName("127.0.0.1"));
            int port = nobody.getLocalPort();
            long t = System.nanoTime();
            MagicDns.Reply silent = MagicDns.reverse("127.0.0.1", port, "100.101.2.3", 400);
            expect(!silent.answered && silent.name == null && (System.nanoTime() - t) / 1_000_000 < 3_000, "no reply: silent, within the timeout");
            nobody.close();
            expect(!MagicDns.reverse("127.0.0.1", 9, "not an address", 400).answered, "a bad address is never sent");
        } });

        check("the guide's steps: what the app can read is ticked, the first step still to do opens, the test is the next thing on the smooth path, key expiry never blocks", new Body() { @Override public void run() {
            AwayGuide.Facts f = new AwayGuide.Facts();
            List<AwayGuide.Step> fresh = AwayGuide.steps(f);
            expect(fresh.size() == 5 && fresh.get(0).state == AwayGuide.State.TO_DO && AwayGuide.current(fresh) == 0 && !AwayGuide.readyForTest(fresh), "a new user starts at step 1");
            f.presence = TailscaleState.Presence.CONNECTED;
            expect(AwayGuide.current(AwayGuide.steps(f)) == 1, "Tailscale on this phone is ticked: the other device is next");
            f.other = AwayReady.State.WAITING_FOR_DEVICE;
            expect(AwayGuide.steps(f).get(1).state == AwayGuide.State.WAITING && AwayGuide.current(AwayGuide.steps(f)) == 1, "no answer from the other device yet");
            f.other = AwayReady.State.READY;
            List<AwayGuide.Step> smooth = AwayGuide.steps(f);
            expect(smooth.get(0).done() && smooth.get(1).done() && AwayGuide.readyForTest(smooth) && AwayGuide.current(smooth) == 4, "both devices on Tailscale: straight to the test, the recommended steps do not block it");
            expect(smooth.get(2).state == AwayGuide.State.RECOMMENDED && smooth.get(3).state == AwayGuide.State.RECOMMENDED && !smooth.get(3).required, "battery and key expiry are recommended and not checked");
            f.deviceSilent = true; // the address is on record, but a live request found nothing there: the tick is dropped and this step is the one to open
            List<AwayGuide.Step> silent = AwayGuide.steps(f);
            expect(silent.get(1).state == AwayGuide.State.SILENT && !silent.get(1).done() && !AwayGuide.readyForTest(silent) && AwayGuide.current(silent) == 1, "a device that does not answer now is not ticked: " + silent.get(1).state);
            expect(AwayWording.state(silent.get(1), "Tablet").equals(AwayWording.STATE_SILENT) && Marked.plain(AwayWording.otherSilent("Tablet")).startsWith("Tablet does not answer now.") && !AwayWording.state(silent.get(1), "Tablet").equals(AwayWording.STATE_CHECKED), "and says so in words");
            f.deviceSilent = false;
            f.keepRunningDone = true; f.keyExpiryDone = true; f.tested = true;
            List<AwayGuide.Step> all = AwayGuide.steps(f);
            expect(all.get(2).state == AwayGuide.State.DONE_CONFIRMED && all.get(3).state == AwayGuide.State.DONE_CONFIRMED && all.get(4).state == AwayGuide.State.DONE_CHECKED, "what only the user can see is 'confirmed', the test is 'checked'");
            AwayGuide.Facts tablet = new AwayGuide.Facts();
            tablet.where = AwayGuide.Where.TABLET; tablet.keepRunningChecked = true;
            List<AwayGuide.Step> there = AwayGuide.steps(tablet);
            expect(there.size() == 4 && there.get(1).id == AwayGuide.Id.KEEP_RUNNING && there.get(1).state == AwayGuide.State.TO_DO && there.get(1).required, "on the tablet the battery setting is read, so it is a to-do the app can tick");
            tablet.presence = TailscaleState.Presence.CONNECTED; tablet.keepRunningDone = true;
            List<AwayGuide.Step> ok = AwayGuide.steps(tablet);
            expect(ok.get(1).state == AwayGuide.State.DONE_CHECKED && AwayGuide.current(ok) == 3 && AwayGuide.readyForTest(ok), "tablet ready: finish on the phone");
        } });

        check("the wording: the failure sentences name the device and the next step; the new guide's words keep the owner's rules (bold key words, no host or server, the paired device by name)", new Body() { @Override public void run() throws Exception {
            String never = Wording.longOutage(AwaySetup.Failure.AWAY_NEVER_SET_UP, "Tablet");
            expect(never.equals("This phone can't reach Tablet. If you're away from home, that needs a one-time setup, done at home: Use it away from home."), "never: " + never);
            String only = Wording.longOutage(AwaySetup.Failure.AWAY_ONLY_HOME, "Tablet");
            expect(only.equals("This phone can't reach Tablet. It works on your home Wi-Fi."), "only: " + only);
            String set = Wording.longOutage(AwaySetup.Failure.AWAY_SET_UP, "Tablet");
            String deviceSide = Wording.longOutage(AwaySetup.Failure.AWAY_DEVICE_TAILSCALE, "Tablet");
            expect(deviceSide.equals("Tablet can't be reached away from home: open Tailscale on it."), "device side: " + deviceSide);
            expect(Wording.longOutage(AwaySetup.Failure.AWAY_DEVICE_TAILSCALE, "Tablet", true).equals("Tablet can't be reached away from home: open Tailscale on it. Tailscale was off on it when this phone last saw it."), "device side, it said off");
            expect(Wording.longOutage(AwaySetup.Failure.AWAY_DEVICE_TAILSCALE, null).equals("Your spare phone or tablet can't be reached away from home: open Tailscale on it."), "device side, no name: " + Wording.longOutage(AwaySetup.Failure.AWAY_DEVICE_TAILSCALE, null));
            expect(set.startsWith("This phone can't reach Tablet. Open Tailscale on this phone and check that it is on and signed in with the same account.")
                && set.contains("its Tailscale sign-in may have expired") && !set.contains("Check that it has power and Wi-Fi"), "set up: " + set);
            String ordinary = Wording.longOutage(AwaySetup.Failure.ORDINARY, "Tablet");
            expect(ordinary.equals(Wording.stillCannotReach("Tablet")) && ordinary.contains("Check it has power and Wi-Fi."), "ordinary: " + ordinary);
            String hint = Wording.longOutage(AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT, "Tablet");
            expect(hint.startsWith(ordinary) && hint.endsWith("Away from home? Use the button below."), "hint: " + hint);
            String tsHint = Wording.longOutage(AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT, "Tablet");
            expect(tsHint.startsWith(ordinary) && tsHint.endsWith("Away from home? Open Tailscale on this phone and check it is on and signed in with the same account."), "ts hint: " + tsHint);
            String reminder = Marked.plain(AwayWording.reminder("Tablet", 152));
            expect(reminder.contains("about 152 days") && reminder.contains("every 180 days") && reminder.contains("Disable key expiry") && reminder.contains("Tablet"), "reminder: " + reminder);
            expect(reminder.endsWith("It always reminds you on day 150.") && AwaySetup.REMINDER_AFTER_DAYS == 150 && reminder.contains("shorter expiry"), "the reminder stays on day 150 and says a shorter period is not seen: " + reminder);
            String offline = Wording.longOutage(AwaySetup.Failure.NO_INTERNET, "Tablet");
            expect(offline.startsWith("This phone has no internet connection, so it cannot reach Tablet.") && !offline.contains("Tailscale") && !offline.contains("setup"), "no internet: " + offline);
            expect(Wording.AWAY_NOT_SAVED.startsWith("This phone could not save your answer") && Wording.AWAY_NOT_SAVED.contains("nothing changed"), "not saved: " + Wording.AWAY_NOT_SAVED);
            // The home row (R6-06): a bold question, the state under it.
            expect(AwayWording.ROW_QUESTION.equals("Can this work when you're away from home?"), "the question");
            expect(AwayWording.rowState(AwaySetup.Status.WORKS, T0).startsWith("Passed the test on ") && AwayWording.rowState(AwaySetup.Status.NOT_TESTED, 0).startsWith("Not yet.")
                && AwayWording.rowState(AwaySetup.Status.ONLY_HOME, 0).startsWith("Only at home") && AwayWording.rowState(AwaySetup.Status.OFFER, 0).startsWith("Not set up yet"), "the away row's state words");
            // A passed test is a day, never the state of the connection now (owner review, 27 November 2026; its date and its time are said, and the present is its own line).
            String worked = Marked.plain(AwayWording.worked(T0)), passed = AwayWording.state(new AwayGuide.Step(AwayGuide.Id.TEST, AwayGuide.State.DONE_CHECKED, true), "Tablet", T0);
            expect(worked.startsWith("It passed the test on " + AwayWording.testedOn(T0) + ".") && !worked.contains("works") && passed.equals("Passed on " + AwayWording.testedOn(T0)) && passed.matches("Passed on \\d{1,2} [A-Z][a-z]{2}, \\d\\d:\\d\\d"), "the test's pass says its day and time: " + worked + " / " + passed);
            expect(AwayWording.state(new AwayGuide.Step(AwayGuide.Id.TEST, AwayGuide.State.DONE_CHECKED, true), "Tablet").equals("Passed") && AwayWording.state(new AwayGuide.Step(AwayGuide.Id.THIS_APP, AwayGuide.State.DONE_CHECKED, true), "Tablet", T0).equals(AwayWording.STATE_CHECKED), "a pass with no date keeps the bare word; the other steps do not take one");
            String right = Marked.plain(AwayWording.liveNo("Tablet", Wording.lastReached(T0, T0 + 5 * 60_000L)));
            expect(Marked.plain(AwayWording.liveYes("Tablet")).equals("Right now: Tablet answers this phone.") && right.equals("Right now: this phone can't reach Tablet.\nLast reached 5 min ago.") && Marked.plain(AwayWording.LIVE_CHECKING).equals("Right now: checking\u2026"), "the live lines: " + right);
            // "Direct connection" (its own Tailscale address, or its home Wi-Fi address with this phone on that Wi-Fi) or "Via another Tailscale device" (its home address while this phone is away); nothing more (owner, 28 November 2026).
            expect(AwayWording.route("100.101.2.40", true).equals("Direct connection") && AwayWording.route("192.168.50.31", false).equals("Direct connection") && AwayWording.route("192.168.50.31", true).equals("Via another Tailscale device")
                && AwayWording.route(null, true).isEmpty() && AwayWording.route("", false).isEmpty(), "the route words");
            expect(Marked.plain(AwayWording.liveYes("Tablet", AwayWording.route("192.168.50.31", true))).equals("Right now: Tablet answers this phone.\nVia another Tailscale device") && Marked.plain(AwayWording.liveYes("Tablet", "")).equals("Right now: Tablet answers this phone."), "the live line with and without its subtitle");
            expect(Wording.spare(null).equals("your spare phone or tablet") && Wording.spare("  ").equals("your spare phone or tablet") && Wording.spare("Device").equals("your spare phone or tablet") && Wording.spare(" Tablet ").equals("Tablet")
                && Wording.capital("your spare phone or tablet").equals("Your spare phone or tablet") && Wording.capital("").equals(""), "spare() and capital()");
            expect(Wording.awayOnlyHome("Device").equals("This phone can't reach your spare phone or tablet. It works on your home Wi-Fi.") && Wording.reconnecting(null).startsWith("Reconnecting to your spare phone or tablet…"), "a stored fallback name or none never prints");
            expect(Wording.phoneTitle(null).equals("Sminarium") && Wording.phoneTitle("Tablet").equals("Tablet") && Wording.phoneTitle("Device").equals("Your spare phone or tablet"), "the home title");
            expect(Wording.tailscaleLike("Pixel Tablet").equals("pixel-tablet") && Wording.tailscaleLike(" Kitchen  Tab_S6! ").equals("kitchen-tab-s6") && Wording.tailscaleLike("").equals("") && Wording.tailscaleLike(null).equals(""), "tailscaleLike()");
            expect(Marked.plain(AwayWording.expiryTwo(true, "Pixel Tablet")).equals("2. Find Pixel Tablet in the list. Tailscale may call it pixel-tablet.") && Marked.plain(AwayWording.expiryTwo(true, "tablet")).equals("2. Find tablet in the list.")
                && Marked.plain(AwayWording.expiryTwo(true, null)).equals("2. Find your spare phone or tablet in the list.") && Marked.plain(AwayWording.expiryTwo(false, null)).equals("2. Find this device in the list."), "the key-expiry step names the device, with the likely Tailscale spelling only when it differs");
            expect(Marked.plain(AwayWording.EXPIRY_THREE).contains("Disable key expiry") && Marked.plain(AwayWording.EXPIRY_FOUR).contains("Expiry disabled") && Marked.plain(AwayWording.EXPIRY_TAGS).contains("Expired"), "the tags are explained");
            expect(Marked.plain(AwayWording.expiryWhy(true, "Tablet")).contains("Recommended, but optional."), "key expiry is recommended but optional (owner, R6-49)");
            // The state words: 'confirmed by you, not checked by the app' only where nothing can be read.
            for (AwayGuide.Id id : AwayGuide.Id.values()) {
                for (AwayGuide.State state : AwayGuide.State.values()) {
                    String words = AwayWording.state(new AwayGuide.Step(id, state, id != AwayGuide.Id.KEY_EXPIRY), "Tablet");
                    expect(!words.isEmpty(), "state words for " + id + " " + state);
                    if (words.equals(AwayWording.STATE_CONFIRMED)) expect(state == AwayGuide.State.DONE_CONFIRMED, "confirmed-by-you words only for a confirmed step");
                }
            }
            // One idea per line, and the device terms of D61: the paired device by its name, the one in hand "this device" or "this phone"; "host" and "server" are never said.
            java.util.regex.Pattern banned = java.util.regex.Pattern.compile("agent device|other phone|other device\\b|\\b[Tt]he device\\b|\\bhost\\b|\\bserver\\b|\\bhub\\b|Oh My Pi|\\bOMP\\b");
            java.util.List<String> all = new java.util.ArrayList<>(Arrays.asList(AwayWording.INTRO_THIS_DEVICE, AwayWording.INTRO_AWAY, AwayWording.INTRO_TAILSCALE, AwayWording.INTRO_BOTH, AwayWording.GOOD_ONE_VPN,
                AwayWording.GOOD_CONNECTION_REQUEST, AwayWording.GOOD_NOTIFICATIONS, AwayWording.GOOD_COMPANY, AwayWording.howLines(true, "Tablet"), AwayWording.howLines(false, null), AwayWording.getSteps(true, "Tablet"), AwayWording.getSteps(false, null),
                AwayWording.offSteps(true), AwayWording.otherReady("Tablet"), AwayWording.otherSilent("Tablet"), AwayWording.otherWaiting("Tablet"), AwayWording.otherAsking("Tablet"), AwayWording.keepWhy(true, "Tablet"), AwayWording.keepWhy(false, null), AwayWording.keepHow(true, "Tablet"),
                AwayWording.expiryWhy(true, "Tablet"), AwayWording.expiryWhy(false, null), AwayWording.testTwo("Tablet"), AwayWording.TEST_READY, AwayWording.TEST_NOT_READY, AwayWording.worked(T0), AwayWording.liveYes("Tablet"), AwayWording.liveNo("Tablet", "Last reached at 11:29"), AwayWording.offer("Tablet"), AwayWording.reminder("Tablet", 160),
                AwayWording.CARD_NOT_INSTALLED, AwayWording.CARD_OFF, AwayWording.CARD_ON, AwayWording.CARD_WHY, AwayWording.FINISH_ONE, AwayWording.FINISH_TWO, AwayWording.FINISH_THREE, AwayWording.FINISH_WIFI, AwayWording.KEEP_OK, AwayWording.KEEP_NOT_OK));
            for (AwayTest.Outcome each : AwayTest.Outcome.values()) all.add(AwayWording.outcome(each, "Tablet"));
            for (String sentence : all) {
                expect(!banned.matcher(Marked.plain(sentence)).find(), "a banned term in: " + sentence);
                expect(Marked.bold(sentence).size() > 0 || sentence.length() < 60, "a long text with no bold key word: " + sentence);
                int marks = 0;
                for (int at = sentence.indexOf("**"); at >= 0; at = sentence.indexOf("**", at + 2)) marks++;
                expect(marks % 2 == 0, "an unclosed bold mark in: " + sentence);
            }
        } });

        check("key-expiry reminder: nothing before the test passed, due at day 150, never when expiry is off, snoozed a day, restarted by signing in again", new Body() { @Override public void run() {
            AwaySetup setup = new AwaySetup(new MemoryStore());
            expect(!setup.reminderDue(PIN, T0 + 400 * DAY), "no setup, no reminder");
            setup.taskSucceeded(PIN, T0);
            setup.start(PIN);
            expect(!setup.reminderDue(PIN, T0 + 400 * DAY), "started but never tested: no key clock");
            setup.testPassed(PIN, "100.101.2.3", T0);
            expect(!setup.reminderDue(PIN, T0 + 149 * DAY + DAY - 1), "just before day 150");
            expect(setup.reminderDue(PIN, T0 + 150 * DAY), "day 150");
            expect(setup.daysSinceKeyStart(PIN, T0 + 152 * DAY) == 152, "the days named");
            expect(setup.snoozeReminder(PIN, T0 + 150 * DAY) && !setup.reminderDue(PIN, T0 + 150 * DAY + DAY - 1) && setup.reminderDue(PIN, T0 + 151 * DAY), "snoozed for a day");
            setup.testPassed(PIN, "100.101.2.3", T0 + 160 * DAY);
            expect(setup.get().keyFrom == T0, "a later passed test does not restart the clock");
            expect(setup.signedInAgain(PIN, T0 + 200 * DAY) && !setup.reminderDue(PIN, T0 + 349 * DAY) && setup.reminderDue(PIN, T0 + 350 * DAY), "signing in again restarts the 150 days");
            expect(setup.confirm(PIN, AwaySetup.Row.EXPIRY, T0 + 351 * DAY) && !setup.reminderDue(PIN, T0 + 900 * DAY), "expiry off: never again");
            expect(setup.unconfirm(PIN, AwaySetup.Row.EXPIRY) && setup.reminderDue(PIN, T0 + 900 * DAY), "expiry back on: it is due again");
        } });

        check("another device starts from nothing and the first device's record is dropped, not mixed", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            setup.taskSucceeded(PIN, T0);
            setup.testPassed(PIN, "100.101.2.3", T0);
            setup.confirm(PIN, AwaySetup.Row.EXPIRY, T0);
            expect(setup.status(OTHER) == AwaySetup.Status.NOT_OFFERED && !setup.setUp(OTHER) && !setup.reminderDue(OTHER, T0 + 999 * DAY), "nothing for the other device");
            expect(setup.expiry(OTHER) == AwaySetup.Mark.TO_DO && setup.tested(OTHER) == AwaySetup.Mark.WAITING, "no row carried over");
            expect(setup.taskSucceeded(OTHER, T0 + DAY), "a success of the other device");
            expect(setup.cardVisible(OTHER) && !setup.setUp(OTHER) && OTHER.equals(setup.get().pin), "its card is offered and nothing of the first remains");
            expect(!setup.setUp(PIN) && setup.status(PIN) == AwaySetup.Status.NOT_OFFERED, "the first device's setup is gone");
        } });

        check("a write that fails changes nothing, and a record that cannot be read is no record", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            setup.taskSucceeded(PIN, T0);
            store.failWrites = true;
            expect(!setup.chooseOnlyAtHome(PIN) && setup.cardVisible(PIN), "the answer was not saved, so the card stays");
            expect(!setup.testPassed(PIN, "100.101.2.3", T0) && !setup.setUp(PIN), "a test that could not be saved does not count");
            expect(!setup.confirm(PIN, AwaySetup.Row.BATTERY, T0) && setup.battery(PIN) == AwaySetup.Mark.TO_DO, "a confirmation that could not be saved is not one");
            store.failWrites = false;
            Map<String, String> junk = new HashMap<>();
            junk.put("pin", PIN);
            junk.put("choice", "SOMETHING_NEW");
            expect(new AwaySetup(new MemoryStore() { { kept = junk; } }).status(PIN) == AwaySetup.Status.NOT_OFFERED, "a choice this build does not know");
            junk.put("choice", "STARTED");
            junk.put("tested", "not a number");
            junk.put("key_from", "-5");
            AwaySetup read = new AwaySetup(new MemoryStore() { { kept = junk; } });
            expect(read.status(PIN) == AwaySetup.Status.NOT_TESTED && read.get().tested == 0 && read.get().keyFrom == 0, "bad numbers read as not yet");
            expect(new AwaySetup(new MemoryStore()).get().pin == null, "an empty store");
        } });

        check("clear forgets everything (a scripted test run starts clean)", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            AwaySetup setup = new AwaySetup(store);
            setup.taskSucceeded(PIN, T0);
            setup.testPassed(PIN, "100.101.2.3", T0);
            expect(setup.clear() && store.kept.isEmpty() && setup.status(PIN) == AwaySetup.Status.NOT_OFFERED, "cleared");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
