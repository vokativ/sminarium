package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.Map;

/**
 * Empty sessions that "New task" made and the user never wrote in (issue #118, R2-23; the consult's condition: abandoned empty sessions must not
 * pile up toward the device's 200-session cap). The session screen discards its own empty session when the user leaves it; this sweep recovers
 * the ones that screen never got to (the app was killed, the phone went to sleep) the next time New task starts. Only a session this phone made
 * empty ({@link AcpRecords#markBlank}) and that the device still shows as unused is deleted: a session that has a turn, a running turn, a waiting
 * question or a queued message is never touched. Plain Java, the workstation runs it with a scripted host.
 */
final class AcpBlank {
    /** An empty session younger than this is left alone: its screen may still be open. */
    static final long SWEEP_AFTER_MILLIS = 120_000;

    interface Host {
        Map<String, Object> snapshot(String backend, String id) throws IOException;

        /** Deletes the session only if the host still finds it empty ({@link AcpLink#deleteIfEmpty}); a Failure 409 not_empty when a message got in first. */
        void deleteIfEmpty(String backend, String id) throws IOException;
    }

    private AcpBlank() { }

    /** True when the snapshot is of a session nobody has used: no finished turn, none running, nothing asked, nothing queued. */
    static boolean unused(Map<String, Object> snapshot) {
        String state = AcpValues.str(snapshot, "state");
        if (!(state.equals("idle") || state.equals("parked") || state.equals("failed"))) return false;
        if (!AcpValues.map(snapshot, "last_turn").isEmpty() || !AcpValues.map(snapshot, "turn").isEmpty()) return false;
        if (!AcpValues.list(snapshot, "send_next").isEmpty()) return false;
        if (AcpValues.bool(AcpValues.map(snapshot, "remote_control"), "used", false)) return false; // a message was written in the Claude app: the conversation is not empty (docs/ACP.md 6.10)
        String attention = AcpValues.str(snapshot, "attention");
        return attention.isEmpty() || "none".equals(attention);
    }

    /** The host's answer to a conditional delete of a session that is not empty any more (409 not_empty): keep the session, drop the blank record. */
    static boolean isNotEmpty(AcpLink.Failure failure) { return failure.status == 409 && "not_empty".equals(failure.code); }

    /** True while the session is still coming up with nothing in it (queued or starting, no turn, nothing queued): not deletable yet, but not used either. */
    static boolean stillStarting(Map<String, Object> snapshot) {
        String state = AcpValues.str(snapshot, "state");
        return (state.equals("queued") || state.equals("starting")) && AcpValues.map(snapshot, "last_turn").isEmpty() && AcpValues.map(snapshot, "turn").isEmpty()
            && AcpValues.list(snapshot, "send_next").isEmpty();
    }

    /**
     * Deletes the empty sessions made before {@code nowMillis - SWEEP_AFTER_MILLIS} that the device still shows unused; forgets a record whose session
     * is gone or has been used. A failed call (no answer, another phone in control) leaves the record for the next sweep. Returns how many were deleted.
     */
    static int sweep(AcpRecords records, long nowMillis, Host host) {
        int deleted = 0;
        for (String key : records.blankMadeBefore(nowMillis - SWEEP_AFTER_MILLIS)) {
            int slash = key.indexOf('/');
            if (slash <= 0) { records.clearBlank(key); continue; }
            String backend = key.substring(0, slash), id = key.substring(slash + 1);
            try {
                Map<String, Object> snapshot = host.snapshot(backend, id);
                if (stillStarting(snapshot)) continue; // kept: the next sweep deletes it once it has started
                if (!unused(snapshot)) { records.clearBlank(key); continue; }
                host.deleteIfEmpty(backend, id); // the host checks again, atomically: a message sent since the snapshot keeps the session
                records.forget(key);
                deleted++;
            } catch (AcpLink.Failure refused) {
                if (refused.status == 404) records.forget(key); // gone already
                else if (isNotEmpty(refused)) records.clearBlank(key); // used since the snapshot: kept, no longer blank
            } catch (IOException noAnswer) {
                // not reachable now: tried again with the next New task
            }
        }
        return deleted;
    }
}
