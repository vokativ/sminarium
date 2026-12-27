package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The board of the client (src/AcpBoard.java, docs/ACP.md section 8) on the workstation: the group and reason of a session for every row of
 * the rule table, which rows are unseen and what time they show, the order inside a group, the relative time, and the row of the one-shot
 * task (the old job path, src/TaskRecord.java) for each of its states. Prints PASS or FAIL per check (tests/test_acp_board.py reads them),
 * ALL PASS at the end. Only behaviour: no wording is looked at.
 */
public final class AcpBoardCheck extends AcpKit {
    static final String UNTITLED = "(untitled)";

    static Map<String, Object> session(String state, String attention, Map<String, Object> lastTurn) {
        Map<String, Object> s = o("id", "s1", "harness", "omp", "title", "T", "state", state, "attention", attention, "head", 10L, "created", 1000.0, "updated", 2000.0);
        if (lastTurn != null) s.put("last_turn", lastTurn);
        return s;
    }

    static Map<String, Object> last(String stop) { return o("seq", 9L, "stop_reason", stop, "started", 1500.0, "ended", 1600.0); }

    /** Last on screen after the last turn ended (it ended at 1600 s on the host's clock). */
    static AcpRecords.Local viewed() { return new AcpRecords.Local(10, 0, 1_650_000L); }

    static AcpBoard.Row row(Map<String, Object> session, AcpRecords.Local local) { return AcpBoard.row("app", session, local, UNTITLED); }

    static void group(Map<String, Object> session, AcpBoard.Group group, AcpBoard.Reason reason) {
        AcpBoard.Row row = row(session, null);
        eq(group, row.group, "group of " + session);
        eq(group, AcpBoard.group(session), "group() of " + session);
        eq(reason, row.reason, "reason of " + session);
    }

    static AcpBoard.Row made(String id, String state, double created, double updated, String stop) {
        Map<String, Object> s = session(state, "none", stop == null ? null : last(stop));
        s.put("id", id);
        s.put("created", created);
        s.put("updated", updated);
        return row(s, viewed());
    }

    static List<String> ids(List<AcpBoard.Row> rows) {
        List<String> out = new ArrayList<>();
        for (AcpBoard.Row row : rows) out.add(row.id);
        return out;
    }

    /** The row of a one-shot task kept as the phone keeps it: begin, accepted, finished. */
    static TaskRecord tracking(String finalJson) {
        TaskRecord record = new TaskRecord(new MemoryTaskStore());
        record.begin("k-0123456789abcdef0123456789abcdef", "{\"harness\":\"codex\",\"prompt\":\"hi\"}", "pin", 5_000_000L);
        record.accepted("k-0123456789abcdef0123456789abcdef", "0123456789abcdef");
        if (finalJson != null) record.finished("0123456789abcdef", finalJson);
        return record;
    }

    static AcpBoard.Row legacy(String finalJson) { return AcpBoard.legacyRow(tracking(finalJson).get(), UNTITLED); }

    public static void main(String[] args) {
        check("needing the user: a permission or a question pending, a request waiting, a sign-in", () -> {
            group(session("requires_action", "permission", null), AcpBoard.Group.NEEDS_YOU, AcpBoard.Reason.PERMISSION);
            group(session("requires_action", "elicitation", null), AcpBoard.Group.NEEDS_YOU, AcpBoard.Reason.QUESTION);
            group(session("running", "permission", null), AcpBoard.Group.NEEDS_YOU, AcpBoard.Reason.PERMISSION);
            group(session("requires_action", "none", null), AcpBoard.Group.NEEDS_YOU, AcpBoard.Reason.PERMISSION);
            Map<String, Object> auth = session("failed", "none", null);
            auth.put("error", o("code", "auth_required", "message", "sign in"));
            group(auth, AcpBoard.Group.NEEDS_YOU, AcpBoard.Reason.SIGN_IN);
        });

        check("failed with any other code did not finish", () -> {
            Map<String, Object> failed = session("failed", "none", last("end_turn"));
            failed.put("error", o("code", "adapter_start_failed", "message", "could not start"));
            group(failed, AcpBoard.Group.DIDNT_FINISH, AcpBoard.Reason.FAILED);
            eq("could not start", row(failed, null).detail, "the host's message is kept as data");
            group(session("failed", "none", null), AcpBoard.Group.DIDNT_FINISH, AcpBoard.Reason.FAILED);
        });

        check("prompts the host holds for after the running turn are counted on the row and move it nowhere", () -> {
            Map<String, Object> running = session("running", "none", null);
            eq(0, row(running, null).waiting, "none waiting");
            running.put("send_next", list(o("request_id", "p2", "seq", 4L, "since", 1.0), o("request_id", "p3", "seq", 5L, "since", 2.0)));
            eq(2, row(running, null).waiting, "two waiting");
            group(running, AcpBoard.Group.WORKING, AcpBoard.Reason.RUNNING);
        });
        check("queued, starting and running are the device's: working", () -> {
            group(session("queued", "none", null), AcpBoard.Group.WORKING, AcpBoard.Reason.IN_LINE);
            group(session("starting", "none", null), AcpBoard.Group.WORKING, AcpBoard.Reason.STARTING);
            group(session("running", "none", null), AcpBoard.Group.WORKING, AcpBoard.Reason.RUNNING);
            group(session("running", "none", last("end_turn")), AcpBoard.Group.WORKING, AcpBoard.Reason.RUNNING);
            eq(false, row(session("queued", "none", null), null).running, "queued is waiting, not running");
            eq(true, row(session("starting", "none", null), null).running, "starting counts as running");
            eq(true, row(session("running", "none", null), null).running, "running");
        });

        check("idle or parked after end_turn is done, and with no turn yet it is done and empty", () -> {
            group(session("idle", "none", last("end_turn")), AcpBoard.Group.DONE, AcpBoard.Reason.FINISHED);
            group(session("parked", "none", last("end_turn")), AcpBoard.Group.DONE, AcpBoard.Reason.FINISHED);
            group(session("idle", "none", null), AcpBoard.Group.DONE, AcpBoard.Reason.EMPTY);
            group(session("parked", "none", null), AcpBoard.Group.DONE, AcpBoard.Reason.EMPTY);
            group(session("parked", "none", new java.util.LinkedHashMap<String, Object>()), AcpBoard.Group.DONE, AcpBoard.Reason.EMPTY);
        });

        check("every stop reason other than end_turn did not finish, with its own reason", () -> {
            Object[][] cases = {{"cancelled", AcpBoard.Reason.STOPPED}, {"refusal", AcpBoard.Reason.REFUSED}, {"max_tokens", AcpBoard.Reason.OUT_OF_ROOM},
                {"max_turn_requests", AcpBoard.Reason.TOO_MANY_STEPS}, {"host_restarted", AcpBoard.Reason.DEVICE_RESTARTED}, {"adapter_exited", AcpBoard.Reason.AGENT_QUIT},
                {"adapter_stalled", AcpBoard.Reason.AGENT_STUCK}, {"error", AcpBoard.Reason.ERROR_ENDED}, {"something_new", AcpBoard.Reason.ERROR_ENDED}, {"", AcpBoard.Reason.ERROR_ENDED}};
            for (Object[] one : cases) {
                group(session("idle", "none", last((String) one[0])), AcpBoard.Group.DIDNT_FINISH, (AcpBoard.Reason) one[1]);
                group(session("parked", "none", last((String) one[0])), AcpBoard.Group.DIDNT_FINISH, (AcpBoard.Reason) one[1]);
            }
        });

        check("unseen only for a finished session whose turn ended after this phone last had it on screen", () -> {
            Map<String, Object> done = session("idle", "none", last("end_turn"));
            expect(row(done, null).unseen, "never opened");
            expect(row(done, new AcpRecords.Local(0, 0, 0)).unseen, "a record that was never on screen");
            expect(row(done, new AcpRecords.Local(10, 0, 1_550_000L)).unseen, "on screen at 1550 s, the turn ended at 1600 s");
            expect(!row(done, viewed()).unseen, "on screen at 1650 s, after the end");
            expect(!row(done, new AcpRecords.Local(3, 0, 1_600_000L)).unseen, "on screen at the very second it ended counts as seen");
            expect(!AcpBoard.row("app", done, new AcpRecords.Local(10, 0, 1_595_000L), UNTITLED, 10.0).unseen, "a host clock 10 s ahead: the phone's 1595 s is 1605 s there, after the end");
            expect(row(session("idle", "none", last("cancelled")), null).unseen, "a session that did not finish is also an unseen result");
            expect(!row(session("running", "none", null), null).unseen, "working is not a result");
            expect(!row(session("requires_action", "permission", null), null).unseen, "needing you is not a result");
            expect(!row(session("idle", "none", null), null).unseen, "an empty session has no result");
            expect(!row(session("failed", "none", null), null).unseen, "a failure with no turn has no result");
        });

        check("the row's time: since the result finished when unseen, otherwise since the newest of turn, last turn and creation", () -> {
            Map<String, Object> done = session("idle", "none", last("end_turn"));
            eq(1600.0, row(done, null).sinceSeconds, "unseen: the last turn's end");
            eq(1500.0, row(done, viewed()).sinceSeconds, "seen: the last turn's start");
            Map<String, Object> older = session("idle", "none", last("end_turn"));
            older.put("created", 1800.0);
            eq(1800.0, row(older, viewed()).sinceSeconds, "created is newer than the last turn");
            Map<String, Object> running = session("running", "none", last("end_turn"));
            running.put("turn", o("seq", 12L, "started", 1900.0));
            eq(1900.0, row(running, null).sinceSeconds, "a running turn's start");
            eq(1000.0, row(session("queued", "none", null), null).sinceSeconds, "no turn at all: created");
            eq(1700.0, row(done, new AcpRecords.Local(10, 1_700_000L, 1_650_000L)).sinceSeconds, "the user's own action after the turn started");
            eq(1710.0, AcpBoard.row("app", done, new AcpRecords.Local(10, 1_700_000L, 1_650_000L), UNTITLED, 10.0).sinceSeconds, "an action time is the phone's, moved onto the host's clock");
            Map<String, Object> noEnd = session("idle", "none", o("stop_reason", "end_turn", "started", 1500.0));
            eq(1500.0, row(noEnd, null).sinceSeconds, "unseen but no end time: falls back to the start");
        });

        check("a row carries key, id, harness, title (the placeholder when blank), state and times", () -> {
            AcpBoard.Row row = row(session("idle", "none", last("end_turn")), null);
            eq("app/s1", row.key, "key");
            eq("s1", row.id, "id");
            eq("app", row.backend, "backend");
            eq("omp", row.harness, "harness");
            eq("T", row.title, "title");
            eq("idle", row.state, "state");
            eq(2000.0, row.updated, "updated");
            eq(1000.0, row.created, "created");
            expect(!row.legacy, "not a one-shot task");
            Map<String, Object> blank = session("idle", "none", null);
            blank.put("title", "   ");
            eq(UNTITLED, row(blank, null).title, "a blank title");
            blank.remove("title");
            eq(UNTITLED, row(blank, null).title, "a missing title");
            eq("vm/s1", AcpBoard.row("vm", session("idle", "none", null), null, UNTITLED).key, "the backend is part of the key");
        });

        check("Needs you: the one waiting longest (oldest updated) first", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(made("c", "requires_action", 1, 30, null));
            rows.add(made("a", "requires_action", 1, 10, null));
            rows.add(made("b", "requires_action", 1, 20, null));
            rows.add(made("w", "running", 1, 5, null));
            List<AcpBoard.Row> shown = AcpBoard.inGroup(rows, AcpBoard.Group.NEEDS_YOU);
            eq(java.util.Arrays.asList("a", "b", "c"), ids(shown), "order");
        });

        check("Working: running before waiting, then the oldest created first", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(made("q-old", "queued", 10, 99, null));
            rows.add(made("r-new", "running", 50, 1, null));
            rows.add(made("s-mid", "starting", 40, 2, null));
            rows.add(made("q-new", "queued", 20, 98, null));
            rows.add(made("r-old", "running", 30, 3, null));
            eq(java.util.Arrays.asList("r-old", "s-mid", "r-new", "q-old", "q-new"), ids(AcpBoard.inGroup(rows, AcpBoard.Group.WORKING)), "order");
        });

        check("the finished groups: newest updated first", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(made("d1", "idle", 1, 10, "end_turn"));
            rows.add(made("d3", "parked", 1, 30, "end_turn"));
            rows.add(made("d2", "idle", 1, 20, "end_turn"));
            rows.add(made("x1", "idle", 1, 15, "cancelled"));
            rows.add(made("x2", "idle", 1, 25, "refusal"));
            eq(java.util.Arrays.asList("d3", "d2", "d1"), ids(AcpBoard.inGroup(rows, AcpBoard.Group.DONE)), "done");
            eq(java.util.Arrays.asList("x2", "x1"), ids(AcpBoard.inGroup(rows, AcpBoard.Group.DIDNT_FINISH)), "didn't finish");
            eq(0, AcpBoard.inGroup(rows, AcpBoard.Group.NEEDS_YOU).size(), "an empty group");
            int[] counts = AcpBoard.counts(rows);
            eq(4, counts.length, "one count per group");
            eq(0, counts[AcpBoard.Group.NEEDS_YOU.ordinal()], "needs you");
            eq(0, counts[AcpBoard.Group.WORKING.ordinal()], "working");
            eq(2, counts[AcpBoard.Group.DIDNT_FINISH.ordinal()], "didn't finish");
            eq(3, counts[AcpBoard.Group.DONE.ordinal()], "done");
        });

        check("relative time: now under a minute, then minutes, hours, days and weeks, a negative as now", () -> {
            Object[][] cases = {{0.0, "now"}, {59.0, "now"}, {59.9, "now"}, {60.0, "1m"}, {119.0, "1m"}, {120.0, "2m"}, {3599.0, "59m"}, {3600.0, "1h"}, {7199.0, "1h"},
                {23.0 * 3600, "23h"}, {86399.0, "23h"}, {86400.0, "1d"}, {6.0 * 86400, "6d"}, {7.0 * 86400 - 1, "6d"}, {7.0 * 86400, "1w"}, {20.0 * 86400, "2w"},
                {-1.0, "now"}, {-100000.0, "now"}};
            for (Object[] one : cases) eq(one[1], AcpBoard.relative((Double) one[0]), "relative(" + one[0] + ")");
        });

        check("skew is the host's clock minus the phone's, and a row's age uses it (a one-shot task's own time does not)", () -> {
            eq(0.0, AcpBoard.skewSeconds(0, 1_790_000_000_000L), "the host said no time");
            eq(5.0, AcpBoard.skewSeconds(1_790_000_005.0, 1_790_000_000_000L), "the host is 5 s ahead");
            eq(-3.5, AcpBoard.skewSeconds(1_789_999_996.5, 1_790_000_000_000L), "the host is behind");
            AcpBoard.Row row = row(session("idle", "none", last("end_turn")), viewed()); // since = 1500
            eq(100.0, AcpBoard.ageSeconds(row, 1_600_000L, 0), "no skew");
            eq(110.0, AcpBoard.ageSeconds(row, 1_600_000L, 10), "the host's clock is 10 s ahead of the phone's");
            AcpBoard.Row task = legacy(null);
            expect(task.legacy, "a one-shot task");
            eq(5_000.0, task.sinceSeconds, "its time is the phone's own");
            eq(30.0, AcpBoard.ageSeconds(task, 5_030_000L, 999), "skew does not apply to it");
        });

        check("one-shot task: not sent, unknown (revoked) and in conflict need the user", () -> {
            TaskRecord pending = new TaskRecord(new MemoryTaskStore());
            pending.begin("k-0123456789abcdef0123456789abcdef", "{\"harness\":\"codex\"}", "pin", 7_000L);
            AcpBoard.Row row = AcpBoard.legacyRow(pending.get(), UNTITLED);
            eq(AcpBoard.Group.NEEDS_YOU, row.group, "pending group");
            eq(AcpBoard.Reason.NOT_SENT, row.reason, "pending reason");
            eq("task/pending", row.key, "key before there is an id");
            eq("task", row.backend, "backend");
            expect(row.legacy && !row.unseen && !row.running, "legacy, not unseen, not running");
            eq(7.0, row.sinceSeconds, "since in seconds");
            eq(UNTITLED, row.title, "the placeholder title");
            TaskRecord unknown = new TaskRecord(new MemoryTaskStore());
            unknown.begin("k-0123456789abcdef0123456789abcdef", "{}", "pin", 7_000L);
            unknown.revoked("pin");
            AcpBoard.Row revoked = AcpBoard.legacyRow(unknown.get(), UNTITLED);
            eq(AcpBoard.Group.NEEDS_YOU, revoked.group, "revoked group");
            eq(AcpBoard.Reason.UNKNOWN_TASK, revoked.reason, "revoked reason");
            TaskRecord conflict = new TaskRecord(new MemoryTaskStore());
            conflict.begin("k-0123456789abcdef0123456789abcdef", "{}", "pin", 7_000L);
            conflict.conflict("k-0123456789abcdef0123456789abcdef");
            AcpBoard.Row clash = AcpBoard.legacyRow(conflict.get(), UNTITLED);
            eq(AcpBoard.Group.NEEDS_YOU, clash.group, "conflict group");
            eq(AcpBoard.Reason.UNKNOWN_TASK, clash.reason, "conflict reason");
            eq(null, AcpBoard.legacyRow(new TaskRecord(new MemoryTaskStore()).get(), UNTITLED), "no task: no row");
            eq(null, AcpBoard.legacyRow(null, UNTITLED), "null: no row");
        });

        check("one-shot task being followed: running or in line, with the job's harness once known", () -> {
            AcpBoard.Row following = legacy(null);
            eq(AcpBoard.Group.WORKING, following.group, "tracking, nothing known yet");
            eq(AcpBoard.Reason.RUNNING, following.reason, "reason");
            eq("task/0123456789abcdef", following.key, "key from the job id");
            eq("0123456789abcdef", following.id, "id");
            expect(following.running, "running");
            AcpBoard.Row queued = legacy("{\"state\":\"queued\",\"harness\":\"codex\"}");
            eq(AcpBoard.Group.WORKING, queued.group, "queued group");
            eq(AcpBoard.Reason.IN_LINE, queued.reason, "queued reason");
            eq("codex", queued.harness, "harness");
            expect(!queued.running, "waiting is not running");
            AcpBoard.Row running = legacy("{\"state\":\"running\",\"harness\":\"codex\"}");
            eq(AcpBoard.Reason.RUNNING, running.reason, "running");
            AcpBoard.Row damaged = legacy("{not json");
            eq(AcpBoard.Group.WORKING, damaged.group, "a damaged last answer counts as unknown progress");
        });

        check("one-shot task finished: exit 0 is done; exit 1, timed out and failed did not finish; cancelled is its own", () -> {
            AcpBoard.Row done = legacy("{\"state\":\"exited\",\"exit\":0,\"timed_out\":false,\"harness\":\"codex\"}");
            eq(AcpBoard.Group.DONE, done.group, "exit 0 group");
            eq(AcpBoard.Reason.FINISHED, done.reason, "exit 0 reason");
            eq("done", done.state, "exit 0 state");
            expect(!done.running, "not running");
            AcpBoard.Row bad = legacy("{\"state\":\"exited\",\"exit\":1,\"timed_out\":false}");
            eq(AcpBoard.Group.DIDNT_FINISH, bad.group, "exit 1 group");
            eq(AcpBoard.Reason.ONE_SHOT_FAILED, bad.reason, "exit 1 reason");
            eq("failed", bad.state, "exit 1 state");
            AcpBoard.Row timedOut = legacy("{\"state\":\"exited\",\"exit\":0,\"timed_out\":true}");
            eq(AcpBoard.Group.DIDNT_FINISH, timedOut.group, "timed out group");
            eq(AcpBoard.Reason.ONE_SHOT_FAILED, timedOut.reason, "timed out reason");
            AcpBoard.Row noExit = legacy("{\"state\":\"exited\"}");
            eq(AcpBoard.Reason.ONE_SHOT_FAILED, noExit.reason, "exited with no exit code is not a success");
            AcpBoard.Row failed = legacy("{\"state\":\"failed\"}");
            eq(AcpBoard.Group.DIDNT_FINISH, failed.group, "failed group");
            eq(AcpBoard.Reason.ONE_SHOT_FAILED, failed.reason, "failed reason");
            AcpBoard.Row cancelled = legacy("{\"state\":\"cancelled\"}");
            eq(AcpBoard.Group.DIDNT_FINISH, cancelled.group, "cancelled group");
            eq(AcpBoard.Reason.ONE_SHOT_CANCELLED, cancelled.reason, "cancelled reason");
            eq("cancelled", cancelled.state, "cancelled state");
        });

        check("a title the host lists is redacted again before the row shows it (review S1-04)", () -> {
            Map<String, Object> s = session("idle", "none", null);
            s.put("id", "s1");
            s.put("title", "token=opaqueFAKEvalue123456 build");
            AcpBoard.Row row = row(s, null);
            expect(!row.title.contains("opaqueFAKEvalue123456") && row.title.contains("<redacted>"), "row title: " + row.title);
            s.put("title", "Plain title");
            eq("Plain title", row(s, null).title, "an ordinary title is shown as it is");
        });

        check("the preferences card waits for a task this phone started (e2e, 21 November 2026): another phone's finished task does not count", () -> {
            AcpRecords records = new AcpRecords(new AcpRecords.Store() {
                String text;
                @Override public String get() { return text; }
                @Override public boolean put(String json) { text = json; return true; }
            });
            Map<String, Object> s = session("idle", "none", last("end_turn"));
            s.put("id", "s1");
            AcpBoard.Row done = row(s, null);
            eq(false, AcpBoard.startedHereAndFinished(done, records), "finished, but started elsewhere");
            records.markMine(done.key);
            eq(true, AcpBoard.startedHereAndFinished(done, records), "finished and started here");
            Map<String, Object> w = session("running", "none", null);
            w.put("id", "s1");
            eq(false, AcpBoard.startedHereAndFinished(row(w, null), records), "started here, still running");
        });

        check("a backend that stops answering keeps no rows on the home screen; the others keep theirs", () -> {
            Map<String, List<Map<String, Object>>> kept = new java.util.HashMap<>();
            List<Map<String, Object>> app = new ArrayList<>(), vm = new ArrayList<>();
            app.add(session("running", "none", null));
            vm.add(session("requires_action", "permission", null));
            Map<String, List<Map<String, Object>>> first = new java.util.HashMap<>();
            first.put("app", app); first.put("vm", vm);
            AcpBoard.replaceSessions(kept, first);
            eq(2, kept.size(), "both backends answered");
            Map<String, List<Map<String, Object>>> second = new java.util.HashMap<>();
            second.put("app", app); // the Linux request failed this time
            AcpBoard.replaceSessions(kept, second);
            expect(kept.containsKey("app") && !kept.containsKey("vm"), "the Linux rows are gone, not shown as current: " + kept.keySet());
            AcpBoard.replaceSessions(kept, new java.util.HashMap<String, List<Map<String, Object>>>()); // ACP off or nothing answered
            expect(kept.isEmpty(), "nothing answered: no session rows (a one-shot task is a separate record and still shows)");
        });

        check("agentCounts orders canonical agents first, sorts extras alphabetically, and skips blank harnesses", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(rowWith("s1", "vibe", "Fix auth", "idle", null));
            rows.add(rowWith("s2", "zebra", "Extra Z", "idle", null));
            rows.add(rowWith("s3", "claude", "Plan PR", "running", null));
            rows.add(rowWith("s4", "alpha", "Extra A", "idle", null));
            rows.add(rowWith("s5", "claude", "Write tests", "idle", null));
            rows.add(AcpBoard.legacyRow(tracking(null).get(), UNTITLED)); // blank harness before job report
            List<AcpBoard.AgentCount> counts = AcpBoard.agentCounts(rows);
            eq(4, counts.size(), "four non-empty harnesses");
            eq("claude", counts.get(0).harness, "claude first");
            eq(2, counts.get(0).count, "claude count");
            eq("vibe", counts.get(1).harness, "vibe canonical after claude");
            eq(1, counts.get(1).count, "vibe count");
            eq("alpha", counts.get(2).harness, "extra alphabetical 1");
            eq("zebra", counts.get(3).harness, "extra alphabetical 2");
            expect(AcpBoard.hasAgent(counts, "claude") && AcpBoard.hasAgent(counts, "zebra") && !AcpBoard.hasAgent(counts, "codex") && !AcpBoard.hasAgent(counts, ""), "hasAgent: only agents with a row (a chosen agent with none left resets the filter)");
        });

        check("filter matches agent harness and multi-word query across title, agent name, group name and error detail", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(rowWith("s1", "claude", "Find flights to Tokyo", "requires_action", null));
            rows.add(rowWith("s2", "codex", "Refactor CSV parser", "running", null));
            rows.add(rowWith("s3", "codex", "Build report", "failed", "Rate limit exceeded"));
            rows.add(rowWith("s4", "vibe", "Draft grocery list", "idle", null));

            eq(java.util.Arrays.asList("s1", "s2", "s3", "s4"), ids(AcpBoard.filter(rows, "", "   ")), "whitespace query is a no-op");
            eq(java.util.Arrays.asList("s2", "s3"), ids(AcpBoard.filter(rows, "codex", "")), "agent filter");
            eq(java.util.Arrays.asList("s1"), ids(AcpBoard.filter(rows, "", "tokyo")), "case-insensitive title");
            eq(java.util.Arrays.asList("s1"), ids(AcpBoard.filter(rows, "", "claude flights")), "multi-word across agent name and title");
            eq(java.util.Arrays.asList("s2"), ids(AcpBoard.filter(rows, "", "working csv")), "multi-word across group name and title");
            eq(java.util.Arrays.asList("s3"), ids(AcpBoard.filter(rows, "codex", "rate limit")), "detail match");
            eq(0, AcpBoard.filter(rows, "vibe", "tokyo").size(), "empty result when unmatched");
        });

        check("filter handles null inputs safely", () -> {
            eq(0, AcpBoard.filter(null, "claude", "test").size(), "null rows");
            eq(0, AcpBoard.agentCounts(null).size(), "null rows in agentCounts");
        });

        check("a search or an agent filter opens every group; the saved collapse applies again when it clears", () -> {
            java.util.Set<AcpBoard.Group> folded = java.util.EnumSet.of(AcpBoard.Group.DONE);
            expect(!AcpBoard.groupOpen(folded, AcpBoard.Group.DONE, false), "folded Done stays folded with no filter");
            expect(AcpBoard.groupOpen(folded, AcpBoard.Group.WORKING, false), "an unfolded group is open");
            expect(AcpBoard.narrowed("", "tokyo") && AcpBoard.groupOpen(folded, AcpBoard.Group.DONE, AcpBoard.narrowed("", "tokyo")), "a search opens a folded group");
            expect(AcpBoard.groupOpen(folded, AcpBoard.Group.DONE, AcpBoard.narrowed("codex", "")), "an agent filter opens a folded group");
            expect(!AcpBoard.narrowed("", "   ") && !AcpBoard.narrowed(null, null), "a blank query narrows nothing");
            expect(folded.contains(AcpBoard.Group.DONE), "the saved collapse is left alone");
        });

        finish();
    }

    static AcpBoard.Row rowWith(String id, String harness, String title, String state, String errorMessage) {
        Map<String, Object> s = session(state, "requires_action".equals(state) ? "permission" : "none", "idle".equals(state) ? last("end_turn") : null);
        s.put("id", id);
        s.put("harness", harness);
        s.put("title", title);
        if (errorMessage != null) s.put("error", o("code", "error", "message", errorMessage));
        return row(s, viewed());
    }
}
