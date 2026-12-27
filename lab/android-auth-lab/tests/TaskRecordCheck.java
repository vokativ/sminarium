package com.vokativ.phoneagent.authlab;

import java.util.HashMap;
import java.util.Map;

/**
 * The task record of the phone (src/TaskRecord.java) over an in-memory store, run on the workstation with no Android classes: every
 * order in which a reply and a revocation can meet, a terminal 422 that survives a restart, a write that fails, another device, and a
 * reply for another request. Prints PASS or FAIL per check (tests/test_task_record.py reads them) and ALL PASS at the end.
 */
public final class TaskRecordCheck {
    interface Body { void run() throws Exception; }

    static final class MemoryStore implements TaskRecord.Store {
        Map<String, String> kept = new HashMap<>();
        boolean failWrites;

        @Override public String get(String name) { return kept.get(name); }

        @Override public boolean commit(Map<String, String> values) {
            if (failWrites) return false;
            kept = new HashMap<>(values);
            return true;
        }
    }

    static final String PIN = "pinOfDeviceA", OTHER_PIN = "pinOfDeviceB", KEY = "k-0123456789abcdef0123456789abcdef", JOB = "0123456789abcdef";
    static final String BODY = "{\"harness\":\"codex\",\"prompt\":\"hi\",\"timeout\":1800}";

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static TaskRecord pending(MemoryStore store) {
        TaskRecord record = new TaskRecord(store);
        expect(record.begin(KEY, BODY, PIN, 1000L), "begin saved");
        return record;
    }

    public static void main(String[] args) throws Exception {
        check("a success that arrives after the revocation is honoured and the job is tracked", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            expect(record.revoked(PIN), "revoked written");
            TaskRecord.Snapshot unknown = record.get();
            expect(unknown.state == TaskRecord.State.UNKNOWN && KEY.equals(unknown.key) && unknown.body == null, "unknown after revoke, key kept, no draft");
            expect(record.accepted(KEY, JOB), "late id accepted");
            TaskRecord.Snapshot now = record.get();
            expect(now.state == TaskRecord.State.TRACKING && JOB.equals(now.jobId) && PIN.equals(now.pin), "tracking the job of the device");
            expect(new TaskRecord(store).get().state == TaskRecord.State.TRACKING, "and it is what is on disk");
        } });

        check("a revocation before the success: the success still wins, nothing is ever resent in between", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            record.revoked(null);
            TaskRecord again = new TaskRecord(store); // the phone restarted before the reply came
            expect(again.get().state == TaskRecord.State.UNKNOWN, "reloaded as unknown, not as a pending request");
            expect(!again.begin("other-key-0123456789abcdef0123456789", BODY, PIN, 2000L), "a new request cannot replace it");
            expect(again.accepted(KEY, JOB), "the late id is taken after the restart too");
            expect(again.get().state == TaskRecord.State.TRACKING, "tracking");
        } });

        check("a revocation of another device leaves a request alone; the owner's pin changes it", new Body() { @Override public void run() {
            TaskRecord record = pending(new MemoryStore());
            record.revoked(OTHER_PIN);
            expect(record.get().state == TaskRecord.State.PENDING, "still pending");
            record.revoked(PIN);
            expect(record.get().state == TaskRecord.State.UNKNOWN, "unknown");
        } });

        check("422 is persisted and reloaded as a conflict that is never sent again, and a valid id for its key still wins", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            expect(record.conflict(KEY), "conflict saved");
            TaskRecord reloaded = new TaskRecord(store);
            TaskRecord.Snapshot now = reloaded.get();
            expect(now.state == TaskRecord.State.CONFLICT && KEY.equals(now.key) && BODY.equals(now.body) && PIN.equals(now.pin), "conflict reloaded with its key");
            expect(!reloaded.refused(KEY), "a conflict is not dropped by a refusal");
            expect(reloaded.accepted(KEY, JOB) && reloaded.get().state == TaskRecord.State.TRACKING, "a valid id for the key is the device's answer");
        } });

        check("a failed commit: begin saves nothing, accepted is followed in memory only", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord empty = new TaskRecord(store);
            store.failWrites = true;
            expect(!empty.begin(KEY, BODY, PIN, 1L) && empty.get().state == TaskRecord.State.NONE, "nothing saved, so nothing pending (nothing may be sent)");
            store.failWrites = false;
            TaskRecord record = pending(store);
            store.failWrites = true;
            expect(!record.accepted(KEY, JOB), "the swap is not written");
            expect(record.get().state == TaskRecord.State.TRACKING && JOB.equals(record.get().jobId), "but this process follows the job and sends nothing");
            expect("PENDING".equals(store.kept.get("state")), "the disk keeps the pending request, which the device answers again after a restart");
            store.failWrites = false;
            expect(record.finished(JOB, "{}") && "TRACKING".equals(store.kept.get("state")), "the next write puts the job on disk");
            TaskRecord other = pending(new MemoryStore());
            expect(!other.refused("some-other-key-0123456789abcdef0123") && other.get().state == TaskRecord.State.PENDING, "a refusal for another key changes nothing");
        } });

        check("an id that arrives after a revocation is kept even when it cannot be written", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            expect(record.revoked(PIN) && record.get().state == TaskRecord.State.UNKNOWN, "unknown on disk");
            store.failWrites = true;
            expect(!record.accepted(KEY, JOB), "the swap is not written");
            expect(record.get().state == TaskRecord.State.TRACKING && JOB.equals(record.get().jobId), "the id is still followed in this process");
            store.failWrites = false;
            expect(record.finished(JOB, "{}") && JOB.equals(new TaskRecord(store).get().jobId), "and reaches the disk with the next write");
        } });

        check("a revocation that cannot be written still stops sending", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            store.failWrites = true;
            expect(!record.revoked(PIN), "reports the write failed");
            expect(record.get().state == TaskRecord.State.UNKNOWN, "but this process never sends it");
        } });

        check("a record of another device is not owned by this pin, and is not sent or followed for it", new Body() { @Override public void run() {
            TaskRecord record = pending(new MemoryStore());
            expect(record.ownedBy(PIN) && !record.ownedBy(OTHER_PIN) && !record.ownedBy(null), "pending: owner is device A only");
            record.accepted(KEY, JOB);
            expect(record.ownedBy(PIN) && !record.ownedBy(OTHER_PIN), "tracking: the same");
            record.clear();
            expect(record.ownedBy(OTHER_PIN), "nothing kept belongs to everyone");
        } });

        check("an accepted id for another key, an unreadable id, or a record that already tracks is ignored", new Body() { @Override public void run() {
            TaskRecord record = pending(new MemoryStore());
            expect(!record.accepted("some-other-key-0123456789abcdef0123", JOB), "wrong key");
            expect(!record.accepted(KEY, "not-an-id") && !record.accepted(KEY, null), "bad id");
            expect(record.get().state == TaskRecord.State.PENDING, "unchanged");
            record.revoked(PIN);
            expect(!record.accepted("some-other-key-0123456789abcdef0123", JOB) && record.get().state == TaskRecord.State.UNKNOWN, "wrong key after revoke");
            expect(record.accepted(KEY, JOB), "right key");
            expect(!record.accepted(KEY, "fedcba9876543210") && JOB.equals(record.get().jobId), "a second id does not replace the first");
        } });

        check("the last answer of a finished job is kept, and clear drops it all", new Body() { @Override public void run() {
            MemoryStore store = new MemoryStore();
            TaskRecord record = pending(store);
            record.accepted(KEY, JOB);
            expect(record.finished(JOB, "{\"state\":\"exited\"}") && !record.finished("fedcba9876543210", "{}"), "only for its own job");
            expect("{\"state\":\"exited\"}".equals(new TaskRecord(store).get().finalJson), "reloaded");
            expect(record.clear() && new TaskRecord(store).get().state == TaskRecord.State.NONE && store.kept.isEmpty(), "cleared");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
