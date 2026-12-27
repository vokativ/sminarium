package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.List;

/**
 * The checklist's at-home test as one plain-Java sequence (D31, flow-research/19 row 5), so the workstation runs the whole of it
 * (tests/AwaySetupCheck.java), not only its parts. {@link AwayActivity} supplies the real {@link Device} (over the link) and the real
 * {@link AwaySetup.Network}; both are fakes in the checks.
 *
 * In order: (1) if no Tailscale address of the device is known, ask the device for it over any route that works now, without touching the
 * link's ordinary state (the user is usually still on Wi-Fi at this point); (2) read the phone's networks: Wi-Fi on stops the test, no mobile data
 * stops it; (3) one authenticated request to the device's Tailscale address only; (4) read the networks again, and refuse to count the pass if
 * the watching of networks is not running (before: nothing is sent), Wi-Fi came back, the mobile data went, or a network appeared or went at any time during the request; (5) only then store the pass.
 * (6) If the request got no answer, say WHICH SIDE is broken (owner, 20 November 2026, #140 R6-53): {@link #diagnose} reads what this phone can see of its own Tailscale
 * (not installed, off, on) and asks Tailscale's resolver two questions ({@link MagicDns}): does it answer at all (this phone's tunnel works), and does it know a name
 * for the device's address (the device is on this phone's tailnet).
 * A pass proves that a pinned, fresh request reached the device at its Tailscale address while this phone had no Wi-Fi and had mobile data, the
 * whole time as far as Android tells the app. It does not prove which network carried the packets: no documented Android interface says so
 * for a VPN, and binding a socket to the cellular network to find out would bypass Tailscale, the thing under test.
 */
final class AwayTest {
    private AwayTest() { }

    /** The device as this test needs it. */
    interface Device {
        /** The device's Tailscale (100.64.0.0/10) address is on record on this phone. */
        boolean hasTailscaleAddress();

        /**
         * Asks the device for its addresses over any working route and records its Tailscale ones, changing nothing else (not the connection state, not
         * the last good address). {@link Unpaired} if the device says this phone is not paired; any other IOException if it could not be reached.
         */
        void learnTailscaleAddress() throws IOException;

        /** One fresh authenticated request to the Tailscale address only; the address that answered. {@link Unpaired}, {@link NoAddress} or IOException. */
        String reachViaTailscale() throws IOException;

        /** The device's Tailscale addresses on record, in stored order (empty if none). */
        List<String> tailscaleAddresses();
    }

    /** The device refused this phone (403) or this phone's key is gone: terminal, shown as "unpaired", never as a missing address. */
    static final class Unpaired extends IOException {
        private static final long serialVersionUID = 1L;
        Unpaired(String message) { super(message); }
    }

    /** No Tailscale address of the device is on record. */
    static final class NoAddress extends IOException {
        private static final long serialVersionUID = 1L;
        NoAddress(String message) { super(message); }
    }

    enum Outcome {
        PASSED, NOT_KEPT, WIFI_ON, NO_MOBILE_DATA, NO_ADDRESS, NETWORK_CHANGED, NOT_OBSERVING, UNPAIRED,
        /** The request got no answer, and this phone has no Tailscale app. */
        PHONE_NO_APP,
        /** ... and the app is installed, but no VPN carries a Tailscale address: it is off, signed out, or another VPN took its place. */
        PHONE_OFF,
        /** ... and Tailscale shows as connected, but Tailscale's resolver does not answer: the tunnel carries nothing (signed out, key expired, this app excluded). */
        PHONE_NO_TUNNEL,
        /** ... and this phone's tunnel works, this phone's own address has a name and the device's has none: the device is on another tailnet (another account). */
        DEVICE_OTHER_TAILNET,
        /** ... and this phone's tunnel works: the device itself did not answer (off, asleep, Tailscale off or expired there, or the host app is not running). */
        DEVICE_NO_ANSWER
    }

    /** What the phone-side check showed, for the two lines of the result. */
    enum Side { OK, FAILED, NOT_CHECKED }

    /** The phone's own Tailscale: it works ({@link Side#OK}), does not ({@link Side#FAILED}), or the test did not get as far ({@link Side#NOT_CHECKED}). */
    static Side phoneSide(Outcome outcome) {
        switch (outcome) {
            case PASSED: case DEVICE_OTHER_TAILNET: case DEVICE_NO_ANSWER: return Side.OK;
            case PHONE_NO_APP: case PHONE_OFF: case PHONE_NO_TUNNEL: return Side.FAILED;
            default: return Side.NOT_CHECKED;
        }
    }

    /** The device's side: it answered, did not, or the test did not get as far (the phone's own Tailscale failed first, or a gate stopped the test). */
    static Side deviceSide(Outcome outcome) {
        switch (outcome) {
            case PASSED: return Side.OK;
            case DEVICE_OTHER_TAILNET: case DEVICE_NO_ANSWER: return Side.FAILED;
            default: return Side.NOT_CHECKED;
        }
    }

    /**
     * One attempt to get the device's Tailscale address on record, asking the device for it if it is not (see {@link Device#learnTailscaleAddress}).
     * {@link AwayReady} repeats it while the checklist is in front, and the checklist tells the user to turn Wi-Fi off only once it has succeeded:
     * with Wi-Fi off the stored home addresses cannot answer, so an address not learned by then would not be learned at all (Greptile, PR #73, P1;
     * the phone's reconnect loop does not run on this screen). Null if the address is on record; {@link Outcome#UNPAIRED} if the device refused this
     * phone (the link's connection state then also becomes UNPAIRED, and the pairing record stays until the user unpairs); {@link Outcome#NO_ADDRESS}
     * if it could not be learned now. Apart from that refusal it changes nothing but the stored addresses.
     */
    static Outcome prepare(Device device) {
        if (device.hasTailscaleAddress()) return null;
        try {
            device.learnTailscaleAddress();
        } catch (Unpaired refused) {
            return Outcome.UNPAIRED;
        } catch (IOException notNow) {
            // no route now: the caller says what is missing
        }
        return device.hasTailscaleAddress() ? null : Outcome.NO_ADDRESS;
    }

    static Outcome run(Device device, AwaySetup.Network network, AwaySetup setup, String pin, long nowMillis) {
        try {
            Outcome notReady = prepare(device);
            // No Tailscale address of the device's own: the test still asks its other stored addresses, which another Tailscale device may route (a subnet router; owner,
            // 28 November 2026). A refusal still ends it.
            if (notReady != null && notReady != Outcome.NO_ADDRESS) return notReady;
            if (!network.observing()) return Outcome.NOT_OBSERVING; // no way to see a network come and go during the request: no pass is possible
            long changesBefore = network.changes();
            List<AwaySetup.Net> before = network.networks();
            AwaySetup.Gate gate = AwaySetup.gate(before);
            if (gate == AwaySetup.Gate.WIFI_ON) return Outcome.WIFI_ON;
            if (gate == AwaySetup.Gate.NO_MOBILE_DATA) return Outcome.NO_MOBILE_DATA;
            String address;
            try {
                address = device.reachViaTailscale();
            } catch (Unpaired | NoAddress passThrough) {
                throw passThrough;
            } catch (IOException noAnswer) {
                // A network that changed during the request explains a failure better than any blame (Wi-Fi came back, mobile data went).
                if (changed(network, changesBefore)) return Outcome.NETWORK_CHANGED;
                if (!device.hasTailscaleAddress()) return Outcome.NO_ADDRESS; // none of its own, and no other route answered: the setup's step is what is missing
                return diagnose(device, network);
            }
            if (changed(network, changesBefore)) return Outcome.NETWORK_CHANGED;
            return setup.testPassed(pin, address, nowMillis) ? Outcome.PASSED : Outcome.NOT_KEPT;
        } catch (Unpaired refused) {
            return Outcome.UNPAIRED;
        } catch (NoAddress none) {
            return Outcome.NO_ADDRESS;
        }
    }

    private static boolean changed(AwaySetup.Network network, long changesBefore) {
        return !network.observing() || network.changes() != changesBefore || AwaySetup.gate(network.networks()) != AwaySetup.Gate.OPEN;
    }

    /**
     * The request got no answer: which side is broken. First what this phone can read at once (the Tailscale app, a VPN with a Tailscale address); then, if
     * Tailscale looks connected, Tailscale's own resolver ({@link MagicDns}): silence means the tunnel carries nothing, an answer means this phone is fine. Then
     * the names: this phone's own address has one and the device's has none means another account (tailnet); otherwise the device simply did not answer.
     */
    static Outcome diagnose(Device device, AwaySetup.Network network) {
        TailscaleState mine = network.tailscale();
        if (mine.presence == TailscaleState.Presence.NOT_INSTALLED) return Outcome.PHONE_NO_APP;
        if (mine.presence == TailscaleState.Presence.INSTALLED_NOT_CONNECTED) return Outcome.PHONE_OFF;
        List<String> there = device.tailscaleAddresses();
        MagicDns.Reply theirs = there.isEmpty() ? MagicDns.Reply.SILENT : network.reverse(there.get(0));
        MagicDns.Reply own = mine.address == null ? MagicDns.Reply.SILENT : network.reverse(mine.address);
        if (!theirs.answered && !own.answered) return Outcome.PHONE_NO_TUNNEL;
        // Another tailnet only on positive evidence (review of #147): this phone's own address has a name, and Tailscale's resolver says NXDOMAIN for every
        // address stored for the device. A refused or failed lookup, or one stale address among others, leaves it "the device did not answer".
        if (own.name != null && !there.isEmpty() && allNotFound(network, there, theirs)) return Outcome.DEVICE_OTHER_TAILNET;
        return Outcome.DEVICE_NO_ANSWER;
    }

    private static boolean allNotFound(AwaySetup.Network network, List<String> addresses, MagicDns.Reply first) {
        if (!first.notFound) return false;
        for (int i = 1; i < addresses.size(); i++) if (!network.reverse(addresses.get(i)).notFound) return false;
        return true;
    }
}
