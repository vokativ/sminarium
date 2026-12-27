package com.vokativ.phoneagent.authlab;

import android.content.Context;

/**
 * Which away-from-home sentence a screen shows while this phone cannot reach the device ({@link AwaySetup#outage}), read from the phone's networks, the
 * device's stored addresses, the stored away answer and this phone's own Tailscale. The home screen and the task screen use the same answer, so a
 * task that loses the device away from home says what home says (owner, 25 November 2026: warn only while the app is open and the person is away
 * from home with the device out of reach over Tailscale, or while a task runs and the connection drops; nothing in the background).
 */
final class AwayOutage {
    private AwayOutage() { }

    /** How long one diagnosis of "which side is broken" is trusted before the next one runs. */
    private static final long DIAGNOSIS_FRESH_MILLIS = 30_000;
    // A diagnosis is used only for the outage that started it (see deviceSideKnown): one made before the outage began says nothing about it.
    /**
     * The diagnosis starts this long before the away wait ends, so the sentence is there the moment the wait is over and not a few seconds after it (owner review, 27 November 2026:
     * the warning is due about 30 seconds after the device stopped answering). It runs only for an outage that is already as long, never for a blip.
     */
    private static final long WARM_MILLIS = 15_000;
    private static String diagnosedPin;
    private static AwayTest.Outcome diagnosis;
    private static long diagnosedAt;
    private static boolean diagnosing;

    /**
     * The failure after {@code waitedMillis} of not reaching the device, or null while it is too early. The networks and Tailscale are not read before the
     * shortest wait ({@link AwaySetup#AWAY_WAIT_MILLIS}) is nearly over, and nothing is said before it is over; the last {@link #WARM_MILLIS} only get the diagnosis ready.
     */
    static AwaySetup.Failure failure(Context context, Link link, PhoneLink.Pairing pairing, long waitedMillis) {
        if (link == null || pairing == null) return null;
        boolean warming = waitedMillis >= AwaySetup.AWAY_WAIT_MILLIS - WARM_MILLIS && waitedMillis < AwaySetup.AWAY_WAIT_MILLIS;
        if (waitedMillis < AwaySetup.AWAY_WAIT_MILLIS && !warming) return null;
        AwaySetup.Network network = link.network();
        TailscaleState own = network.tailscale();
        // Only Tailscale's own resolver or a *.ts.net domain is positive evidence: another VPN in the same range (NetBird, WARP) with the Tailscale app installed
        // keeps the older "check this phone's Tailscale" sentence (review of PR #182).
        TailscaleState.Presence phone = own.presence == TailscaleState.Presence.CONNECTED && own.certain ? TailscaleState.Presence.CONNECTED : null;
        AwaySetup.Failure failure = AwayActivity.setup(context).outage(pairing.devicePin, warming ? AwaySetup.AWAY_WAIT_MILLIS : waitedMillis, network.networks(), pairing.addresses, phone);
        // The device's side is named only when the same diagnosis the away test uses ({@link AwayTest#diagnose}) found this phone's tunnel working and the device's
        // name on this phone's tailnet: another tailnet or a silent tunnel keeps the phone-side sentence. The diagnosis waits on the network, so it runs on a worker and
        // the sentence follows on the next tick of the screen.
        if (failure == AwaySetup.Failure.AWAY_DEVICE_TAILSCALE) {
            boolean known = deviceSideKnown(link, network, pairing.devicePin, System.currentTimeMillis() - waitedMillis);
            if (warming) return null;
            if (!known) return AwaySetup.Failure.AWAY_SET_UP;
        }
        return warming ? null : failure;
    }

    /** True when a diagnosis made during this outage ({@code outageStart}: when it began) said the device did not answer on a working tunnel and tailnet; starts one when there is none fresh. */
    private static boolean deviceSideKnown(final Link link, final AwaySetup.Network network, final String pin, long outageStart) {
        synchronized (AwayOutage.class) {
            long age = System.currentTimeMillis() - diagnosedAt;
            boolean mine = pin.equals(diagnosedPin) && diagnosedAt >= outageStart; // one made before this outage began (a blip that recovered) says nothing about it
            boolean fresh = mine && age < DIAGNOSIS_FRESH_MILLIS;
            if (!fresh && !diagnosing) {
                diagnosing = true;
                final long launched = System.currentTimeMillis(); // the result belongs to the outage that was on at launch: it is dated by it, not by when it finishes
                Thread worker = new Thread(new Runnable() {
                    @Override public void run() {
                        AwayTest.Outcome found = AwayTest.diagnose(AwayActivity.deviceOf(link), network);
                        synchronized (AwayOutage.class) { diagnosedPin = pin; diagnosis = found; diagnosedAt = launched; diagnosing = false; }
                    }
                }, "away-diagnosis");
                worker.setDaemon(true);
                worker.start();
            }
            return mine && diagnosis == AwayTest.Outcome.DEVICE_NO_ANSWER;
        }
    }

    /**
     * The sentence for a screen that needs the device while the app's own link to it is down ({@link PhoneLink#connection}: the transport, not an agent that fails while
     * the device answers): non-null when {@link #failure} says the device's Tailscale is the thing to open. A running task's screen, a task that cannot be loaded and home all use
     * it: the person has the app open (owner, 25 and 27 November 2026, D82).
     */
    static String warning(Context context, Link link, String device) {
        if (link == null) return null;
        PhoneLink.Pairing pairing = link.paired();
        PhoneLink.Connection state = link.connection();
        if (pairing == null || state.state != PhoneLink.State.RECONNECTING) return null;
        if (failure(context, link, pairing, System.currentTimeMillis() - state.sinceMillis) != AwaySetup.Failure.AWAY_DEVICE_TAILSCALE) return null;
        return Wording.awayDeviceTailscale(device, link.hostTailscaleOff());
    }
}
