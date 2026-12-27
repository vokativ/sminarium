package com.vokativ.phoneagent.authlab;

import java.util.HashMap;
import java.util.Map;

/**
 * The one task this phone keeps, and every change it can go through. No Android classes: the screens are views over it, and the
 * workstation runs it (tests/TaskRecordCheck.java). It lives once per process (TaskActivity.record), so whichever screen sees an event
 * (a reply, a revocation) applies it here and every other screen reads the result.
 *
 *   NONE                      nothing kept;
 *   PENDING(key, body, pin, since)   a request the device has not answered: sent again with the same key until it answers;
 *   TRACKING(jobId, pin)      the device took it: the job is followed;
 *   CONFLICT(key, body, pin)  the device answered 422 for this key: never sent again, a user decision is needed;
 *   UNKNOWN(key, pin)         the device was revoked while the request was in flight: never sent again, and not an unsent draft,
 *                             because the device may have taken it. The key is kept so that a late valid answer still wins.
 *
 * Every change is one commit through {@link Store}; if the commit fails, the old record stays (a request that was not saved is not sent).
 * The exceptions are the changes that only stop sending (revoked, conflict, accepted): they hold in memory even when the write fails, and
 * the disk may then be stale until the next write.
 */
final class TaskRecord {
    enum State { NONE, PENDING, TRACKING, CONFLICT, UNKNOWN }

    /** Durable storage: {@code commit} replaces everything kept (an empty map clears) and says whether it was written. */
    interface Store {
        String get(String name);
        boolean commit(Map<String, String> values);
    }

    /** What is kept at one moment. */
    static final class Snapshot {
        final State state;
        final String key, body, pin, jobId, finalJson;
        final long since;

        Snapshot(State state, String key, String body, String pin, long since, String jobId, String finalJson) {
            this.state = state; this.key = key; this.body = body; this.pin = pin; this.since = since; this.jobId = jobId; this.finalJson = finalJson;
        }

        Map<String, String> toMap() {
            Map<String, String> values = new HashMap<>();
            if (state == State.NONE) return values;
            values.put("state", state.name());
            if (key != null) values.put("key", key);
            if (body != null) values.put("body", body);
            if (pin != null) values.put("pin", pin);
            if (jobId != null) values.put("job", jobId);
            if (finalJson != null) values.put("final", finalJson);
            values.put("since", Long.toString(since));
            return values;
        }
    }

    private static final Snapshot EMPTY = new Snapshot(State.NONE, null, null, null, 0, null, null);

    private final Store store;
    private Snapshot now;

    TaskRecord(Store store) {
        this.store = store;
        this.now = read(store);
    }

    /** A job id of the device: 16 lowercase hex characters. */
    static boolean validId(String id) {
        if (id == null || id.length() != 16) return false;
        for (int i = 0; i < id.length(); i++) {
            char c = id.charAt(i);
            if (!(c >= '0' && c <= '9') && !(c >= 'a' && c <= 'f')) return false;
        }
        return true;
    }

    private static Snapshot read(Store store) {
        String name = store.get("state");
        if (name == null) return EMPTY;
        State state;
        long since;
        try {
            state = State.valueOf(name);
            since = Long.parseLong(store.get("since"));
        } catch (RuntimeException unreadable) { // a name that is no state, or no number: nothing usable is kept
            return EMPTY;
        }
        Snapshot read = new Snapshot(state, store.get("key"), store.get("body"), store.get("pin"), since, store.get("job"), store.get("final"));
        switch (state) {
            case PENDING: case CONFLICT: return read.key != null && read.body != null && read.pin != null ? read : EMPTY;
            case UNKNOWN: return read.key != null && read.pin != null ? read : EMPTY;
            case TRACKING: return validId(read.jobId) ? read : EMPTY;
            default: return EMPTY;
        }
    }

    synchronized Snapshot get() { return now; }

    private boolean replace(Snapshot next) {
        if (!store.commit(next.toMap())) return false;
        now = next;
        return true;
    }

    /** A new request, kept before anything is sent. Only from nothing; false if it could not be saved (then nothing may be sent). */
    synchronized boolean begin(String key, String body, String pin, long since) {
        if (now.state != State.NONE || key == null || body == null || pin == null) return false;
        return replace(new Snapshot(State.PENDING, key, body, pin, since, null, null));
    }

    /**
     * The device answered 200 or 201 with a job id for this key. Honoured in every state that still holds the key (also after a
     * revocation or a 422: a valid id is the device's own answer). The id is kept in memory even when the write fails, so this
     * process follows the job and never sends again; the disk keeps the old record until a later write goes through (a PENDING
     * record is then answered again with the same id after a restart; an UNKNOWN one says the result is unknown). Returns whether
     * the change is on disk. Another key, or a record that already tracks, is left alone (false).
     */
    synchronized boolean accepted(String key, String jobId) {
        if (key == null || !validId(jobId) || now.state == State.NONE || now.state == State.TRACKING || !key.equals(now.key)) return false;
        Snapshot next = new Snapshot(State.TRACKING, null, null, now.pin, now.since, jobId, null);
        boolean written = store.commit(next.toMap());
        now = next;
        return written;
    }

    /** The device answered 422 for this key: kept, never sent again. */
    synchronized boolean conflict(String key) {
        if (now.state != State.PENDING || key == null || !key.equals(now.key)) return false;
        Snapshot next = new Snapshot(State.CONFLICT, now.key, now.body, now.pin, now.since, null, null);
        if (!store.commit(next.toMap())) { now = next; return false; }
        now = next;
        return true;
    }

    /** The device refused the request for good (400 and the like): dropped, so the words can be changed. */
    synchronized boolean refused(String key) {
        if (now.state != State.PENDING || key == null || !key.equals(now.key)) return false;
        return replace(EMPTY);
    }

    /**
     * The device (this pin, or any when {@code pin} is null) no longer knows this phone. A request in flight may or may not have been
     * taken, so it becomes UNKNOWN: never sent again, the key kept for a late answer. A job being followed stays what it is.
     * Applies in memory even if the write fails: not sending is the safe side. Returns whether the change is on disk (or needed none).
     */
    synchronized boolean revoked(String pin) {
        if (now.state != State.PENDING || (pin != null && !pin.equals(now.pin))) return true;
        Snapshot next = new Snapshot(State.UNKNOWN, now.key, null, now.pin, now.since, null, null);
        boolean written = store.commit(next.toMap());
        now = next;
        return written;
    }

    /** The last answer of the finished job being followed. */
    synchronized boolean finished(String jobId, String json) {
        if (now.state != State.TRACKING || jobId == null || !jobId.equals(now.jobId)) return false;
        return replace(new Snapshot(State.TRACKING, null, null, now.pin, now.since, now.jobId, json));
    }

    /** Whether what is kept belongs to the device with this pin (also true when nothing is kept). */
    synchronized boolean ownedBy(String pin) {
        return now.state == State.NONE || (pin != null && pin.equals(now.pin));
    }

    /** Drops everything kept (the user chose a new task). False if the write failed; then the old record stays. */
    synchronized boolean clear() {
        return replace(EMPTY);
    }
}
