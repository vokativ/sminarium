package com.vokativ.phoneagent.authlab;

import java.util.concurrent.atomic.AtomicLong;

/**
 * Whether the app is really watching the phone's Wi-Fi and cellular networks come and go, and how many times they have. Plain Java so the
 * workstation tests the registration failures; {@link AndroidNetwork} supplies the two registrations (each with its own Android callback, which
 * Android's contract wants registered once) and calls {@link #event} from them.
 *
 * {@link #ready} is true only if BOTH registrations succeeded. A watch that is not ready must not vouch for "nothing changed": the at-home test
 * refuses to count a pass without it ({@link AwayTest}), because a counter that cannot move says nothing.
 */
final class NetworkWatch {
    /** One registration with Android. May throw a RuntimeException (too many callbacks, no permission). */
    interface Registration {
        void register();
    }

    private final AtomicLong count = new AtomicLong();
    private final boolean ready;

    NetworkWatch(Registration wifi, Registration cellular) {
        boolean ok = true;
        try { wifi.register(); } catch (RuntimeException failed) { ok = false; }
        try { cellular.register(); } catch (RuntimeException failed) { ok = false; } // still tried: a partial watch is as unusable, but both are attempted
        ready = ok;
    }

    /** A Wi-Fi or cellular network appeared or went. */
    void event() { count.incrementAndGet(); }

    long changes() { return count.get(); }

    boolean ready() { return ready; }
}
