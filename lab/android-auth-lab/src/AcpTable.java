package com.vokativ.phoneagent.authlab;

import java.util.List;

/**
 * The admission decision of the broker, as one function of one table (D88, docs/ACP.md S3). The table is the broker's set of rows, one row per adapter process tree that may
 * exist; a row is taken before the launch and given back only when its stop is confirmed (or, for a restored record, when the clean-up confirmed): never by a timer, a TTL,
 * a caller's return or a cleared pointer. A row's phase is read from its lifecycle in one step ({@link AcpLifecycle#row()}), so no decision combines two reads of one row.
 *
 * The order of the rules is the contract; the first that holds makes the task wait, and nothing is ever refused:
 * 1. a restored record is not yet cleaned up (start-up): "cleaning up", and after three failed clean-ups the text says to restart the app;
 * 2. a job or sign-in is waiting for the device: "device busy";
 * 3. an idle scan or a probe (background) asks only for an empty table;
 * 4. a background row exists: the task waits for it, which is asked to stop;
 * 5. another adapter has not finished its handshake: one start at a time ("starting");
 * 6. the numbers (device, agent), then the one memory reading, then the Claude login ({@link AcpLimits});
 * 7. otherwise the row is granted.
 * A stuck row (a stop that could not be confirmed after its retries) counts like any row; when it is what binds, the reason is "needs restart".
 */
final class AcpTable {
    /** What a row is, read in one step from its lifecycle. */
    enum Row {
        /** No row: the lifecycle is gone. */
        NONE,
        /** Admitted or launched, the ACP handshake (initialize) not answered yet. */
        STARTING,
        /** Up: initialized, idle or running a turn. */
        LOADED,
        /** A stop is in flight. */
        STOPPING,
        /** A record restored at start-up that may own processes and is not confirmed gone: nothing is admitted until every one is. */
        RESTORED,
        /** A stop could not be confirmed; its targeted retries continue. */
        QUARANTINED,
        /** The retries are spent: it keeps its place until the app restarts. */
        STUCK
    }

    /** What the table needs to know of a row besides its phase. */
    static final class Entry {
        final Row row;
        final String harness;
        /** An idle scan or a probe: no session of the user's. */
        final boolean background;
        /** A restored record whose clean-ups have failed this many times. */
        final int failures;
        /** The startup claim: admitted or launched and not yet through initialize, also while it is being stopped (a launch that is cancelled still loads memory until it is confirmed gone). */
        final boolean startup;

        Entry(Row row, String harness, boolean background, int failures, boolean startup) {
            this.row = row; this.harness = harness; this.background = background; this.failures = failures; this.startup = startup;
        }

        Entry(Row row, String harness, boolean background, int failures) { this(row, harness, background, failures, row == Row.STARTING); }
    }

    /** What a caller asks for. background: a probe or the idle scan (only into an empty table). */
    static final class Request {
        final String harness;
        final boolean background;

        Request(String harness, boolean background) { this.harness = harness; this.background = background; }
    }

    /** The reasons that are not about the numbers. */
    static final String CLEANING_UP = "cleaning_up", NEEDS_RESTART = "needs_restart", DEVICE_BUSY = "device_busy", STARTING = "starting";
    /** The failed clean-ups after which the text says to restart the app. */
    static final int RESTART_HINT_AFTER = 3;

    /** The outcome: reason null = granted. stopBackground: the rows to ask to stop are the background ones. */
    static final class Decision {
        final String reason;
        final boolean stopBackground, stopOneIdle;

        Decision(String reason, boolean stopBackground, boolean stopOneIdle) { this.reason = reason; this.stopBackground = stopBackground; this.stopOneIdle = stopOneIdle; }

        boolean granted() { return reason == null; }
    }

    private AcpTable() { }

    /**
     * @param rows the table now, one read per row
     * @param exclusiveWaiting a job or sign-in has asked for the device and is waiting for it
     * @param max the number of tasks at once in force
     * @param env the readings (login expiry, the per-agent most) and the memory reading, taken once and only when the decision reaches the floor
     */
    static Decision decide(List<Entry> rows, Request request, boolean exclusiveWaiting, int max, AcpLimits.Reading free, long loginExpiresAt, long now, AcpLimits.Environment env) {
        int failures = 0, total = 0, ofHarness = 0;
        boolean restored = false, background = false, starting = false, stuck = false;
        int loadedRows = 0, loadedOfHarness = 0, stuckRows = 0, stuckOfHarness = 0, leaving = 0, leavingOfHarness = 0;
        for (Entry e : rows) {
            if (e.row == Row.NONE) continue;
            total++;
            if (e.harness != null && e.harness.equals(request.harness)) ofHarness++;
            if (e.row == Row.RESTORED) { restored = true; failures = Math.max(failures, e.failures); }
            if (e.background) background = true;
            if (e.startup) starting = true;
            boolean mine = e.harness != null && e.harness.equals(request.harness);
            if (e.row == Row.STUCK) { stuck = true; stuckRows++; if (mine) stuckOfHarness++; }
            if (e.row == Row.STOPPING || e.row == Row.QUARANTINED) { leaving++; if (mine) leavingOfHarness++; } // may be gone soon: not a reason to restart
            if (e.row == Row.LOADED && !e.background) { loadedRows++; if (e.harness != null && e.harness.equals(request.harness)) loadedOfHarness++; }
        }
        if (restored) return new Decision(failures >= RESTART_HINT_AFTER ? NEEDS_RESTART : CLEANING_UP, false, false);
        if (exclusiveWaiting) return new Decision(DEVICE_BUSY, false, false);
        if (request.background) { // an empty table is necessary, not sufficient: the memory floor holds a background adapter too
            if (total > 0) return new Decision(AcpLimits.DEVICE_FULL, false, false);
            if (env != null) { long kb = free.kb(); if (kb < 0 || kb < AcpLimits.FLOOR_KB) return new Decision(AcpLimits.LOW_MEMORY, false, false); }
            return new Decision(null, false, false);
        }
        if (background) return new Decision(STARTING, true, false);
        if (starting) return new Decision(STARTING, false, false);
        if (env == null) { // no limits (tests, Linux): the number is the broker's own, memory and login are not read
            return total < max ? new Decision(null, false, false) : new Decision(AcpLimits.DEVICE_FULL, false, true);
        }
        String reason = AcpLimits.waitReason(new AcpLimits.Ask(request.harness, total, ofHarness, free, loginExpiresAt, now, env.agentMax(request.harness)), max);
        if (reason == null) return new Decision(null, false, false);
        // Restart only when the limit that binds is held by stuck rows and nothing could free a place by itself: no loaded row to park, no stop in flight, for that limit.
        if ((AcpLimits.DEVICE_FULL.equals(reason) && (stuckRows >= max || stuckRows > 0 && loadedRows == 0 && leaving == 0)) || (AcpLimits.AGENT_FULL.equals(reason) && stuckOfHarness > 0 && loadedOfHarness == 0 && leavingOfHarness == 0)) reason = NEEDS_RESTART;
        return new Decision(reason, false, AcpLimits.DEVICE_FULL.equals(reason) || AcpLimits.AGENT_FULL.equals(reason));
    }
}
