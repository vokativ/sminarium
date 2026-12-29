package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.function.BooleanSupplier;

/**
 * The gate a phone's hold puts in front of the agents' browser calls (docs/BROWSER.md "Live view and taking the page over"; 7 December 2026).
 * Plain Java with an injectable clock, so tests/BrowserHoldCheck.java runs it on a JVM with a fake one.
 *
 * It is not the browser's lock. Every agent call, of any session, passes {@link #awaitTurn} before it takes the browser: it goes on at once
 * when nobody holds the page, and waits while someone does. The call stays counted as running until {@link #leave}, and a hold is
 * taken only when no counted call is left, so a call never runs under a hold and a hold never starts under a call.
 *
 * A hold ends by {@link #release} (why "user"), by silence (why "lease": the holder renewed nothing for the lease time), by the cap (why
 * "limit": the longest a hold may last, whatever the phone does), by {@link #ended} (why "ended": the session is over) or by {@link #reset}
 * (why "reset": the holder's input did not finish in time and the page was closed). The listener is the one place that hears of an end, whichever
 * of these it was (a release call included). Delivery is registered when the hold is cleared and runs after the gate's lock is let go.
 */
final class BrowserHold {
    interface Clock {
        /** A monotonic clock in milliseconds. */
        long now();

        /** The wall clock in epoch milliseconds (for what the phone shows). */
        long wall();

        /** Waits at most {@code millis} on {@code monitor}, which the caller holds; may return early when notified. */
        void pause(Object monitor, long millis) throws InterruptedException;
    }

    /** The real clock: {@link System#nanoTime}, {@link System#currentTimeMillis} and {@link Object#wait}. */
    static final Clock REAL = new Clock() {
        @Override public long now() { return System.nanoTime() / 1_000_000L; }
        @Override public long wall() { return System.currentTimeMillis(); }
        @Override public void pause(Object monitor, long millis) throws InterruptedException { monitor.wait(Math.max(1, millis)); }
    };

    interface Listener {
        /** Registers the callback under the gate's lock. Delivery itself runs once outside the lock. */
        Runnable prepareRelease(String session, String client, String why);
    }

    enum Turn {
        /** Nobody holds the page: the caller is counted as running and goes on. */
        FREE,
        /** Still held (for {@link #awaitTurn}: its slice is over, time for a keep-alive byte). */
        WAIT,
        /** The caller's session ended while it waited. */
        ENDED
    }

    enum Took {
        /** The page is held by this client now. */
        TOOK,
        /** This client held it already; its lease was renewed. */
        RENEWED,
        /** Another client holds it, or is taking it. */
        OTHER,
        /** Agent calls were still running at the deadline. */
        BUSY,
        /** The session is not live any more. */
        GONE
    }

    /** What a phone is shown of a hold. */
    static final class Holder {
        final String session, client, name;
        final long sinceWall, expiresWall;

        Holder(String session, String client, String name, long sinceWall, long expiresWall) {
            this.session = session; this.client = client; this.name = name; this.sinceWall = sinceWall; this.expiresWall = expiresWall;
        }
    }

    /** One agent call at the gate. */
    static final class Waiter {
        final String caller;
        private boolean ended, admitted;

        Waiter(String caller) { this.caller = caller; }
    }

    private final Clock clock;
    private final long leaseMillis, maxMillis;
    private final Listener listener;
    // All guarded by this.
    private String session, client, name;
    private long since, sinceWall, leaseEnd;
    private String pendingClient;
    private int running;
    private final Set<Waiter> waiters = new HashSet<Waiter>();
    private final List<Runnable> events = new ArrayList<Runnable>();

    BrowserHold(Clock clock, long leaseMillis, long maxMillis, Listener listener) {
        this.clock = clock; this.leaseMillis = leaseMillis; this.maxMillis = maxMillis; this.listener = listener;
    }

    // ---------------------------------------------------------------------------------------------------------------- the agent's side

    /** Registers an agent call (of session {@code caller}) that is about to ask for its turn. Pair with {@link #leave}. */
    synchronized Waiter enter(String caller) {
        Waiter waiter = new Waiter(caller);
        waiters.add(waiter);
        return waiter;
    }

    /** The call is over (or gave up): it is no longer counted as running. */
    synchronized void leave(Waiter waiter) {
        waiters.remove(waiter);
        if (waiter.admitted) {
            waiter.admitted = false;
            running--;
            notifyAll();
        }
    }

    /** One look at the gate without waiting. {@link Turn#FREE} counts the call as running. */
    Turn poll(Waiter waiter) {
        Turn turn;
        List<Runnable> out;
        synchronized (this) {
            turn = pollLocked(waiter);
            out = drain();
        }
        fire(out);
        return turn;
    }

    /**
     * Waits for the call's turn for at most {@code sliceMillis}: {@link Turn#FREE} when the page is free (the call is counted as running),
     * {@link Turn#ENDED} when its session ended, {@link Turn#WAIT} when the slice ran out with the page still held (the caller writes a
     * keep-alive byte and asks again). A hold that lapses while the call waits is ended here, on time.
     */
    Turn awaitTurn(Waiter waiter, long sliceMillis) throws InterruptedException {
        List<Runnable> out = java.util.Collections.emptyList();
        try {
            synchronized (this) {
                try {
                    long end = clock.now() + sliceMillis;
                    for (;;) {
                        Turn turn = pollLocked(waiter);
                        long left = end - clock.now();
                        if (turn != Turn.WAIT || left <= 0) return turn;
                        long next = millisToExpiryLocked();
                        clock.pause(this, next >= 0 ? Math.min(left, Math.max(1, next)) : left);
                    }
                } finally {
                    out = drain();
                }
            }
        } finally {
            fire(out);
        }
    }

    private Turn pollLocked(Waiter waiter) {
        expireLocked();
        if (waiter.ended) return Turn.ENDED;
        if (session != null || pendingClient != null) return Turn.WAIT;
        if (!waiter.admitted) {
            waiter.admitted = true;
            running++;
        }
        return Turn.FREE;
    }

    // ---------------------------------------------------------------------------------------------------------------- the phone's side

    /**
     * The phone takes the page. Idempotent for the holder (renews its lease). Waits for agent calls under way, at most {@code maxWaitMillis},
     * and while it waits no new agent call goes on. {@code alive} is asked under the gate's lock, last of all: a session that ended meanwhile is {@link Took#GONE}.
     */
    Took take(String forSession, String forClient, String forName, long maxWaitMillis, BooleanSupplier alive) throws InterruptedException {
        List<Runnable> out = java.util.Collections.emptyList();
        boolean mine = false;
        try {
            synchronized (this) {
                try {
                    long end = clock.now() + Math.max(0, maxWaitMillis);
                    for (;;) {
                        expireLocked();
                        if (!alive.getAsBoolean()) return Took.GONE;
                        if (session != null) {
                            if (!session.equals(forSession) || !client.equals(forClient)) return Took.OTHER;
                            leaseEnd = clock.now() + leaseMillis;
                            return Took.RENEWED;
                        }
                        boolean otherPending = pendingClient != null && !mine;
                        if (!otherPending && running == 0) {
                            session = forSession; client = forClient; name = forName;
                            since = clock.now(); sinceWall = clock.wall(); leaseEnd = since + leaseMillis;
                            return Took.TOOK;
                        }
                        if (!otherPending) { pendingClient = forClient; mine = true; }
                        long left = end - clock.now();
                        if (left <= 0) return otherPending ? Took.OTHER : Took.BUSY;
                        clock.pause(this, left);
                    }
                } finally {
                    if (mine) { pendingClient = null; notifyAll(); }
                    out = drain();
                }
            }
        } finally {
            fire(out);
        }
    }

    /** The holder was heard from (a frame, an input): its lease runs from now. False when this client does not hold the page. */
    boolean renew(String forSession, String forClient) {
        boolean holder;
        List<Runnable> out;
        synchronized (this) {
            expireLocked();
            holder = session != null && session.equals(forSession) && client.equals(forClient);
            if (holder) leaseEnd = clock.now() + leaseMillis;
            out = drain();
        }
        fire(out);
        return holder;
    }

    /** The holder gives the page back (why "user"). False (and nothing changes) when this client does not hold it. */
    boolean release(String forSession, String forClient) {
        return endHeld(forSession, forClient, "user");
    }

    /** The page was closed under the holder's hands (its input did not finish in time): the hold ends as "reset". False (and nothing changes) when this client does not hold it any more (its lease ended first and was reported then). */
    boolean reset(String forSession, String forClient) {
        return endHeld(forSession, forClient, "reset");
    }

    private boolean endHeld(String forSession, String forClient, String why) {
        boolean holder;
        List<Runnable> out;
        synchronized (this) {
            expireLocked();
            holder = session != null && session.equals(forSession) && client.equals(forClient);
            if (holder) endLocked(why);
            out = drain();
        }
        fire(out);
        return holder;
    }

    /** Whether a phone holds the page or is taking it (agent calls wait at the gate meanwhile): when a waiting connection needs keep-alive bytes. A lapsed hold is ended here, on time. */
    boolean active() {
        boolean active;
        List<Runnable> out;
        synchronized (this) {
            expireLocked();
            active = session != null || pendingClient != null;
            out = drain();
        }
        fire(out);
        return active;
    }

    /** The session is over: its hold goes ("ended") and its waiting calls are answered {@link Turn#ENDED}. */
    void ended(String forSession) {
        List<Runnable> out;
        synchronized (this) {
            for (Waiter waiter : waiters) if (waiter.caller.equals(forSession)) waiter.ended = true;
            expireLocked();
            if (session != null && session.equals(forSession)) endLocked("ended");
            notifyAll();
            out = drain();
        }
        fire(out);
    }

    /** Ends a lapsed hold now (for a timer): tells the listener. */
    void tick() {
        List<Runnable> out;
        synchronized (this) {
            expireLocked();
            out = drain();
        }
        fire(out);
    }

    /** The hold as it stands now (a lapsed one is ended first), or null. */
    Holder holder() {
        Holder holder;
        List<Runnable> out;
        synchronized (this) {
            expireLocked();
            holder = session == null ? null : new Holder(session, client, name, sinceWall, sinceWall + Math.min(leaseEnd - since, maxMillis));
            out = drain();
        }
        fire(out);
        return holder;
    }

    /** Milliseconds until the hold lapses if nothing is heard (at least 0), or -1 when nobody holds the page. */
    synchronized long millisToExpiry() { return millisToExpiryLocked(); }

    // ---------------------------------------------------------------------------------------------------------------- inside

    private long millisToExpiryLocked() {
        if (session == null) return -1;
        return Math.max(0, Math.min(leaseEnd, since + maxMillis) - clock.now());
    }

    private void expireLocked() {
        if (session == null) return;
        long now = clock.now();
        if (now - since >= maxMillis) endLocked("limit");
        else if (now >= leaseEnd) endLocked("lease");
    }

    private void endLocked(String why) {
        events.add(listener.prepareRelease(session, client, why));
        session = client = name = null;
        notifyAll();
    }

    private List<Runnable> drain() {
        if (events.isEmpty()) return java.util.Collections.emptyList();
        List<Runnable> out = new ArrayList<Runnable>(events);
        events.clear();
        return out;
    }

    private void fire(List<Runnable> out) {
        for (Runnable event : out) event.run();
    }
}
