package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * The board of the client app (D43, "Gate Grouped V2"; docs/ACP.md section 8): which group a session belongs to, what its row says, and
 * the one relative time on it. The group is whose move it is: {@link Group#NEEDS_YOU} only the user can move it, {@link Group#WORKING} the
 * device has it, {@link Group#DIDNT_FINISH} it ended some other way than finishing, {@link Group#DONE} it finished. Pure Java, no clock of
 * its own: every time is a number the caller gives.
 *
 * A one-shot task (the old job path, {@link TaskRecord}) is a row of the same kind, so a harness without ACP still shows on the board.
 */
final class AcpBoard {
    enum Group { NEEDS_YOU, WORKING, DIDNT_FINISH, DONE }

    /** Why a row is in its group, as a name {@link AcpWording#reason} turns into words. */
    enum Reason {
        PERMISSION, QUESTION, SIGN_IN, NOT_SENT, UNKNOWN_TASK,
        /** The asks classifier's tier 1 (the agent's last message asked something), shown only when {@link AcpAsks#PROMOTE} is on. */
        ASKED,
        /** Its tier 2 (the last message seems to wait for the user): a labelled sub-lane inside Needs you, only when {@link AcpAsks#PROMOTE} is on. */
        MAYBE_WAITING,
        IN_LINE, STARTING, RUNNING,
        FAILED, STOPPED, REFUSED, OUT_OF_ROOM, TOO_MANY_STEPS, DEVICE_RESTARTED, AGENT_QUIT, AGENT_STUCK, ERROR_ENDED, ONE_SHOT_FAILED, ONE_SHOT_CANCELLED,
        FINISHED, EMPTY
    }

    /** One row of the board. */
    static final class Row {
        final String key, backend, id, harness, title, state;
        final Group group;
        final Reason reason;
        /** The user has not opened the result since it finished: the row says "time since finished" and has a dot. */
        final boolean unseen;
        /** Seconds on the host's clock the shown time counts from. */
        final double sinceSeconds;
        final double updated, created;
        final boolean legacy, running;
        final String detail; // the host's error message or the like, data not wording
        /** Prompts the host holds for after the running turn ({@code send_next}); never a new turn of its own. */
        final int waiting;
        /** The host's asks flag of the last turn ({@link AcpAsks#QUESTION}, {@link AcpAsks#MAYBE}, or "" for none), the rules that fired (names, comma separated), whether the host classified the turn at all, and the turn's seq. */
        final String asks, asksSignals;
        final boolean classified;
        final long turnSeq;

        Row(String key, String backend, String id, String harness, String title, String state, Group group, Reason reason, boolean unseen, double sinceSeconds,
            double updated, double created, boolean legacy, boolean running, String detail, int waiting, String asks, String asksSignals, boolean classified, long turnSeq) {
            this.asks = asks; this.asksSignals = asksSignals; this.classified = classified; this.turnSeq = turnSeq;
            this.key = key; this.backend = backend; this.id = id; this.harness = harness; this.title = title; this.state = state; this.group = group; this.reason = reason;
            this.unseen = unseen; this.sinceSeconds = sinceSeconds; this.updated = updated; this.created = created; this.legacy = legacy; this.running = running; this.detail = detail; this.waiting = waiting;
        }
    }

    private AcpBoard() { }

    /** A finished task this phone started itself ({@link AcpRecords#markMine}, written when this phone created it). */
    static boolean startedHereAndFinished(Row row, AcpRecords records) {
        // A one-shot (legacy) row is this phone's own TaskRecord for the paired device; an ACP row counts when this phone created it.
        return row.group == Group.DONE && row.reason == Reason.FINISHED && (row.legacy || records != null && records.isMine(row.key));
    }

    /** The group of a session (the rule table of docs/ACP.md section 8). */
    static Group group(Map<String, Object> session) { return (Group) classify(session, AcpAsks.PROMOTE, false)[0]; }

    /**
     * The group and reason. {@code promote} is the asks switch ({@link AcpAsks#PROMOTE}): off, the flag changes nothing here; on, a finished turn the host flagged
     * moves to Needs you (tier 1: ASKED, tier 2: MAYBE_WAITING) unless the user said it did not need them ({@code dismissed}).
     */
    private static Object[] classify(Map<String, Object> session, boolean promote, boolean dismissed) {
        String state = AcpValues.str(session, "state"), attention = AcpValues.str(session, "attention");
        Map<String, Object> error = AcpValues.map(session, "error");
        Map<String, Object> last = AcpValues.map(session, "last_turn");
        if (!attention.isEmpty() && !"none".equals(attention)) return new Object[] {Group.NEEDS_YOU, "elicitation".equals(attention) ? Reason.QUESTION : Reason.PERMISSION};
        if ("requires_action".equals(state)) return new Object[] {Group.NEEDS_YOU, Reason.PERMISSION};
        if ("failed".equals(state)) {
            if ("auth_required".equals(AcpValues.str(error, "code"))) return new Object[] {Group.NEEDS_YOU, Reason.SIGN_IN};
            return new Object[] {Group.DIDNT_FINISH, Reason.FAILED};
        }
        switch (state) {
            case "queued": return new Object[] {Group.WORKING, Reason.IN_LINE};
            case "starting": return new Object[] {Group.WORKING, Reason.STARTING};
            case "running": return new Object[] {Group.WORKING, Reason.RUNNING};
            default: break;
        }
        if (last.isEmpty()) return new Object[] {Group.DONE, Reason.EMPTY};
        String stop = AcpValues.str(last, "stop_reason");
        if ("end_turn".equals(stop)) {
            String asks = AcpValues.str(last, "asks");
            if (promote && !dismissed && AcpAsks.QUESTION.equals(asks)) return new Object[] {Group.NEEDS_YOU, Reason.ASKED};
            if (promote && !dismissed && AcpAsks.MAYBE.equals(asks)) return new Object[] {Group.NEEDS_YOU, Reason.MAYBE_WAITING};
            return new Object[] {Group.DONE, Reason.FINISHED};
        }
        return new Object[] {Group.DIDNT_FINISH, stopReason(stop, last)};
    }

    /** Words for the ways a turn ends other than normally (docs/ACP.md section 8's list; any other value counts as an error). */
    static Reason stopReason(String stop, Map<String, Object> last) {
        switch (stop) {
            case "cancelled": return Reason.STOPPED;
            case "refusal": return Reason.REFUSED;
            case "max_tokens": return Reason.OUT_OF_ROOM;
            case "max_turn_requests": return Reason.TOO_MANY_STEPS;
            case "host_restarted": return Reason.DEVICE_RESTARTED;
            case "adapter_exited": return Reason.AGENT_QUIT;
            case "adapter_stalled": return Reason.AGENT_STUCK;
            default: return Reason.ERROR_ENDED;
        }
    }

    /** {@link #row(String, Map, AcpRecords.Local, String, double)} with the two clocks taken as equal. */
    static Row row(String backend, Map<String, Object> session, AcpRecords.Local local, String untitled) { return row(backend, session, local, untitled, 0); }

    /**
     * The row of a session. {@code local} is what this phone knows of it (null: never opened), {@code skewSeconds} is host clock minus
     * this phone's clock (0 if the host did not say). A result is unseen when the turn ended after the last time this phone had the session
     * on screen: events that come later (the agent parking itself, say) are not a new result.
     */
    static Row row(String backend, Map<String, Object> session, AcpRecords.Local local, String untitled, double skewSeconds) {
        return row(backend, session, local, untitled, skewSeconds, AcpAsks.PROMOTE, 0);
    }

    /** As above with the asks switch and the seq of the turn the user tapped "this didn't need me" on (0: none) given: the tests flip the switch, the screens pass {@link AcpAsks#PROMOTE}. */
    static Row row(String backend, Map<String, Object> session, AcpRecords.Local local, String untitled, double skewSeconds, boolean promote, long dismissedSeq) {
        String id = AcpValues.str(session, "id");
        Map<String, Object> turn = AcpValues.map(session, "last_turn");
        long turnSeq = AcpValues.lng(turn, "seq", 0);
        Object[] found = classify(session, promote, dismissedSeq != 0 && dismissedSeq == turnSeq);
        Group group = (Group) found[0];
        Reason reason = (Reason) found[1];
        String state = AcpValues.str(session, "state");
        Map<String, Object> last = AcpValues.map(session, "last_turn");
        double created = AcpValues.dbl(session, "created", 0), updated = AcpValues.dbl(session, "updated", 0);
        boolean finished = group == Group.DONE || group == Group.DIDNT_FINISH;
        double ended = AcpValues.dbl(last, "ended", 0);
        boolean viewed = local != null && local.openedMillis > 0 && (ended <= 0 || ended <= local.openedMillis / 1000.0 + skewSeconds);
        boolean unseen = finished && !viewed && reason != Reason.EMPTY && !last.isEmpty();
        // Time: since the user's own last action, except an unopened result, which shows the time since it finished (owner, D43 answer 3).
        double since;
        boolean asked = group == Group.NEEDS_YOU && (reason == Reason.ASKED || reason == Reason.MAYBE_WAITING);
        if ((unseen || asked) && ended > 0) since = ended;
        else {
            since = Math.max(AcpValues.dbl(AcpValues.map(session, "turn"), "started", 0), Math.max(AcpValues.dbl(last, "started", 0), created));
            if (local != null && local.actionMillis > 0) since = Math.max(since, local.actionMillis / 1000.0 + skewSeconds);
        }
        String title = AcpRecords.shownTitle(AcpValues.str(session, "title"));
        if (title.trim().isEmpty()) title = untitled;
        String detail = AcpValues.str(AcpValues.map(session, "error"), "message");
        return new Row(AcpRecords.key(backend, id), backend, id, AcpValues.str(session, "harness"), title, state, group, reason, unseen, since, updated, created, false,
            "running".equals(state) || "starting".equals(state), detail, AcpValues.list(session, "send_next").size(),
            AcpValues.str(last, "asks"), joined(AcpValues.list(last, "asks_signals")), last.containsKey("asks"), turnSeq);
    }

    /** The row for the one-shot task this phone keeps, or null if it keeps none. {@code finalJson} is the job's last answer, if it ended. */
    static Row legacyRow(TaskRecord.Snapshot task, String untitled) {
        if (task == null || task.state == TaskRecord.State.NONE) return null;
        double since = task.since / 1000.0;
        Map<String, Object> job = task.finalJson == null ? null : AcpValues.map(parseOrEmpty(task.finalJson));
        String harness = job == null ? "" : AcpValues.str(job, "harness");
        String key = "task/" + (task.jobId == null ? "pending" : task.jobId);
        Group group;
        Reason reason;
        String state;
        switch (task.state) {
            case PENDING: group = Group.NEEDS_YOU; reason = Reason.NOT_SENT; state = "pending"; break;
            case CONFLICT: case UNKNOWN: group = Group.NEEDS_YOU; reason = Reason.UNKNOWN_TASK; state = "unknown"; break;
            default: {
                String jobState = job == null ? "" : AcpValues.str(job, "state");
                if ("exited".equals(jobState) && AcpValues.lng(job, "exit", 1) == 0 && !AcpValues.bool(job, "timed_out", false)) { group = Group.DONE; reason = Reason.FINISHED; state = "done"; }
                else if ("failed".equals(jobState) || "exited".equals(jobState)) { group = Group.DIDNT_FINISH; reason = Reason.ONE_SHOT_FAILED; state = "failed"; }
                else if ("cancelled".equals(jobState)) { group = Group.DIDNT_FINISH; reason = Reason.ONE_SHOT_CANCELLED; state = "cancelled"; }
                else { group = Group.WORKING; reason = "queued".equals(jobState) ? Reason.IN_LINE : Reason.RUNNING; state = "running"; }
            }
        }
        return new Row(key, "task", task.jobId == null ? "" : task.jobId, harness, untitled, state, group, reason, false, since, since, since, true,
            group == Group.WORKING && reason != Reason.IN_LINE, "", 0, "", "", false, 0);
    }

    /** The rule names of a snapshot's {@code asks_signals}, comma separated (names only, never text). */
    private static String joined(List<Object> names) {
        StringBuilder out = new StringBuilder();
        for (Object name : names) if (name instanceof String) out.append(out.length() == 0 ? "" : ",").append((String) name);
        return out.toString();
    }

    private static Object parseOrEmpty(String text) {
        try { return Json.parse(text); } catch (IllegalArgumentException damaged) { return null; }
    }

    /**
     * What a screen that keeps the sessions between polls holds after an answer: exactly the lists of the backends that answered. A backend that did
     * not (unreachable, ACP off, an error) keeps nothing, so a task it showed before is never presented as current after it stopped answering.
     */
    static void replaceSessions(Map<String, List<Map<String, Object>>> kept, Map<String, List<Map<String, Object>>> fresh) {
        kept.clear();
        kept.putAll(fresh);
    }

    /** The rows of one group in the order of the board: Needs you oldest first (protocol rows, then tier 1, then the tier 2 sub-lane), Working running before waiting, the finished groups newest first. */
    static List<Row> inGroup(List<Row> rows, Group group) {
        List<Row> out = new ArrayList<>();
        for (Row row : rows) if (row.group == group) out.add(row);
        Comparator<Row> order;
        switch (group) {
            case NEEDS_YOU: order = new Comparator<Row>() {
                @Override public int compare(Row a, Row b) {
                    if (needsRank(a) != needsRank(b)) return needsRank(a) - needsRank(b);
                    return Double.compare(a.updated, b.updated);
                }
            }; break;
            case WORKING: order = new Comparator<Row>() {
                @Override public int compare(Row a, Row b) {
                    if (a.running != b.running) return a.running ? -1 : 1;
                    return Double.compare(a.created, b.created);
                }
            }; break;
            default: order = new Comparator<Row>() { @Override public int compare(Row a, Row b) { return Double.compare(b.updated, a.updated); } };
        }
        Collections.sort(out, order);
        return out;
    }

    /** One agent's task count on the board, for filter chips. */
    static final class AgentCount {
        final String harness;
        final int count;

        AgentCount(String harness, int count) { this.harness = harness; this.count = count; }
    }

    private static final String[] CANONICAL_AGENTS = {"claude", "codex", "agy", "vibe", "pi"};

    /** Counts rows per non-empty harness in canonical agent order, then any extra harnesses sorted alphabetically. */
    static List<AgentCount> agentCounts(List<Row> rows) {
        Map<String, Integer> counts = new LinkedHashMap<>();
        if (rows != null) {
            for (Row row : rows) {
                if (row.harness == null || row.harness.isEmpty()) continue;
                Integer existing = counts.get(row.harness);
                counts.put(row.harness, existing == null ? 1 : existing + 1);
            }
        }
        List<AgentCount> out = new ArrayList<>();
        for (String harness : CANONICAL_AGENTS) {
            Integer count = counts.remove(harness);
            if (count != null) out.add(new AgentCount(harness, count));
        }
        if (!counts.isEmpty()) {
            List<String> extra = new ArrayList<>(counts.keySet());
            Collections.sort(extra);
            for (String harness : extra) out.add(new AgentCount(harness, counts.get(harness)));
        }
        return out;
    }

    /** True when the agent has at least one row in {@code agents} (from {@link #agentCounts}). */
    static boolean hasAgent(List<AgentCount> agents, String harness) {
        for (AgentCount each : agents) if (each.harness.equals(harness)) return true;
        return false;
    }

    /** Filters rows by optional agent harness and whitespace-split search tokens across title, agent name/id, group name, and error detail. */
    static List<Row> filter(List<Row> rows, String agentHarness, String query) {
        List<Row> out = new ArrayList<>();
        if (rows == null) return out;
        String wantAgent = agentHarness == null ? "" : agentHarness;
        String trimmed = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        String[] tokens = trimmed.isEmpty() ? new String[0] : trimmed.split("\\s+");
        for (Row row : rows) {
            if (!wantAgent.isEmpty() && !wantAgent.equals(row.harness)) continue;
            if (tokens.length > 0 && !matchesTokens(row, tokens)) continue;
            out.add(row);
        }
        return out;
    }

    /** True while a search or an agent filter narrows the list (a whitespace-only query narrows nothing, as in {@link #filter}). */
    static boolean narrowed(String agentHarness, String query) {
        return (agentHarness != null && !agentHarness.isEmpty()) || (query != null && !query.trim().isEmpty());
    }

    /** Whether a group shows its rows: the user's saved collapse applies only while nothing narrows the list, so a match is never hidden in a folded group. */
    static boolean groupOpen(java.util.Set<Group> collapsed, Group group, boolean narrowed) {
        return narrowed || !collapsed.contains(group);
    }

    private static boolean matchesTokens(Row row, String[] tokens) {
        String title = row.title == null ? "" : row.title.toLowerCase(Locale.ROOT);
        String harness = row.harness == null ? "" : row.harness.toLowerCase(Locale.ROOT);
        String agentName = AcpWording.harnessName(row.harness == null ? "" : row.harness).toLowerCase(Locale.ROOT);
        String groupName = AcpWording.groupName(row.group).toLowerCase(Locale.ROOT);
        String detail = row.detail == null ? "" : row.detail.toLowerCase(Locale.ROOT);
        for (String token : tokens) {
            if (!title.contains(token) && !harness.contains(token) && !agentName.contains(token)
                    && !groupName.contains(token) && !detail.contains(token)) {
                return false;
            }
        }
        return true;
    }

    /** Inside Needs you: what the protocol asks first (permissions, questions, sign-in), then tier 1 rows, then the tier 2 sub-lane. */
    private static int needsRank(Row row) { return row.reason == Reason.MAYBE_WAITING ? 2 : row.reason == Reason.ASKED ? 1 : 0; }

    // --- the time -----------------------------------------------------------------------------------------------------------

    /** The T3-style time: under a minute "now", then 5m, 3h, 2d, 3w (docs/flow-research/30, section 5). Negative (a skew) counts as now. */
    static String relative(double seconds) {
        long s = (long) Math.max(0, seconds);
        if (s < 60) return "now";
        if (s < 3600) return (s / 60) + "m";
        if (s < 86400) return (s / 3600) + "h";
        if (s < 7 * 86400) return (s / 86400) + "d";
        return (s / (7 * 86400)) + "w";
    }

    /** Host clock minus the phone's clock, from the {@code now} a reply carries; 0 if the host sent none. */
    static double skewSeconds(double hostNow, long phoneNowMillis) {
        return hostNow <= 0 ? 0 : hostNow - phoneNowMillis / 1000.0;
    }

    /** How long ago the row's time began, in seconds, on the host's clock (a one-shot task's time is the phone's own). */
    static double ageSeconds(Row row, long phoneNowMillis, double skewSeconds) {
        return phoneNowMillis / 1000.0 + (row.legacy ? 0 : skewSeconds) - row.sinceSeconds;
    }

    /** How many rows each group holds, in the order of {@link Group#values}. */
    static int[] counts(List<Row> rows) {
        int[] out = new int[Group.values().length];
        for (Row row : rows) out[row.group.ordinal()]++;
        return out;
    }

    /**
     * The spare device's three task counts (note 34 section 5.2), from the sessions' snapshots by the board's own rules ({@link #classify}): index 0 needs you
     * (every task the board puts in Needs you), 1 working (state starting or running), 2 in line (state queued). A task is in one count only; finished
     * ones are in none. {@code AcpAsks.PROMOTE} decides whether a finished turn the host flagged as asking counts as needs you, as on the board; a dismissal is the phone's
     * and this device does not know it.
     */
    static int[] taskCounts(List<Map<String, Object>> sessions) {
        int[] out = new int[3];
        for (Map<String, Object> session : sessions) {
            Object[] found = classify(session, AcpAsks.PROMOTE, false);
            Group group = (Group) found[0];
            if (group == Group.NEEDS_YOU) out[0]++;
            else if (group == Group.WORKING) out[found[1] == Reason.IN_LINE ? 2 : 1]++;
        }
        return out;
    }
}
