package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Random;

/**
 * Follows one session's events (docs/ACP.md section 5) for as long as a screen is in front: the one owner of that stream's reconnecting.
 * It long-polls {@code events?after=<cursor>&wait=25}, hands the events to a {@link Sink} in strict seq order, and keeps the cursor across
 * every failure, so a retry can only return what is still missing and a repeated delivery is dropped.
 *
 * The rules, each from the contract:
 *  - an answer with no events is "the host is alive and idle", not a failure;
 *  - {@code gap: true}, a hole in the numbers, or {@code 400 bad_cursor} means the events the phone missed are gone (trimmed, or the session
 *    was made again): the compacted transcript is fetched, the view is rebuilt from it ({@code reset} in the sink) and following continues
 *    from the transcript's head. A cursor of -1 at the start means the same: nothing is known, load the transcript;
 *  - a failed request waits 1, 2, 4, 8, 15 then 30 seconds (about 20 % jitter, at least the host's {@code retry_after}) and asks again with
 *    the same cursor, never giving up while it runs; {@link #wake} (the network changed, "Try now") ends the wait at once;
 *  - 404 (the session is gone) and a 403 (this phone was unpaired) end the loop for good, with a status the screen shows.
 * It stops when told to ({@link #stop}); the poll in flight finishes by itself and its answer is dropped.
 */
final class AcpFollower {
    enum Phase { LIVE, RECONNECTING, GONE, UNPAIRED }

    /** The connection of the stream as the screen shows it. */
    static final class Status {
        final Phase phase;
        final int failures;
        final long retryInMillis;
        final String message;

        Status(Phase phase, int failures, long retryInMillis, String message) { this.phase = phase; this.failures = failures; this.retryInMillis = retryInMillis; this.message = message; }
    }

    interface Sink {
        /**
         * Events in seq order. With {@code reset} the screen starts its view over from them (they are the newest page of the transcript,
         * {@code page.more} says older ones exist). {@code page} carries head, state and epoch of the answer. Called on the follower's thread.
         */
        void onEvents(List<Map<String, Object>> events, boolean reset, AcpLink.Page page);

        void onStatus(Status status);
    }

    static final long[] BACKOFF_MILLIS = {1000, 2000, 4000, 8000, 15_000, 30_000};
    static final long MIN_POLL_MILLIS = 250;

    private final AcpLink link;
    private final String sessionId;
    private final Sink sink;
    private final Random random;
    private final long[] backoff;
    private final int waitSeconds;
    private final Object lock = new Object();
    private volatile boolean stopped;
    private boolean wakeRequested; // guarded by lock
    private long cursor;
    /** Events asked for per call: the host's own maximum (docs/ACP.md 5.1: default 200, max 1000); it clamps, and a full page is followed by the next call at once. */
    static final int PAGE_EVENTS = 1000;
    private boolean resync;
    private int failures;
    private Thread thread;
    private Phase phase = null;

    /** {@code cursor}: the seq of the last event the screen has, or -1 to start from the transcript. */
    AcpFollower(AcpLink link, String sessionId, long cursor, Random random, long[] backoffMillis, int waitSeconds, Sink sink) {
        this.link = link; this.sessionId = sessionId; this.cursor = cursor; this.random = random; this.backoff = backoffMillis.clone(); this.waitSeconds = waitSeconds; this.sink = sink;
        this.resync = cursor < 0;
    }

    AcpFollower(AcpLink link, String sessionId, long cursor, Sink sink) { this(link, sessionId, cursor, new Random(), BACKOFF_MILLIS, AcpLink.WAIT_MAX_SECONDS, sink); }

    synchronized void start() {
        if (thread != null) return;
        thread = new Thread(new Runnable() { @Override public void run() { loop(); } }, "acp-follow-" + sessionId);
        thread.setDaemon(true);
        thread.start();
    }

    void stop() {
        stopped = true;
        synchronized (lock) { lock.notifyAll(); }
    }

    /** Ends a backoff wait now: the network changed or the user asked to try again. */
    void wake() {
        synchronized (lock) { wakeRequested = true; lock.notifyAll(); }
    }

    synchronized long cursor() { return cursor; }

    private synchronized void setCursor(long value) { cursor = value; }

    private void loop() {
        while (!stopped) {
            try {
                if (resync) {
                    transcript();
                    continue;
                }
                long started = System.nanoTime();
                AcpLink.Page page = link.events(sessionId, cursor(), waitSeconds, PAGE_EVENTS);
                if (stopped) return;
                succeeded();
                if (page.gap) { resync = true; continue; }
                List<Map<String, Object>> fresh = new ArrayList<>();
                long at = cursor();
                for (Map<String, Object> event : page.events) {
                    long seq = AcpValues.lng(event, "seq", 0);
                    if (seq <= at) continue; // delivered before: a repeat after a lost answer
                    if (seq != at + 1) { resync = true; break; } // a hole: the host trimmed between two polls
                    fresh.add(event);
                    at = seq;
                }
                if (resync) continue;
                setCursor(at);
                sink.onEvents(fresh, false, page);
                if (fresh.isEmpty() && (System.nanoTime() - started) / 1_000_000 < MIN_POLL_MILLIS) pause(MIN_POLL_MILLIS); // a host that answers at once with nothing
            } catch (PhoneLink.NotPairedException unpaired) {
                report(new Status(Phase.UNPAIRED, failures, 0, unpaired.getMessage()));
                return;
            } catch (AcpLink.Failure refused) {
                if (stopped) return;
                if (refused.status == 404) { report(new Status(Phase.GONE, failures, 0, refused.getMessage())); return; }
                if ("bad_cursor".equals(refused.code)) { resync = true; continue; }
                failed(refused, refused.retryAfter);
            } catch (IOException noAnswer) {
                if (stopped) return;
                failed(noAnswer, 0);
            } catch (RuntimeException broken) {
                if (stopped) return;
                failed(new IOException(broken), 0); // a frame this app did not expect must not end the loop for good
            }
        }
    }

    private void transcript() throws IOException {
        AcpLink.Page page = link.transcript(sessionId, 0, 0);
        if (stopped) return;
        succeeded();
        setCursor(page.head);
        resync = false;
        sink.onEvents(page.events, true, page);
    }

    private void succeeded() {
        if (failures > 0 || phase != Phase.LIVE) { failures = 0; report(new Status(Phase.LIVE, 0, 0, "")); }
    }

    private void failed(IOException error, double retryAfterSeconds) {
        failures++;
        long base = backoff[Math.min(failures - 1, backoff.length - 1)];
        long delay = Math.round(base * (1.0 + (random.nextDouble() * 0.4 - 0.2)));
        if (retryAfterSeconds > 0) delay = Math.max(delay, (long) (Math.min(retryAfterSeconds, 60) * 1000));
        report(new Status(Phase.RECONNECTING, failures, delay, error.getMessage() == null ? "" : error.getMessage()));
        pause(delay);
    }

    private void report(Status status) {
        if (stopped) return;
        phase = status.phase;
        sink.onStatus(status);
    }

    /** Waits up to {@code millis}, less if woken or stopped. */
    private void pause(long millis) {
        long until = System.nanoTime() + millis * 1_000_000L;
        synchronized (lock) {
            while (!stopped && !wakeRequested) {
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) break;
                try { lock.wait(left); } catch (InterruptedException interrupted) { stopped = true; Thread.currentThread().interrupt(); return; }
            }
            wakeRequested = false;
        }
    }
}
