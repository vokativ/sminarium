package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The asks flag of the client and of the app's broker (src/AcpAsks.java, src/AcpAsksLog.java, the asks branch of src/AcpBoard.java; docs/ACP.md section
 * 8A) on the workstation, with no Android classes: the shared cases agentd's acp_asks.py is run through too, the labelled corpus as content-free feature
 * vectors (the published counts), the text of a running turn, the board in shadow mode and with the promotion switch flipped in the test, the order
 * inside Needs you, the taps and what they store. Arguments: the cases file and the vectors file. Prints PASS or FAIL per check, ALL PASS at the end.
 */
public final class AcpAsksCheck extends AcpKit {
    static final String UNTITLED = "(untitled)";
    static final List<String> CLASS_B = Arrays.asList("waiting_user", "decision_for_you", "your_call", "if_you");
    static final List<String> CLASS_A = Arrays.asList("should_i", "would_you", "do_you_want", "want_me", "let_me_know", "which", "tell_me", "please_x", "say_reply",
        "can_could_you", "before_i", "once_you", "i_need", "proceed_q", "reply_with", "how_would", "options", "sr");

    static String read(String path) throws IOException { return new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8); }

    /** A case's text: a string, or a list of strings and [string, repeat count]. */
    static String expand(Object text) {
        if (text instanceof String) return (String) text;
        StringBuilder out = new StringBuilder();
        for (Object part : AcpValues.list(text)) {
            if (part instanceof String) out.append((String) part);
            else {
                List<Object> pair = AcpValues.list(part);
                String piece = (String) pair.get(0);
                for (long i = 0; i < ((Number) pair.get(1)).longValue(); i++) out.append(piece);
            }
        }
        return out.toString();
    }

    static List<String> names(Object value) {
        List<String> out = new ArrayList<>();
        for (Object name : AcpValues.list(value)) out.add((String) name);
        return out;
    }

    // --- the board ----------------------------------------------------------------------------------------------------------------

    static Map<String, Object> turn(String stop, String asks, String... signals) {
        Map<String, Object> last = o("seq", 9L, "stop_reason", stop, "started", 1500.0, "ended", 1600.0, "asks", asks);
        last.put("asks_signals", list((Object[]) signals));
        return last;
    }

    static Map<String, Object> session(String id, String state, String attention, Map<String, Object> last, double updated) {
        Map<String, Object> s = o("id", id, "harness", "omp", "title", "Secret plan", "state", state, "attention", attention, "head", 10L, "created", 1000.0, "updated", updated);
        if (last != null) s.put("last_turn", last);
        return s;
    }

    static AcpBoard.Row row(Map<String, Object> session, boolean promote, long dismissed) {
        return AcpBoard.row("app", session, null, UNTITLED, 0, promote, dismissed);
    }

    static AcpBoard.Row row(Map<String, Object> session, boolean promote) { return row(session, promote, 0); }

    static class MemoryStore implements AcpAsksLog.Store {
        String kept;
        boolean accept = true;

        @Override public String get() { return kept; }

        @Override public boolean put(String json) { if (!accept) return false; kept = json; return true; }
    }

    public static void main(String[] args) throws Exception {
        final Map<String, Object> cases = AcpValues.map(Json.parse(read(args[0])));
        final Map<String, Object> vectors = AcpValues.map(Json.parse(read(args[1])));

        check("the class lists are the frozen ones, in report order, and the windows are 600 and 250", () -> {
            eq(CLASS_A, AcpAsks.families(true), "class A");
            eq(CLASS_B, AcpAsks.families(false), "class B");
            eq(600, AcpAsks.QUESTION_MARK_WINDOW, "question mark window");
            eq(250, AcpAsks.PHRASE_WINDOW, "phrase window");
        });

        check("every shared case gives the tier and the rule names that agentd's classifier gives", () -> {
            List<Object> all = AcpValues.list(cases, "cases");
            expect(all.size() >= 50, "the cases file is read: " + all.size());
            StringBuilder wrong = new StringBuilder();
            for (Object entry : all) {
                Map<String, Object> one = AcpValues.map(entry);
                AcpAsks.Result got = AcpAsks.classify(expand(one.get("text")));
                String asks = one.get("asks") == null ? null : (String) one.get("asks");
                if (!java.util.Objects.equals(asks, got.asks) || !names(one.get("signals")).equals(got.signals)) {
                    wrong.append(one.get("name")).append(": wanted ").append(asks).append(one.get("signals")).append(" got ").append(got.asks).append(got.signals).append("; ");
                }
            }
            expect(wrong.length() == 0, wrong.toString());
        });

        check("every family and the question mark are exercised by a case", () -> {
            Set<String> fired = new HashSet<>();
            for (Object entry : AcpValues.list(cases, "cases")) fired.addAll(names(AcpValues.map(entry).get("signals")));
            Set<String> want = new HashSet<>(CLASS_A);
            want.addAll(CLASS_B);
            want.add(AcpAsks.QMARK);
            eq(want, fired, "the families the cases fire");
        });

        check("the corpus vectors give the published counts of recommendation-v2.md", () -> {
            List<Object> rows = AcpValues.list(vectors, "rows");
            eq(439, rows.size(), "rows");
            eq("[65, 1, 2, 4, 2, 8]", fires(rows, "omp", "user"), "OMP user turns: tier 1 W/O/D, tier 2 W/O/D");
            eq("[81, 2, 7, 13, 4, 10]", fires(rows, "omp", null), "OMP all turns");
            eq("[8, 1, 0, 3, 5, 0]", fires(rows, "claude", null), "Claude Code");
        });

        check("the result names rules and never text, and no text is no flag", () -> {
            AcpAsks.Result result = AcpAsks.classify("Should I delete production-db-7? Waiting for you.");
            eq(AcpAsks.QUESTION, result.asks, "tier");
            for (String name : result.signals) expect(name.equals(AcpAsks.QMARK) || CLASS_A.contains(name) || CLASS_B.contains(name), "a name: " + name);
            expect(!result.signals.toString().contains("production"), "no text in " + result.signals);
            eq(null, AcpAsks.classify(null).asks, "null");
            eq(null, AcpAsks.classify("").asks, "empty");
        });

        check("the text of a turn: chunks join, a tool call or the user's echo starts over, thoughts and other updates change nothing", () -> {
            AcpAsks.TurnText turn = new AcpAsks.TurnText();
            turn.note("agent_message_chunk", "I will look. ");
            turn.note("tool_call", null);
            turn.note("agent_message_chunk", "Should I ");
            turn.note("agent_message_chunk", "go on?");
            turn.note("agent_thought_chunk", "hmm");
            turn.note("tool_call_update", null);
            turn.note("plan", null);
            turn.note("agent_message_chunk", null);
            turn.note(null, null);
            eq("Should I go on?", turn.take(), "the newest message");
            eq("", turn.take(), "taken once");
            turn.note("agent_message_chunk", "old");
            turn.note("user_message_chunk", null);
            eq("", turn.take(), "the echo of the prompt starts over");
            turn.note("agent_message_chunk", "x");
            turn.reset();
            eq("", turn.take(), "reset");
        });

        check("only the newest text of a very long message is kept", () -> {
            AcpAsks.TurnText turn = new AcpAsks.TurnText();
            StringBuilder big = new StringBuilder();
            for (int i = 0; i < AcpAsks.MAX_TEXT + 10; i++) big.append('x');
            turn.note("agent_message_chunk", big.toString());
            turn.note("agent_message_chunk", "end");
            String text = turn.take();
            eq(AcpAsks.MAX_TEXT, text.length(), "bounded");
            expect(text.endsWith("end"), "the newest end is kept");
        });

        check("the bound counts code points, so a supplementary-character run trims alike on both backends (agentd has the same case)", () -> {
            AcpAsks.TurnText turn = new AcpAsks.TurnText();
            StringBuilder big = new StringBuilder("```");
            for (int i = 0; i < AcpAsks.MAX_TEXT - 6; i++) big.appendCodePoint(0x1F600);
            big.append("``` Done.");
            turn.note("agent_message_chunk", big.toString());
            String text = turn.take();
            eq(AcpAsks.MAX_TEXT, text.codePointCount(0, text.length()), "code points kept");
            expect(text.startsWith(new StringBuilder().appendCodePoint(0x1F600).toString()) && text.codePointAt(2) == 0x1F600 && text.codePointAt(text.offsetByCodePoints(0, 3)) == 0x1F600, "the opening fence and three emoji went");
            eq(null, AcpAsks.classify(text).asks, "classified alike");
        });

        check("the promotion switch is off in the shipped build", () -> expect(!AcpAsks.PROMOTE, "AcpAsks.PROMOTE must be false until the owner flips it after the shadow review"));

        check("shadow mode: a flagged turn stays in Done, finished, and the flag only rides on the row", () -> {
            for (String tier : new String[] {AcpAsks.QUESTION, AcpAsks.MAYBE}) {
                Map<String, Object> s = session("s1", "idle", "none", turn("end_turn", tier, "qmark"), 2000);
                AcpBoard.Row shadow = AcpBoard.row("app", s, null, UNTITLED); // the shipped switch
                eq(AcpBoard.Group.DONE, shadow.group, "group of a " + tier + " turn");
                eq(AcpBoard.Reason.FINISHED, shadow.reason, "reason");
                eq(AcpBoard.Group.DONE, AcpBoard.group(s), "group()");
                eq(tier, shadow.asks, "the flag is on the row");
                eq("qmark", shadow.asksSignals, "the rule names are on the row");
                expect(shadow.classified, "classified");
                eq(AcpBoard.Group.DONE, row(s, false).group, "explicitly off");
            }
        });

        check("promotion on: tier 1 goes to Needs you as asked, tier 2 as the sub-lane's maybe-waiting, an unflagged turn stays in Done", () -> {
            AcpBoard.Row one = row(session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000), true);
            eq(AcpBoard.Group.NEEDS_YOU, one.group, "tier 1 group");
            eq(AcpBoard.Reason.ASKED, one.reason, "tier 1 reason");
            AcpBoard.Row two = row(session("s2", "parked", "none", turn("end_turn", AcpAsks.MAYBE, "if_you"), 2000), true);
            eq(AcpBoard.Group.NEEDS_YOU, two.group, "tier 2 group (parked counts like idle)");
            eq(AcpBoard.Reason.MAYBE_WAITING, two.reason, "tier 2 reason");
            AcpBoard.Row none = row(session("s3", "idle", "none", turn("end_turn", null), 2000), true);
            eq(AcpBoard.Group.DONE, none.group, "unflagged group");
            eq(AcpBoard.Reason.FINISHED, none.reason, "unflagged reason");
            expect(!one.unseen && !two.unseen, "a row in Needs you is not an unopened result");
        });

        check("promotion on: only a finished turn of a session at rest is promoted", () -> {
            for (String stop : new String[] {"cancelled", "refusal", "max_tokens", "error", "adapter_exited"}) {
                AcpBoard.Row row = row(session("s1", "idle", "none", turn(stop, AcpAsks.QUESTION, "qmark"), 2000), true);
                expect(row.group == AcpBoard.Group.DIDNT_FINISH, stop + " did not finish: " + row.group);
            }
            eq(AcpBoard.Group.WORKING, row(session("s1", "running", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000), true).group, "a newer turn is running: working");
            eq(AcpBoard.Group.WORKING, row(session("s1", "queued", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000), true).group, "queued");
            AcpBoard.Row protocol = row(session("s1", "requires_action", "permission", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000), true);
            eq(AcpBoard.Reason.PERMISSION, protocol.reason, "a pending permission keeps its own reason");
            Map<String, Object> failed = session("s1", "failed", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000);
            failed.put("error", o("code", "adapter_start_failed", "message", "could not start"));
            eq(AcpBoard.Group.DIDNT_FINISH, row(failed, true).group, "failed");
            eq(AcpBoard.Group.DONE, row(session("s1", "idle", "none", null, 2000), true).group, "no turn yet");
        });

        check("promotion on: inside Needs you the protocol rows come first, then tier 1, then the tier 2 sub-lane, each oldest first", () -> {
            List<AcpBoard.Row> rows = new ArrayList<>();
            rows.add(row(session("maybe-old", "idle", "none", turn("end_turn", AcpAsks.MAYBE, "if_you"), 100), true));
            rows.add(row(session("asked-new", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 900), true));
            rows.add(row(session("permission-new", "requires_action", "permission", null, 800), true));
            rows.add(row(session("maybe-new", "idle", "none", turn("end_turn", AcpAsks.MAYBE, "if_you"), 700), true));
            rows.add(row(session("asked-old", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 200), true));
            rows.add(row(session("question-old", "requires_action", "elicitation", null, 50), true));
            List<String> ids = new ArrayList<>();
            for (AcpBoard.Row row : AcpBoard.inGroup(rows, AcpBoard.Group.NEEDS_YOU)) ids.add(row.id);
            eq(Arrays.asList("question-old", "permission-new", "asked-old", "asked-new", "maybe-old", "maybe-new"), ids, "the order of Needs you");
        });

        check("promotion on: a turn the user marked 'this didn't need me' returns to Done, and a newer flagged turn is promoted again", () -> {
            Map<String, Object> s = session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000);
            eq(AcpBoard.Group.DONE, row(s, true, 9).group, "dismissed turn 9");
            eq(AcpBoard.Group.NEEDS_YOU, row(s, true, 4).group, "a dismissal of an older turn does not count");
            eq(AcpBoard.Group.NEEDS_YOU, row(s, true, 0).group, "no dismissal");
            eq(AcpBoard.Group.DONE, row(s, false, 4).group, "off: nothing moves either way");
        });

        check("promotion on: a promoted row's time counts from when the turn ended", () -> {
            Map<String, Object> s = session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000);
            eq(1600.0, row(s, true).sinceSeconds, "since the end of the turn");
        });

        check("the snapshot's asks fields reach the row; a snapshot without them is unclassified and carries no flag", () -> {
            AcpBoard.Row flagged = row(session("s1", "idle", "none", turn("end_turn", AcpAsks.MAYBE, "waiting_user", "if_you"), 2000), false);
            eq(AcpAsks.MAYBE, flagged.asks, "asks");
            eq("waiting_user,if_you", flagged.asksSignals, "signals");
            eq(9L, flagged.turnSeq, "the turn's seq");
            expect(flagged.classified, "classified");
            AcpBoard.Row nothing = row(session("s1", "idle", "none", turn("end_turn", null), 2000), false);
            eq("", nothing.asks, "no flag is the empty string");
            expect(nothing.classified, "a turn classified and left alone is still classified");
            AcpBoard.Row old = row(session("s1", "idle", "none", o("seq", 9L, "stop_reason", "end_turn", "started", 1500.0, "ended", 1600.0), 2000), true);
            expect(!old.classified && old.asks.isEmpty(), "a host that does not classify sends none");
            eq(AcpBoard.Group.DONE, old.group, "and nothing moves");
        });

        check("the tap a row offers: 'missed' on a finished unflagged row, 'unneeded' on a flagged one, none anywhere else", () -> {
            eq(AcpAsksLog.MISSED, AcpAsksLog.tapFor(row(session("s1", "idle", "none", turn("end_turn", null), 2000), false)), "unflagged Done row");
            eq(AcpAsksLog.UNNEEDED, AcpAsksLog.tapFor(row(session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 2000), false)), "flagged row in Done (shadow)");
            eq(AcpAsksLog.UNNEEDED, AcpAsksLog.tapFor(row(session("s1", "idle", "none", turn("end_turn", AcpAsks.MAYBE, "if_you"), 2000), true)), "flagged row in Needs you (promoted)");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "idle", "none", o("seq", 9L, "stop_reason", "end_turn", "started", 1500.0, "ended", 1600.0), 2000), false)), "a turn the host never classified");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "requires_action", "permission", null, 2000), false)), "a permission is the protocol's, not the flag's");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "running", "none", turn("end_turn", null), 2000), false)), "working");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "idle", "none", turn("cancelled", null), 2000), false)), "did not finish");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "idle", "none", null, 2000), false)), "empty");
            Map<String, Object> flagged = turn("end_turn", AcpAsks.QUESTION, "qmark");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "running", "none", flagged, 2000), false)), "a running row carries the previous turn's flag: no tap");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "running", "none", flagged, 2000), true)), "running, switch on");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "requires_action", "permission", flagged, 2000), true)), "a protocol row with an old flag: no tap");
            eq(null, AcpAsksLog.tapFor(row(session("s1", "idle", "none", turn("cancelled", AcpAsks.QUESTION, "qmark"), 2000), false)), "did not finish, old flag");
            TaskRecord record = new TaskRecord(new MemoryTaskStore());
            record.begin("k-0123456789abcdef0123456789abcdef", "{\"harness\":\"codex\",\"prompt\":\"hi\"}", "pin", 5_000_000L);
            record.accepted("k-0123456789abcdef0123456789abcdef", "0123456789abcdef");
            record.finished("0123456789abcdef", "{\"harness\":\"codex\",\"state\":\"exited\",\"exit\":0}");
            AcpBoard.Row oneShot = AcpBoard.legacyRow(record.get(), UNTITLED);
            eq(AcpBoard.Group.DONE, oneShot.group, "a finished one-shot task is a Done row");
            eq(null, AcpAsksLog.tapFor(oneShot), "but not one the flag is about");
        });

        check("a tap stores the key, the turn, the kind, the flag and the rule names, the harness, the backend and the time: no title and no text", () -> {
            MemoryStore store = new MemoryStore();
            AcpAsksLog log = new AcpAsksLog(store);
            AcpBoard.Row flagged = row(session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark", "should_i"), 2000), false);
            eq(AcpAsksLog.UNNEEDED, log.tap(flagged, 5000L), "recorded");
            AcpAsksLog.Tap tap = log.taps().get(0);
            eq("app/s1", tap.key, "key");
            eq(9L, tap.seq, "seq");
            eq(AcpAsks.QUESTION, tap.asks, "flag");
            eq("qmark,should_i", tap.signals, "rules");
            eq("omp", tap.harness, "harness");
            eq("app", tap.backend, "backend");
            eq(5000L, tap.millis, "time");
            expect(!store.kept.contains("Secret plan"), "the title is not stored: " + store.kept);
            Map<String, Object> saved = AcpValues.map(Json.parse(store.kept));
            eq(1L, AcpValues.lng(saved, "version", 0), "version");
            eq(new HashSet<>(Arrays.asList("key", "seq", "kind", "asks", "signals", "harness", "backend", "t")), AcpValues.map(AcpValues.list(saved, "taps").get(0)).keySet(), "the fields of a tap");
        });

        check("a second tap on the same turn replaces the first, a tap on a newer turn adds, and it all survives a reload", () -> {
            MemoryStore store = new MemoryStore();
            AcpAsksLog log = new AcpAsksLog(store);
            Map<String, Object> s = session("s1", "idle", "none", turn("end_turn", null), 2000);
            AcpBoard.Row first = row(s, false);
            eq(AcpAsksLog.MISSED, log.tap(first, 1L), "missed");
            log.tap(first, 2L);
            eq(1, log.taps().size(), "one entry per turn");
            eq(2L, log.taps().get(0).millis, "the later tap is kept");
            Map<String, Object> newer = session("s1", "idle", "none", turn("end_turn", AcpAsks.QUESTION, "qmark"), 3000);
            ((Map<String, Object>) newer.get("last_turn")).put("seq", 12L);
            eq(AcpAsksLog.UNNEEDED, log.tap(row(newer, false), 3L), "unneeded");
            eq(2, log.taps().size(), "a newer turn is its own entry");
            AcpAsksLog again = new AcpAsksLog(store);
            eq(2, again.taps().size(), "reloaded");
            eq(12L, again.dismissedSeq("app/s1"), "the newest dismissed turn");
            eq(0L, again.dismissedSeq("app/other"), "another session");
            eq("{missed=1, unneeded:question=1}", again.counts().toString(), "the counts the review reads");
        });

        check("a damaged store is read as empty and a store that refuses keeps nothing", () -> {
            MemoryStore damaged = new MemoryStore();
            damaged.kept = "{not json";
            eq(0, new AcpAsksLog(damaged).taps().size(), "damaged");
            damaged.kept = "{\"taps\":[{\"key\":\"\",\"kind\":\"missed\"},{\"key\":\"app/x\",\"kind\":\"wrong\"},{\"key\":\"app/y\",\"seq\":3,\"kind\":\"missed\"}]}";
            eq(1, new AcpAsksLog(damaged).taps().size(), "only the well-formed entry is read");
            MemoryStore refusing = new MemoryStore();
            refusing.accept = false;
            AcpAsksLog log = new AcpAsksLog(refusing);
            eq(null, log.tap(row(session("s1", "idle", "none", turn("end_turn", null), 2000), false), 1L), "not saved: no kind");
            eq(0, log.taps().size(), "nothing kept in memory either");
        });

        check("the log keeps the newest 500 taps", () -> {
            AcpAsksLog log = new AcpAsksLog(new MemoryStore());
            for (int i = 0; i < AcpAsksLog.MAX_TAPS + 5; i++) {
                Map<String, Object> s = session("s" + i, "idle", "none", turn("end_turn", null), 2000);
                eq(AcpAsksLog.MISSED, log.tap(row(s, false), i), "tap " + i);
            }
            eq(AcpAsksLog.MAX_TAPS, log.taps().size(), "bounded");
            eq("app/s5", log.taps().get(0).key, "the oldest five went");
        });

        check("the words: the tiers and both taps have wording, and the promoted rows ask for the same action as a question", () -> {
            eq("Has a question for you", AcpWording.reason(AcpBoard.Reason.ASKED, "OMP", "", null), "tier 1 reuses the question wording");
            expect(!AcpWording.reason(AcpBoard.Reason.MAYBE_WAITING, "OMP", "", null).isEmpty(), "tier 2 reason");
            eq("Answer", AcpWording.rowAction(AcpBoard.Reason.ASKED), "tier 1 action");
            eq("", AcpWording.rowAction(AcpBoard.Reason.MAYBE_WAITING), "tier 2 has no button: it is only a hint");
            expect(!AcpWording.ASKS_LANE.isEmpty() && !AcpWording.TAP_MISSED.isEmpty() && !AcpWording.TAP_UNNEEDED.isEmpty() && !AcpWording.TAP_NOTED.isEmpty() && !AcpWording.TAP_FAILED.isEmpty(), "strings");
            expect(AcpWording.TAP_NOTED.contains("never the message"), "the note says what is kept");
        });

        finish();
    }

    /** "[tier 1 W, O, D, tier 2 W, O, D]" of the rows of a harness (and trigger, null: any), by the tier rule over the stored vectors. */
    static String fires(List<Object> rows, String harness, String trigger) {
        int[] counts = new int[6];
        for (Object entry : rows) {
            List<Object> row = AcpValues.list(entry);
            if (!harness.equals(row.get(0)) || (trigger != null && !trigger.equals(row.get(1)))) continue;
            List<String> signals = new ArrayList<>(names(row.get(4)));
            if (((Number) row.get(3)).intValue() == 1) signals.add(0, AcpAsks.QMARK);
            String tier = AcpAsks.tier(signals);
            if (tier == null) continue;
            int label = "W".equals(row.get(2)) ? 0 : "O".equals(row.get(2)) ? 1 : 2;
            counts[(AcpAsks.QUESTION.equals(tier) ? 0 : 3) + label]++;
        }
        return Arrays.toString(counts);
    }
}
