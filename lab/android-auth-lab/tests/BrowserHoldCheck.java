package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BooleanSupplier;

/** BrowserHold on a JVM with a fake clock (tests/test_pba_browser.py runs it): lease, renewal, cap, one holder, waiting calls, keep-alive slices, the listener hearing every end of a hold once (user, lease, limit, ended, reset). Prints PASS/FAIL lines. */
public final class BrowserHoldCheck {
    private static int failures;

    private static void check(String name, boolean ok) {
        System.out.println((ok ? "PASS " : "FAIL ") + name);
        if (!ok) failures++;
    }

    private static final long LEASE = 30_000, CAP = 10 * 60_000L, SLICE = 20_000;
    private static final BooleanSupplier ALIVE = new BooleanSupplier() { @Override public boolean getAsBoolean() { return true; } };

    /** Time moves only when a caller pauses (by the length it asked for) or the test advances it; {@link #onPause} is what the outside world does meanwhile. */
    private static final class FakeClock implements BrowserHold.Clock {
        long now = 1_000, wall = 1_700_000_000_000L;
        long paused;
        Runnable onPause;

        @Override public long now() { return now; }
        @Override public long wall() { return wall + now; }
        @Override public void pause(Object monitor, long millis) {
            paused += millis;
            now += millis;
            if (onPause != null) onPause.run();
        }
    }

    private static final class Log implements BrowserHold.Listener {
        final List<String> rows = new ArrayList<String>();
        @Override public Runnable prepareRelease(final String session, final String client, final String why) {
            return new Runnable() { @Override public void run() { released(session, client, why); } };
        }
        private synchronized void released(String session, String client, String why) { rows.add(session + "/" + client + "/" + why); }
        synchronized String last() { return rows.isEmpty() ? "" : rows.get(rows.size() - 1); }
        synchronized int count() { return rows.size(); }
    }

    private static boolean held(BrowserHold hold) { return hold.holder() != null; }

    public static void main(String[] args) throws Exception {
        leaseAndRenewal();
        cap();
        oneHolder();
        agentCalls();
        keepAlive();
        ended();
        everyEnd();
        reset();
        active();
        threads();
        if (failures > 0) {
            System.out.println("FAILED " + failures);
            System.exit(1);
        }
        System.out.println("ALL PASS");
    }

    private static void leaseAndRenewal() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        check("nobody holds at first", !held(hold) && hold.millisToExpiry() == -1);
        check("a hold is taken on a free page", hold.take("s1", "phoneA", "Ada's phone", 0, ALIVE) == BrowserHold.Took.TOOK);
        BrowserHold.Holder holder = hold.holder();
        check("the holder is named with its start and its lease end (wall clock)", holder != null && holder.client.equals("phoneA") && holder.name.equals("Ada's phone")
            && holder.session.equals("s1") && holder.sinceWall == clock.wall() && holder.expiresWall == clock.wall() + LEASE);
        check("taking again is a renewal, not a second hold", hold.take("s1", "phoneA", "Ada's phone", 0, ALIVE) == BrowserHold.Took.RENEWED);
        clock.now += LEASE - 1;
        check("one millisecond before the lease ends the page is still held", held(hold) && log.count() == 0);
        clock.now += 1;
        check("at the lease's end the hold lapses", !held(hold));
        check("the lapse is reported once, as lease", log.count() == 1 && log.last().equals("s1/phoneA/lease"));
        hold.tick();
        check("a second look reports nothing more", log.count() == 1);

        hold.take("s1", "phoneA", "p", 0, ALIVE);
        clock.now += 20_000;
        check("a frame from the holder renews the lease", hold.renew("s1", "phoneA") && hold.millisToExpiry() == LEASE);
        clock.now += 20_000;
        check("20 s after the renewal (40 s in all) it is still held", held(hold));
        check("another client's frame renews nothing", !hold.renew("s1", "phoneB"));
        check("another session's id renews nothing", !hold.renew("s2", "phoneA"));
        clock.now += 10_000;
        check("the other client's renewal did not stretch the lease", !held(hold) && log.count() == 2 && log.last().equals("s1/phoneA/lease"));
        check("a renewal after the lapse is refused (the holder must hold again)", !hold.renew("s1", "phoneA"));
    }

    private static void cap() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "p", 0, ALIVE);
        long start = clock.now;
        while (clock.now - start < CAP - 10_000) {
            clock.now += 10_000;
            if (!hold.renew("s1", "phoneA")) break;
        }
        check("a phone that keeps renewing keeps the page up to the cap", held(hold) && clock.now - start == CAP - 10_000 && log.count() == 0);
        check("its lease end is cut at the cap", hold.holder().expiresWall == hold.holder().sinceWall + CAP);
        clock.now += 9_999;
        check("renewing 1 ms before the cap still works", hold.renew("s1", "phoneA"));
        clock.now += 1;
        check("at the cap the hold ends whatever the phone does", !hold.renew("s1", "phoneA") && !held(hold));
        check("it is reported as limit", log.count() == 1 && log.last().equals("s1/phoneA/limit"));
        check("holding again starts a new period", hold.take("s1", "phoneA", "p", 0, ALIVE) == BrowserHold.Took.TOOK && held(hold));
    }

    private static void oneHolder() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        check("a second client is refused while the first holds", hold.take("s1", "phoneB", "B", 0, ALIVE) == BrowserHold.Took.OTHER);
        check("the first client is still the holder", hold.holder().client.equals("phoneA"));
        check("a hold on another session is refused too (one page, one holder)", hold.take("s2", "phoneA", "A", 0, ALIVE) == BrowserHold.Took.OTHER);
        check("a release from a client that does not hold changes nothing", !hold.release("s1", "phoneB") && held(hold) && log.count() == 0);
        check("the holder's release ends it as user, reported once", hold.release("s1", "phoneA") && !held(hold) && log.count() == 1 && log.last().equals("s1/phoneA/user"));
        check("releasing again is not an error and reports nothing", !hold.release("s1", "phoneA") && log.count() == 1);
        check("now the second client may take it", hold.take("s1", "phoneB", "B", 0, ALIVE) == BrowserHold.Took.TOOK && hold.holder().name.equals("B"));
        hold.release("s1", "phoneB");
        check("a session that is gone cannot be held", hold.take("s1", "phoneA", "A", 0, new BooleanSupplier() { @Override public boolean getAsBoolean() { return false; } })
            == BrowserHold.Took.GONE && !held(hold));
    }

    private static void agentCalls() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        BrowserHold.Waiter call = hold.enter("s1");
        check("a call goes on at once when nobody holds", hold.awaitTurn(call, SLICE) == BrowserHold.Turn.FREE && clock.paused == 0);
        long before = clock.now;
        check("a hold waits for the call under way and then says the agent is busy", hold.take("s1", "phoneA", "A", 15_000, ALIVE) == BrowserHold.Took.BUSY
            && clock.now - before == 15_000 && !held(hold));
        BrowserHold.Waiter next = hold.enter("s1");
        check("a call that arrives after a call under way is not held back when no hold is asked", hold.poll(next) == BrowserHold.Turn.FREE);
        hold.leave(call);
        check("a hold still waits while one of two calls runs", hold.take("s1", "phoneA", "A", 1_000, ALIVE) == BrowserHold.Took.BUSY);
        hold.leave(next);
        check("with no call left the hold is taken", hold.take("s1", "phoneA", "A", 1_000, ALIVE) == BrowserHold.Took.TOOK);
        BrowserHold.Waiter late = hold.enter("s9");
        check("a call of any session waits while the page is held", hold.poll(late) == BrowserHold.Turn.WAIT);
        long pausedBefore = clock.paused;
        check("a call entering a held gate learns at once that it must wait, without pausing: the host writes its first space then", hold.poll(late) == BrowserHold.Turn.WAIT && clock.paused == pausedBefore);
        hold.release("s1", "phoneA");
        check("and goes on when it is given back", hold.poll(late) == BrowserHold.Turn.FREE);
        check("a call that left is no longer counted: the next hold is taken", hold.take("s1", "phoneA", "A", 0, ALIVE) == BrowserHold.Took.BUSY);
        hold.leave(late);
        hold.leave(late); // leaving twice does not count twice
        check("leaving twice counted once", hold.take("s1", "phoneA", "A", 0, ALIVE) == BrowserHold.Took.TOOK);
    }

    private static void keepAlive() throws Exception {
        final FakeClock clock = new FakeClock();
        Log log = new Log();
        final BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        BrowserHold.Waiter call = hold.enter("s2");
        // The phone renews its lease once in every slice (a frame request).
        clock.onPause = new Runnable() { @Override public void run() { hold.renew("s1", "phoneA"); } };
        List<Long> ticks = new ArrayList<Long>();
        for (int i = 0; i < 4; i++) {
            long start = clock.now;
            BrowserHold.Turn turn = hold.awaitTurn(call, SLICE);
            ticks.add(clock.now - start);
            if (turn != BrowserHold.Turn.WAIT) break;
        }
        check("a waiting call is handed back every 20 s with the page still held (time for a keep-alive byte)", ticks.size() == 4 && ticks.equals(java.util.Arrays.asList(SLICE, SLICE, SLICE, SLICE)) && held(hold));
        clock.onPause = null;
        long start = clock.now;
        BrowserHold.Turn turn = hold.awaitTurn(call, 5 * SLICE);
        check("without a renewal the wait ends where the lease lapses, not at the slice", turn == BrowserHold.Turn.FREE && clock.now - start <= LEASE && clock.now - start > 0);
        check("that end is reported as lease", log.last().equals("s1/phoneA/lease"));
        hold.leave(call);

        // The cap lets a call through even for a phone that renews for ever.
        FakeClock clock2 = new FakeClock();
        Log log2 = new Log();
        final BrowserHold capped = new BrowserHold(clock2, LEASE, CAP, log2);
        capped.take("s1", "phoneA", "A", 0, ALIVE);
        BrowserHold.Waiter waiting = capped.enter("s2");
        clock2.onPause = new Runnable() { @Override public void run() { capped.renew("s1", "phoneA"); } };
        long began = clock2.now;
        int slices = 0;
        BrowserHold.Turn end;
        while ((end = capped.awaitTurn(waiting, SLICE)) == BrowserHold.Turn.WAIT && slices < 100) slices++;
        check("a call that waits through a phone that always renews goes on exactly at the cap, after 29 full slices",
            end == BrowserHold.Turn.FREE && clock2.now - began == CAP && slices == CAP / SLICE - 1);
        check("the cap end is reported as limit", log2.last().equals("s1/phoneA/limit"));
    }

    private static void ended() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        BrowserHold.Waiter own = hold.enter("s1"), other = hold.enter("s2");
        check("both calls wait", hold.poll(own) == BrowserHold.Turn.WAIT && hold.poll(other) == BrowserHold.Turn.WAIT);
        hold.ended("s1");
        check("the end of the held session ends the hold as ended", !held(hold) && log.last().equals("s1/phoneA/ended"));
        check("the session's own waiting call is answered ended", hold.poll(own) == BrowserHold.Turn.ENDED);
        check("another session's call goes on", hold.poll(other) == BrowserHold.Turn.FREE);
        hold.leave(other);

        // A session without a hold ends while its call waits behind another session's hold.
        hold.take("s3", "phoneA", "A", 0, ALIVE);
        BrowserHold.Waiter behind = hold.enter("s4");
        hold.ended("s4");
        check("a waiting call whose own session ends is answered ended; the other hold stays", hold.awaitTurn(behind, SLICE) == BrowserHold.Turn.ENDED && held(hold) && clock.paused == 0);
        hold.ended("s4");
        check("ending a session with no hold and no call is harmless", held(hold) && log.count() == 1);
    }

    private static void everyEnd() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        hold.release("s1", "phoneA");
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        clock.now += LEASE;
        hold.tick();
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        for (int i = 0; i < 100 && held(hold); i++) {
            clock.now += 10_000;
            hold.renew("s1", "phoneA");
        }
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        hold.ended("s1");
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        check("the holder's reset is a hold's end too", hold.reset("s1", "phoneA") && !held(hold));
        check("each way a hold ends (a release call, silence, the cap, the session, a reset) is reported to the listener once, with its own reason",
            log.rows.equals(java.util.Arrays.asList("s1/phoneA/user", "s1/phoneA/lease", "s1/phoneA/limit", "s1/phoneA/ended", "s1/phoneA/reset")));
        hold.tick();
        hold.release("s1", "phoneA");
        hold.ended("s1");
        check("looking again, releasing again and ending again report nothing more", log.count() == 5);
    }

    private static void reset() throws Exception {
        FakeClock clock = new FakeClock();
        Log log = new Log();
        BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        BrowserHold.Waiter waiting = hold.enter("s2");
        check("a call waits behind the hold", hold.poll(waiting) == BrowserHold.Turn.WAIT);
        check("another client's or another session's reset changes nothing", !hold.reset("s1", "phoneB") && !hold.reset("s2", "phoneA") && held(hold) && log.count() == 0);
        check("the holder's reset ends the hold as reset, reported once", hold.reset("s1", "phoneA") && !held(hold) && log.count() == 1 && log.last().equals("s1/phoneA/reset"));
        check("the call that waited goes on", hold.poll(waiting) == BrowserHold.Turn.FREE);
        hold.leave(waiting);
        check("a second reset and a release after it report nothing more", !hold.reset("s1", "phoneA") && !hold.release("s1", "phoneA") && log.count() == 1);
        check("the page is free to hold again", hold.take("s1", "phoneA", "A", 0, ALIVE) == BrowserHold.Took.TOOK);
        clock.now += LEASE;
        check("a reset after the lease lapsed ends nothing: the lapse was the end, reported as lease", !hold.reset("s1", "phoneA") && log.count() == 2 && log.last().equals("s1/phoneA/lease"));
    }

    private static void active() throws Exception {
        final FakeClock clock = new FakeClock();
        Log log = new Log();
        final BrowserHold hold = new BrowserHold(clock, LEASE, CAP, log);
        check("nobody holds the page: not active", !hold.active());
        BrowserHold.Waiter running = hold.enter("s1");
        hold.poll(running);
        final boolean[] during = new boolean[1];
        clock.onPause = new Runnable() { @Override public void run() { during[0] |= hold.active(); } };
        check("a hold that waits for a running call gives up busy", hold.take("s1", "phoneA", "A", 5_000, ALIVE) == BrowserHold.Took.BUSY);
        check("while it waited, the gate was active (new calls queue behind it)", during[0]);
        clock.onPause = null;
        check("when it gave up, the gate is not active", !hold.active());
        hold.leave(running);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        check("a held page is active", hold.active());
        clock.now += LEASE;
        check("a lapsed hold is not active, and its end is reported", !hold.active() && log.count() == 1 && log.last().equals("s1/phoneA/lease"));
    }

    private static void threads() throws Exception {
        // Real clock, real waiting: a waiter blocked at the gate wakes when the page is released, and when its session ends.
        Log log = new Log();
        final BrowserHold hold = new BrowserHold(BrowserHold.REAL, LEASE, CAP, log);
        hold.take("s1", "phoneA", "A", 0, ALIVE);
        final AtomicReference<BrowserHold.Turn> result = new AtomicReference<BrowserHold.Turn>();
        final BrowserHold.Waiter waiter = hold.enter("s2");
        Thread thread = new Thread(new Runnable() {
            @Override public void run() {
                try { result.set(hold.awaitTurn(waiter, 60_000)); } catch (InterruptedException stop) { result.set(null); }
            }
        });
        long started = System.nanoTime();
        thread.start();
        Thread.sleep(200);
        check("the waiter is still waiting while the page is held", thread.isAlive() && result.get() == null);
        hold.release("s1", "phoneA");
        thread.join(5_000);
        check("the waiter wakes at the release, long before its slice", !thread.isAlive() && result.get() == BrowserHold.Turn.FREE && (System.nanoTime() - started) / 1_000_000L < 10_000);
        hold.leave(waiter);

        hold.take("s1", "phoneA", "A", 0, ALIVE);
        final BrowserHold.Waiter own = hold.enter("s1");
        result.set(null);
        Thread ended = new Thread(new Runnable() {
            @Override public void run() {
                try { result.set(hold.awaitTurn(own, 60_000)); } catch (InterruptedException stop) { result.set(null); }
            }
        });
        ended.start();
        Thread.sleep(200);
        hold.ended("s1");
        ended.join(5_000);
        check("a waiter of the ended session wakes and is told ended", !ended.isAlive() && result.get() == BrowserHold.Turn.ENDED && log.last().equals("s1/phoneA/ended"));
        hold.leave(own);

        // A hold waiting for a call keeps new calls out, and takes the page the moment the call is done.
        final BrowserHold busy = new BrowserHold(BrowserHold.REAL, LEASE, CAP, log);
        BrowserHold.Waiter running = busy.enter("s1");
        busy.poll(running);
        final AtomicReference<BrowserHold.Took> took = new AtomicReference<BrowserHold.Took>();
        Thread taker = new Thread(new Runnable() {
            @Override public void run() {
                try { took.set(busy.take("s1", "phoneA", "A", 10_000, ALIVE)); } catch (InterruptedException stop) { took.set(null); }
            }
        });
        taker.start();
        // A call that arrives before the hold has started waiting is let through (and leaves again at once); one that arrives after is kept out.
        BrowserHold.Waiter newcomer = null;
        for (int i = 0; i < 200 && newcomer == null; i++) {
            BrowserHold.Waiter candidate = busy.enter("s1");
            if (busy.poll(candidate) == BrowserHold.Turn.WAIT) newcomer = candidate;
            else { busy.leave(candidate); Thread.sleep(20); }
        }
        boolean kept = newcomer != null;
        check("while a hold waits for a call, a new call is kept out", kept);
        busy.leave(running);
        taker.join(5_000);
        check("the hold is taken as soon as the call is done", !taker.isAlive() && took.get() == BrowserHold.Took.TOOK && busy.holder() != null);
        check("the newcomer waits behind the hold", newcomer != null && busy.poll(newcomer) == BrowserHold.Turn.WAIT);
        if (newcomer != null) busy.leave(newcomer);
    }
}
