package com.vokativ.phoneagent.authlab;

/**
 * Whether the checklist may tell the user to turn Wi-Fi off, as plain Java so the workstation runs it whole (tests/AwaySetupCheck.java).
 *
 * The test needs the device's Tailscale address on this phone, and the only route that can bring it is the one the phone already has (the
 * stored home addresses, over Wi-Fi); with Wi-Fi off, no route is left (Greptile, PR #73, P1). The address appears on the device only when
 * Tailscale is installed and signed in there, which is a step of the same checklist and can finish while this screen stays open. So the screen
 * keeps asking, with a growing wait, for as long as it is in front, and says what it is doing: it shows "Ready, now turn Wi-Fi off" only
 * once the address is on record ({@link State#READY}), and until then says to keep Wi-Fi on. Each {@link #step} is one attempt and does the
 * waiting-time arithmetic; the screen runs it on a worker and posts the next one after the delay it returns.
 */
final class AwayReady {
    enum State {
        /** Nothing has been tried yet in this screen's life. */
        CHECKING,
        /** The Tailscale address of the device is on record: Wi-Fi may be turned off. */
        READY,
        /** The device did not give an address (Tailscale is not up there yet, or no route now): keep Wi-Fi on; another attempt follows. */
        WAITING_FOR_DEVICE,
        /** The device refused this phone: terminal, nothing else on the screen means anything. */
        UNPAIRED
    }

    /** What the screen shows. */
    enum Screen { NOT_PAIRED, UNPAIRED, CHECKLIST }

    /** The waits between attempts while the device has no address: it grows, so a screen left open costs few connections. */
    static final long[] RETRY_MILLIS = {5_000, 10_000, 15_000, 30_000};

    private State state = State.CHECKING;
    private int tries;

    synchronized State state() { return state; }

    /** The screen came back or the user asked again: the waits start from the short one. */
    synchronized void restart() { tries = 0; }

    /**
     * One attempt (on a worker; it may use the network): {@link AwayTest#prepare}. Returns how long to wait before the next one, or -1 when there
     * is nothing more to try (ready, or refused).
     */
    long step(AwayTest.Device device) {
        AwayTest.Outcome outcome = AwayTest.prepare(device);
        synchronized (this) {
            if (outcome == null) {
                state = State.READY;
                return -1;
            }
            if (outcome == AwayTest.Outcome.UNPAIRED) {
                state = State.UNPAIRED;
                return -1;
            }
            state = State.WAITING_FOR_DEVICE;
            return RETRY_MILLIS[Math.min(tries++, RETRY_MILLIS.length - 1)];
        }
    }

    /**
     * Which screen to build. A phone that was refused keeps its pairing record (the user has to unpair it), so a record alone does not mean the
     * device still accepts it: the link's connection state or a refusal seen by a background attempt turns the screen into the unpaired one.
     */
    static Screen screen(boolean hasPairing, boolean connectionUnpaired, State ready) {
        if (!hasPairing) return Screen.NOT_PAIRED;
        if (connectionUnpaired || ready == State.UNPAIRED) return Screen.UNPAIRED;
        return Screen.CHECKLIST;
    }
}
