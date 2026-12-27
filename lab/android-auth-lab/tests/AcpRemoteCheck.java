package com.vokativ.phoneagent.authlab;

import static com.vokativ.phoneagent.authlab.AcpCoreCheck.eq;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.ok;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.waitFor;

import com.vokativ.phoneagent.authlab.AcpCoreCheck.Fake;
import com.vokativ.phoneagent.authlab.AcpCoreCheck.Rig;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * "Continue in Claude" (docs/ACP.md 6.10) in the broker, with scripted adapters and a fake clock: the adapter's own /remote-control is sent only after the adapter advertised it
 * and never as a blind prompt; its answer is read and never logged; a failure is "not connected" and the task stays usable; a turn the Claude app starts is never idle, never
 * parked, and the phone only watches; the one writer; Off disconnects; a parked task reconnects when it comes back. Runs on the classes AcpCoreCheck uses.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpRemoteCheck
 *
 * Prints "PASS name" or "FAIL name<TAB>why" per check and "ALL PASS" last. Not shipped.
 */
public final class AcpRemoteCheck {
    private static int failed;
    private static final String DESCRIPTION = "Continue this session from claude.ai/code or the Claude mobile app; `off` disconnects";
    private static final String ACTIVE = "Remote Control is active. Continue this session from claude.ai/code or the Claude mobile app:\n\nhttps://claude.ai/code/session_SECRETLINK123\n\nRun /remote-control off to disconnect.";
    private static final String OFF = "Remote Control is off. Run /remote-control to reconnect.";

    interface Check { void run() throws Exception; }

    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();
        check("the adapter's /remote-control is sent after it is advertised, as the one text block of a prompt; the answer is read and never logged", AcpRemoteCheck::connects);
        check("an adapter that does not advertise it is never sent it, not as a prompt either; a command of the same name without the adapter's words is not it", AcpRemoteCheck::neverBlind);
        check("a failed connection is Not connected with the reason (no link) and the task goes on; unknown words and no answer are failures too", AcpRemoteCheck::failuresKeepTheTaskUsable);
        check("an adapter that cannot change it now (Claude is working) is asked again later, not failed", AcpRemoteCheck::busyIsAskedAgain);
        check("a word of the call's own answer that arrives after its response is not a turn of the app", AcpRemoteCheck::callTailIsNotATurn);
        check("a prompt that arrives while the call is open waits and goes out after it, so the connection comes first", AcpRemoteCheck::promptWaitsForTheCall);
        check("a turn the Claude app starts is running, never idle or parked, a job cannot take the device, and the phone only watches (handed_off) but may press Stop", AcpRemoteCheck::nativeTurnIsNeverIdle);
        check("a turn the Claude app started ends by its result, by quiet with no tool running, and by the stall; a tool in progress keeps it", AcpRemoteCheck::nativeTurnEnds);
        check("a question asked in the Claude app's turn is held for it: not the phone's to answer, no needs-you, withdrawn by the adapter, cancelled at the turn's end", AcpRemoteCheck::heldQuestion);
        check("a message typed in the app while the phone's turn runs takes the session when that turn ends, and what the phone queued waits for it", AcpRemoteCheck::queuedBehindTheApp);
        check("Off disconnects (after the turn, if one runs), On connects again; a command of the adapter's is the only way", AcpRemoteCheck::offAndOn);
        check("an idle connected task parks later; parking resets the connection and the revival connects before the waiting prompt; a job takes the device from an idle one", AcpRemoteCheck::parkAndRevival);
        check("a task made without the setting is never connected on its own; turning it on later connects; an agent without a native app ignores the feature", AcpRemoteCheck::settingAndHarness);
        check("the setting survives a restart; the connection does not", AcpRemoteCheck::restart);
        check("a Claude session link is in no event, snapshot or state file, wherever it comes from", AcpRemoteCheck::linksStayOut);
        check("trailing words after a phone turn are not a turn of the app; later unsolicited work is, and a close ends it", AcpRemoteCheck::trailingWordsAndClose);
        check("a command named remote-control that only mentions claude.ai/code is not the adapter's; a conversation used in the Claude app is never deleted as empty, and the phone shows what was written there", AcpRemoteCheck::appUseIsUse);
        check("a Claude session link is in no record, whichever way it came: an error message, a host spelling in capitals, the adapter's own log lines (also split in two reads)", AcpRemoteCheck::linksInEveryRecord);
        check("a connection that never answered is not off until the adapter has been asked to disconnect and said so", AcpRemoteCheck::unconfirmedConnectionIsNotOff);
        check("a Stop that does not end the app's turn (a tool runs on) stops the adapter for good; the prompts the phone queued are settled when the adapter ends in the app's turn", AcpRemoteCheck::stopThatDoesNotStopAndTheQueue);
        check("an unconfirmed connection keeps the app's turns recognised and the phone from writing, and the task from being deleted as empty", AcpRemoteCheck::unconfirmedConnectionFencesTheApp);
        check("a stopped app turn with no tool running is not over until its result comes: quiet alone does not end it, the deadline stops the adapter", AcpRemoteCheck::stoppedTurnWithNoToolAndNoResult);
        check("a Claude session link split across two chunks is scrubbed in the transcript, where the chunks are joined", AcpRemoteCheck::aSplitLinkIsScrubbedInTheTranscript);
        check("the adapter's command typed as a message is refused (use the switch); a task that parked while connected is never deleted as empty; a result with work behind it is not the end of the app's turn", AcpRemoteCheck::oneEntryPointAndTheRetiredFence);
        check("a prompt that waits while a connect times out does not go before the disconnect; a disconnect that cannot be told parks the adapter", AcpRemoteCheck::reconcileAheadOfAWaitingPrompt);
        check("a link split across two deltas of a command's output is cut in the later one", AcpRemoteCheck::aSplitLinkInTerminalOutput);
        check("the reserved command is read as the adapter reads it (any white space, any non-name character after it)", AcpRemoteCheck::theReservedCommandIsReadAsTheAdapterReadsIt);
        check("a connect is fenced (the task is not an empty one) before the call goes out, also across a restart", AcpRemoteCheck::aConnectIsFencedBeforeItGoesOut);
        check("a link cut inside its path, or in a stream whose memory was dropped among 300 others, or in command output of interleaved tools, is cut in every record", AcpRemoteCheck::aLinkSplitInThePathOrAmongManyStreams);
        check("a connect that never answered and could not be disconnected is contained: the waiting prompt is settled with a reason, never sent on that adapter", AcpRemoteCheck::anUnconfirmedConnectIsContainedNotSharedWithAWaitingPrompt);
        check("a link continued after its stream was dropped with the eviction record full is still cut", AcpRemoteCheck::aLinkSplitAfterTheEvictionRecordIsFull);
        check("a stall's cancel forgets a result seen before it, as Stop does", AcpRemoteCheck::aStallCancelForgetsAResultSeenBeforeIt);
        check("a result seen before Stop does not end the turn, and the closing of a tool after the result does not undo it", AcpRemoteCheck::aResultBeforeStopDoesNotEndTheTurnAndAToolCloseDoesNotUndoIt);
        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void oneEntryPointAndTheRetiredFence() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        Map<String, Object> typed = phonePrompt(rig, id, "c1", "/remote-control");
        eq(400L, status(typed), "the command as a message is refused: " + typed);
        eq("use_the_switch", typed.get("code"), "with its reason");
        eq(400L, status(phonePrompt(rig, id, "c2", "/remote-control off")), "also with a word after it");
        eq(1, promptsSeen(adapter), "nothing of it reached the adapter: only the host's own call");
        eq(202L, status(phonePrompt(rig, id, "c3", "tell me about /remote-control in words")), "a message that only mentions it is an ordinary one");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        // a result with work behind it (a background follow-up) is not the end
        said(adapter, "user_message_chunk", "start something");
        rig.waitState(id, "running");
        adapter.update(usageWithCost());
        Thread.sleep(300);
        rig.advance(rig.config.remoteSettleMillis / 2);
        said(adapter, "agent_message_chunk", "and now the follow-up");
        Thread.sleep(300);
        rig.advance(rig.config.remoteSettleMillis / 2 + 500);
        Thread.sleep(300);
        eq("running", rig.state(id), "work after the result keeps the turn: a cost alone is not the end");
        finish(rig, adapter);
        rig.waitState(id, "idle");
        // parked while connected: the app may have written to it while it left, unseen: never taken for an empty task
        eq(Boolean.TRUE, Boolean.valueOf(rig.broker.yieldDevice(5000)), "a job takes the device from the idle task");
        rig.waitState(id, "parked");
        waitFor(() -> rig.broker.session(id).claimDelete(true) != null, 3000, "refused");
        eq(Boolean.TRUE, remote(rig, id).get("used"), "it is marked used when its connection left");
    }

    private static void reconcileAheadOfAWaitingPrompt() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        adapter.expect("session/prompt", 3000); // the call: never answered
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "the phone's prompt waits for the call");
        rig.advance(rig.config.remoteOpMillis + 1000);
        Map<String, Object> off = adapter.expect("session/prompt", 3000);
        eq("/remote-control off", textOf(off), "the disconnect goes ahead of the waiting prompt");
        Thread.sleep(300);
        eq(2, promptsSeen(adapter), "the prompt has not gone");
        answer(adapter, off, "Remote Control is off. Run /remote-control to reconnect.");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("hello", textOf(turn), "now it goes");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        // a disconnect nobody answers: the adapter is stopped and confirmed, so the unknown connection dies with it
        Rig other = rig();
        other.config.idleParkMillis = 100_000_000L;
        Fake silent = new Fake(true);
        String oid = create(other, silent, true);
        waitFor(() -> silent.methods.contains("session/new"), 5000, "session/new");
        offer(silent);
        silent.expect("session/prompt", 3000); // the call
        other.advance(other.config.remoteOpMillis + 1000);
        silent.expect("session/prompt", 3000); // the disconnect: never answered either
        other.advance(other.config.remoteOpMillis + 1000);
        other.waitState(oid, "parked");
        waitFor(() -> silent.stops > 0, 5000, "the adapter was stopped");
    }

    private static void aSplitLinkInTerminalOutput() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "run it")), "a prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "run", "kind", "execute", "status", "in_progress");
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", AcpJson.object("terminal_output_delta", AcpJson.object("terminal_id", "term1", "data", "see https://claude.ai/co")));
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", AcpJson.object("terminal_output_delta", AcpJson.object("terminal_id", "term1", "data", "de/session_TERMSECRET1 done")));
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        String raw = AcpJson.write(rig.events(id));
        ok(!raw.contains("session_TERMSECRET1"), "a link split across two deltas of a command's output is not in the raw events: " + raw);
        ok(raw.contains("[Claude session link]"), "it is cut where it continues");
    }

    private static List<Object> typed(String text) { return Arrays.<Object>asList(AcpJson.object("type", "text", "text", text)); }

    private static void theReservedCommandIsReadAsTheAdapterReadsIt() throws Exception {
        String[] commands = {"/remote-control", "  /remote-control", "\r\n/remote-control off", "\u00a0/remote-control", "\ufeff/remote-control", "\u2003/remote-control x", "/remote-control\r\noff", "/remote-control\u000boff",
            "/remote-control\fon", "/remote-control:x", "/remote-control/x", "/remote-control\u00e9", "/remote-control "};
        for (String text : commands) ok(AcpNative.isCommand(typed(text)), "reserved: " + AcpJson.write(text));
        String[] others = {"/remote-controls", "/remote-control-x", "/remote-control_x", "/remote-control2", "tell me about /remote-control", "remote-control", "//remote-control", ""};
        for (String text : others) ok(!AcpNative.isCommand(typed(text)), "an ordinary message: " + AcpJson.write(text));
        ok(!AcpNative.isCommand(Arrays.<Object>asList(AcpJson.object("type", "text", "text", "/remote-control"), AcpJson.object("type", "text", "text", "more"))), "two blocks are not the command");
    }

    private static void aConnectIsFencedBeforeItGoesOut() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        adapter.expect("session/prompt", 3000); // the call: not answered
        AcpBroker.Reply kept = rig.broker.session(id).claimDelete(true);
        ok(kept != null && kept.status == 409 && "not_empty".equals(kept.body.get("code")), "a task whose connect is out is not an empty one: " + kept);
        rig.broker.stop(); // the host dies with the call open
        Rig again = new Rig(rig);
        AcpBroker.Reply afterRestart = again.broker.session(id).claimDelete(true);
        ok(afterRestart != null && afterRestart.status == 409, "and not after a restart either, when the Claude app may have written in it: " + afterRestart);
    }

    private static void aLinkSplitInThePathOrAmongManyStreams() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "go")), "a prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        // a link cut inside its path, in three pieces
        for (String piece : new String[] {"here: https://claude.ai/code/ses", "sion_MIDSECRET2", "THIRDSECRET3 and done"}) {
            update(adapter, "sessionUpdate", "agent_message_chunk", "messageId", "P", "content", AcpJson.object("type", "text", "text", piece));
        }
        // a stream left open while more than 256 others end inside the start of a link: its memory is dropped, and its next piece is cut anyway
        update(adapter, "sessionUpdate", "agent_message_chunk", "messageId", "A", "content", AcpJson.object("type", "text", "text", "see https://claude.ai/co"));
        for (int i = 0; i < 300; i++) update(adapter, "sessionUpdate", "agent_thought_chunk", "messageId", "m" + i, "content", AcpJson.object("type", "text", "text", "claude.ai/c"));
        update(adapter, "sessionUpdate", "agent_message_chunk", "messageId", "A", "content", AcpJson.object("type", "text", "text", "de/session_FARSECRET4 end"));
        // command output: two tools take turns; each tool's deltas join across its own terminals
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "a", "kind", "execute", "status", "in_progress");
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t2", "title", "b", "kind", "execute", "status", "in_progress");
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", AcpJson.object("terminal_output", AcpJson.object("terminal_id", "x", "data", "https://claude.ai/co")));
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t2", "_meta", AcpJson.object("terminal_output_delta", AcpJson.object("terminal_id", "y", "data", "harmless")));
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", AcpJson.object("terminal_output_delta", AcpJson.object("terminal_id", "z", "data", "de/session_TOOLSECRET5 ok")));
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        String raw = AcpJson.write(rig.events(id));
        for (String secret : new String[] {"MIDSECRET2", "THIRDSECRET3", "FARSECRET4", "TOOLSECRET5"}) ok(!raw.contains(secret), secret + " is not in the raw events");
        ok(raw.contains("harmless"), "what is not a link is kept");
        String served = AcpJson.write(rig.call("GET", "/v1/acp/sessions/" + id + "/transcript", null));
        for (String secret : new String[] {"MIDSECRET2", "THIRDSECRET3", "FARSECRET4", "TOOLSECRET5"}) ok(!served.contains(secret), secret + " is not in the transcript");
    }

    /** Every event of the session, all pages (the rig's own events() reads the first 1000). */
    private static String everyEvent(Rig rig, String id) {
        StringBuilder all = new StringBuilder();
        long after = 0;
        while (true) {
            List<Object> items = AcpJson.list(rig.call("GET", "/v1/acp/sessions/" + id + "/events?after=" + after + "&limit=1000", null).get("events"));
            if (items.isEmpty()) return all.toString();
            for (Object item : items) { all.append(AcpJson.write(item)); after = AcpJson.integer(AcpJson.map(item).get("seq")); }
        }
    }

    private static void anUnconfirmedConnectIsContainedNotSharedWithAWaitingPrompt() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L;
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        adapter.expect("session/prompt", 3000); // the call: never answered
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "the phone's prompt waits");
        rig.advance(rig.config.remoteOpMillis + 1000);
        Map<String, Object> off = adapter.expect("session/prompt", 3000);
        eq("/remote-control off", textOf(off), "the disconnect goes first");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", off.get("id"), "error", AcpJson.object("code", AcpJson.num(-32600), "message", "Remote Control can't be changed while Claude is working. Try again when the turn ends.")));
        waitFor(() -> adapter.stops > 0, 5000, "the adapter, the only place the connection can be, is stopped");
        Thread.sleep(300);
        eq(2, promptsSeen(adapter), "the phone's prompt never reached it");
        String events = AcpJson.write(rig.events(id));
        ok(events.contains("this message was not sent"), "the prompt is settled with a reason that says it was not sent: " + events);
        eq("parked", rig.state(id), "and the task rests parked, nothing queued");
        Thread.sleep(500);
        eq(1L, adapter.methods.stream().filter(m -> m.equals("session/new")).count(), "no adapter was started for it again");
        eq("parked", rig.state(id), "still parked");
        AcpBroker.Reply kept = rig.broker.session(id).claimDelete(true);
        ok(kept != null && kept.status == 409, "and the task is not taken for an empty one: " + kept);
    }

    private static void aLinkSplitAfterTheEvictionRecordIsFull() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "go")), "a prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        for (int i = 0; i < 4500; i++) update(adapter, "sessionUpdate", "agent_thought_chunk", "messageId", "f" + i, "content", AcpJson.object("type", "text", "text", "claude.ai/c")); // more drops than the record can name
        update(adapter, "sessionUpdate", "agent_message_chunk", "messageId", "B", "content", AcpJson.object("type", "text", "text", "see https://claude.ai/co"));
        for (int i = 0; i < 300; i++) update(adapter, "sessionUpdate", "agent_thought_chunk", "messageId", "g" + i, "content", AcpJson.object("type", "text", "text", "claude.ai/c"));
        update(adapter, "sessionUpdate", "agent_message_chunk", "messageId", "B", "content", AcpJson.object("type", "text", "text", "de/session_SATSECRET6 end"));
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        ok(!everyEvent(rig, id).contains("SATSECRET6"), "a link continued after its stream was dropped with the record full is cut in every live event");
        ok(!AcpJson.write(rig.call("GET", "/v1/acp/sessions/" + id + "/transcript", null)).contains("SATSECRET6"), "and in the transcript");
    }

    private static void aStallCancelForgetsAResultSeenBeforeIt() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 5000;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "work");
        rig.waitState(id, "running");
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "build", "kind", "execute", "status", "in_progress");
        adapter.update(usageWithCost()); // a result while a tool still runs
        Thread.sleep(300);
        rig.advance(rig.config.stallMillis + 1000); // silence: the stall cancels the turn
        adapter.expect("session/cancel", 3000);
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed");
        Thread.sleep(300);
        rig.advance(rig.config.remoteSettleMillis + 1000);
        Thread.sleep(300);
        ok(!hostTypes(rig, id).contains("native_turn_ended"), "the result seen before the cancel is not the end of the turn: " + hostTypes(rig, id));
        rig.advance(rig.config.cancelGraceMillis + 1000);
        rig.waitState(id, "parked");
        ok(hostTypes(rig, id).contains("cancel_forced"), "no result after the cancel: the adapter was stopped for good");
    }

    private static void aResultBeforeStopDoesNotEndTheTurnAndAToolCloseDoesNotUndoIt() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "work");
        rig.waitState(id, "running");
        adapter.update(usageWithCost());
        Thread.sleep(300);
        eq(202L, status(rig.rpc(id, AcpCoreCheck.cancelFrame())), "Stop after a result");
        adapter.expect("session/cancel", 3000);
        rig.advance(rig.config.remoteSettleMillis + 1000);
        Thread.sleep(300);
        eq("running", rig.state(id), "only a result that comes after the Stop ends it");
        finish(rig, adapter);
        rig.waitState(id, "idle");
        // the result comes before the adapter closes the tool that was running: closing it is not more work
        Rig other = rig();
        other.config.stallMillis = 100_000_000L;
        Fake second = new Fake(true);
        String oid = connected(other, second);
        said(second, "user_message_chunk", "work");
        other.waitState(oid, "running");
        update(second, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "build", "kind", "execute", "status", "in_progress");
        second.update(usageWithCost());
        update(second, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed");
        Thread.sleep(300);
        other.advance(other.config.remoteSettleMillis + 1000);
        other.waitState(oid, "idle");
        ok(hostTypes(other, oid).contains("native_turn_ended"), "it ended by its result, not by 120 s of quiet: " + hostTypes(other, oid));
    }

    private static void check(String name, Check body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failed++;
            StringBuilder text = new StringBuilder(String.valueOf(error));
            for (StackTraceElement at : error.getStackTrace()) if (at.getClassName().contains("AcpRemoteCheck")) { text.append(" at ").append(at.getMethodName()).append(':').append(at.getLineNumber()); break; }
            System.out.println("FAIL " + name + "\t" + text.toString().replace('\n', ' ').replace('\t', ' '));
        }
    }

    // --- scaffolding ----------------------------------------------------------------------------------------------------------------

    private static Rig rig() throws Exception {
        Rig rig = new Rig(1);
        rig.launcher.wired.add("claude");
        rig.config.remoteOfferWaitMillis = 4000; // a start waits this long (real time) for the advertisement; the checks send it at once
        return rig;
    }

    private static String create(Rig rig, Fake adapter, boolean wanted) {
        rig.launcher.prepare(adapter);
        Map<String, Object> body = AcpJson.object("harness", "claude");
        body.put("features", AcpJson.object("continue_native", wanted));
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", body);
        eq(201L, AcpJson.integer(made.get("_status")), "create: " + made);
        return (String) made.get("id");
    }

    private static void update(Fake adapter, Object... pairs) {
        Map<String, Object> update = AcpJson.object(pairs);
        adapter.update(update);
    }

    private static void offer(Fake adapter) {
        List<Object> commands = new ArrayList<>();
        commands.add(AcpJson.object("name", "compact", "description", "Compact the conversation"));
        commands.add(AcpJson.object("name", "remote-control", "description", DESCRIPTION, "input", AcpJson.object("hint", "[session name | off]")));
        update(adapter, "sessionUpdate", "available_commands_update", "availableCommands", commands);
    }

    private static void said(Fake adapter, String kind, String text) {
        update(adapter, "sessionUpdate", kind, "content", AcpJson.object("type", "text", "text", text));
    }

    private static String textOf(Map<String, Object> frame) {
        List<Object> blocks = AcpJson.list(AcpJson.map(frame.get("params")).get("prompt"));
        return blocks.size() == 1 ? AcpJson.str(AcpJson.map(blocks.get(0)), "text") : "(" + blocks.size() + " blocks)";
    }

    /** The adapter answers a /remote-control call the way the real one does: one message chunk, then the prompt's answer. */
    private static void answer(Fake adapter, Map<String, Object> frame, String words) {
        said(adapter, "agent_message_chunk", words);
        adapter.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
    }

    private static Map<String, Object> remote(Rig rig, String id) { return AcpJson.map(rig.snapshot(id).get("remote_control")); }

    private static String rcState(Rig rig, String id) { return AcpJson.str(remote(rig, id), "state"); }

    private static String writer(Rig rig, String id) { return AcpJson.str(remote(rig, id), "writer"); }

    private static void waitRc(Rig rig, String id, String want) throws InterruptedException {
        waitFor(() -> want.equals(rcState(rig, id)), 5000, "remote_control " + want + " (it is " + remote(rig, id) + ")");
    }

    /** A connected task: created with the setting, advertised, answered. */
    private static String connected(Rig rig, Fake adapter) throws Exception {
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(call), "the call");
        answer(adapter, call, ACTIVE);
        waitRc(rig, id, "connected");
        rig.waitState(id, "idle");
        rig.advance(rig.config.remoteSettleMillis + 1000); // the tail of the call's own answer is not a turn of the app: after the settle time, what the adapter says unasked is
        return id;
    }

    private static Map<String, Object> notification(String method, Object... pairs) {
        return AcpJson.object("jsonrpc", "2.0", "method", method, "params", AcpJson.object(pairs));
    }

    private static Map<String, Object> setting(Rig rig, String id, boolean on) { return rig.rpc(id, notification("_phoneagent/remote_control", "enabled", on)); }

    private static long status(Map<String, Object> reply) { return AcpJson.integer(reply.get("_status")); }

    private static Map<String, Object> phonePrompt(Rig rig, String id, String rpcId, String text) { return rig.rpc(id, AcpCoreCheck.promptFrame(rpcId, text)); }

    private static int promptsSeen(Fake adapter) {
        int n = 0;
        for (String method : adapter.methods) if (method.equals("session/prompt")) n++;
        return n;
    }

    private static List<String> hostTypes(Rig rig, String id) { return rig.hostTypes(id); }

    private static Map<String, Object> usageWithCost() {
        return AcpJson.object("sessionUpdate", "usage_update", "used", AcpJson.num(900), "size", AcpJson.num(200000), "cost", AcpJson.object("amount", AcpJson.num(0.01), "currency", "USD"));
    }

    /** The adapter sends the turn's result (a usage update with a cost); the turn of the app is over when nothing more follows it for the settle time (a result with work behind it is not the end). */
    private static void finish(Rig rig, Fake adapter) throws Exception {
        adapter.update(usageWithCost());
        Thread.sleep(300);
        rig.advance(rig.config.remoteSettleMillis + 1000);
    }

    // --- the checks ----------------------------------------------------------------------------------------------------------------

    private static void connects() throws Exception {
        Rig rig = rig();
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        eq("waiting", rcState(rig, id), "before the adapter offers it");
        eq(Boolean.TRUE, remote(rig, id).get("wanted"), "the setting");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(call), "the adapter's own command, nothing else");
        eq("s-1", AcpJson.map(call.get("params")).get("sessionId"), "for the session");
        eq("connecting", rcState(rig, id), "while the call is open");
        answer(adapter, call, ACTIVE);
        waitRc(rig, id, "connected");
        rig.waitState(id, "idle");
        eq("phone", writer(rig, id), "the phone writes");
        String log = AcpJson.write(rig.events(id)) + rig.text(id, "state.json") + AcpJson.write(rig.snapshot(id));
        ok(!log.contains("SECRETLINK") && !log.contains("claude.ai/code/session") && !log.contains("Remote Control is active"), "the answer is read and never shown: " + log);
        List<String> types = hostTypes(rig, id);
        ok(types.contains("remote_control") && !types.contains("native_turn_started"), "host events " + types);
        eq(1, promptsSeen(adapter), "one prompt, the call, and no model turn");
        Map<String, Object> list = rig.call("GET", "/v1/acp/harnesses", null);
        boolean listed = false;
        for (Object item : AcpJson.list(list.get("harnesses"))) if ("claude".equals(AcpJson.str(AcpJson.map(item), "name"))) listed = Boolean.TRUE.equals(AcpJson.map(item).get("continue_native"));
        ok(listed, "the harness list says claude can continue in its own app");
    }

    private static void neverBlind() throws Exception {
        Rig rig = rig();
        rig.config.remoteOfferWaitMillis = 300;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        rig.waitState(id, "idle");
        Thread.sleep(600);
        eq(0, promptsSeen(adapter), "nothing is sent to an adapter that did not advertise the command");
        eq("waiting", rcState(rig, id), "before any turn: waiting");
        // a user's own command of the same name, without the adapter's words, is not the adapter's
        update(adapter, "sessionUpdate", "available_commands_update", "availableCommands", Arrays.<Object>asList(AcpJson.object("name", "remote-control", "description", "My own skill")));
        Thread.sleep(300);
        eq(0, promptsSeen(adapter), "a command that is not the adapter's own is not used");
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "the phone's prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("hello", textOf(turn), "only the phone's words reach the agent");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        rig.advance(5000);
        eq("unavailable", rcState(rig, id), "after a turn that never brought it");
        eq(1, promptsSeen(adapter), "still only the phone's prompt");
        // offered later (the adapter lists its own command after the first turn): connects then
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(call), "now it is offered");
        answer(adapter, call, ACTIVE);
        waitRc(rig, id, "connected");
    }

    private static void failuresKeepTheTaskUsable() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L; // the clock jumps in this check; an idle park is not what it is about
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        answer(adapter, call, "Could not start Remote Control: Remote Control requires a claude.ai subscription. See https://claude.ai/code/session_REASONLINK for details.");
        waitRc(rig, id, "not_connected");
        String reason = AcpJson.str(remote(rig, id), "reason");
        ok(reason != null && reason.startsWith("Remote Control requires a claude.ai subscription") && !reason.contains("REASONLINK"), "the reason, without the link: " + reason);
        rig.waitState(id, "idle");
        ok(hostTypes(rig, id).contains("remote_control"), "said in the log");
        // the task is usable
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "a prompt is accepted");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("hello", textOf(turn), "and reaches the agent");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        Thread.sleep(300);
        eq(2, promptsSeen(adapter), "not tried again by itself");
        eq("not_connected", rcState(rig, id), "still said");
        // turning it on again tries again; words nobody knows are a failure, never a guess
        eq(202L, status(setting(rig, id, true)), "on again");
        Map<String, Object> again = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(again), "tried again");
        answer(adapter, again, "Something else entirely.");
        waitRc(rig, id, "not_connected");
        ok(String.valueOf(AcpJson.str(remote(rig, id), "reason")).contains("does not know"), "unknown words: " + remote(rig, id));
        // no answer in time
        eq(202L, status(setting(rig, id, true)), "on once more");
        Map<String, Object> silent = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(silent), "third try");
        rig.advance(rig.config.remoteOpMillis + 1000);
        waitFor(() -> String.valueOf(AcpJson.str(remote(rig, id), "reason")).contains("did not answer in time"), 5000, "the timeout: " + remote(rig, id));
        eq("not_connected", rcState(rig, id), "no answer is Not connected");
        eq("idle", rig.state(id), "and the task is idle and usable");
    }

    private static void busyIsAskedAgain() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", call.get("id"), "error", AcpJson.object("code", AcpJson.num(-32600), "message", "Remote Control can't be changed while Claude is working. Try again when the turn ends.")));
        rig.waitState(id, "idle");
        waitFor(() -> !"connecting".equals(rcState(rig, id)), 5000, "the call ended");
        eq("waiting", rcState(rig, id), "not a failure: Claude was working");
        rig.advance(11_000);
        Map<String, Object> again = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(again), "asked again later");
        answer(adapter, again, ACTIVE);
        waitRc(rig, id, "connected");
    }

    private static void callTailIsNotATurn() throws Exception {
        Rig rig = rig();
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        answer(adapter, call, ACTIVE);
        waitRc(rig, id, "connected");
        said(adapter, "agent_message_chunk", "a word of the answer that came after its response");
        Thread.sleep(400);
        eq("idle", rig.state(id), "the call's own tail is not a turn of the app");
        ok(!hostTypes(rig, id).contains("native_turn_started"), "no native turn: " + hostTypes(rig, id));
    }

    private static void promptWaitsForTheCall() throws Exception {
        Rig rig = rig();
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "accepted while the call is open");
        Thread.sleep(400);
        eq(1, promptsSeen(adapter), "the prompt waits: the adapter has seen only the call");
        eq("queued", rig.state(id), "waiting, the phone sees it queued");
        answer(adapter, call, ACTIVE);
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("hello", textOf(turn), "it goes out after the call");
        waitRc(rig, id, "connected");
        eq("running", rig.state(id), "and runs");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
    }

    private static void nativeTurnIsNeverIdle() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "typed in the Claude app");
        rig.waitState(id, "running");
        eq("claude", writer(rig, id), "the app has the turn");
        eq(Boolean.TRUE, Boolean.valueOf(hostTypes(rig, id).contains("native_turn_started")), "said in the log");
        said(adapter, "agent_message_chunk", "working on it");
        // far beyond the idle park of 10 s and the connected one: still running, never parked, the adapter not stopped
        for (int i = 0; i < 8; i++) { rig.advance(9000); said(adapter, "agent_thought_chunk", "still"); }
        eq("running", rig.state(id), "never idle while the app's turn runs");
        eq(0, adapter.stops, "never stopped");
        ok(!rig.broker.yieldDevice(0), "a job cannot take the device from the turn");
        eq("running", rig.state(id), "still running after a job asked");
        // the phone only watches
        Map<String, Object> refused = phonePrompt(rig, id, "p1", "can I?");
        eq(409L, status(refused), "a prompt is refused"); eq("handed_off", refused.get("code"), "with its reason");
        eq(409L, status(rig.rpc(id, AcpCoreCheck.setMode("m1", "default"))), "so is a setting");
        eq(409L, status(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "s1", "method", "_session/steering", "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", "x")))))), "and steering");
        // Stop reaches the adapter
        eq(202L, status(rig.rpc(id, AcpCoreCheck.cancelFrame())), "Stop is accepted");
        adapter.expect("session/cancel", 3000);
        finish(rig, adapter); // the result says the stopped turn is over (after the settle time); nothing else does
        rig.waitState(id, "idle");
        eq("phone", writer(rig, id), "the phone writes again");
        eq(202L, status(phonePrompt(rig, id, "p2", "now me")), "and its prompt is accepted");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("now me", textOf(turn), "and reaches the agent");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
    }

    private static String adapterLog(Rig rig, String id) {
        try {
            return rig.text(id, "adapter.log");
        } catch (java.io.IOException none) {
            return "";
        }
    }

    private static void appUseIsUse() throws Exception {
        // a look-alike: the name and the domain, but not the adapter's own words
        Rig lookalike = rig();
        lookalike.config.remoteOfferWaitMillis = 300;
        Fake plain = new Fake(true);
        String lid = create(lookalike, plain, true);
        lookalike.waitState(lid, "idle");
        update(plain, "sessionUpdate", "available_commands_update", "availableCommands", Arrays.<Object>asList(AcpJson.object("name", "remote-control", "description", "Deploys the site to claude.ai/code on Fridays", "input", AcpJson.object("hint", "[session name | off]"))));
        Thread.sleep(600);
        eq(0, promptsSeen(plain), "a skill that only mentions the domain is never run as the adapter's command");
        eq("waiting", rcState(lookalike, lid), "and nothing is connected");
        Rig plainRig = rig();
        Fake plainAdapter = new Fake(true);
        String pid = create(plainRig, plainAdapter, false);
        plainRig.waitState(pid, "idle");
        AcpSession plainSession = plainRig.broker.session(pid);
        ok(plainSession.claimDelete(true) == null, "an empty task made without the setting can be deleted as empty");
        plainSession.releaseDelete();
        // the app's first message
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        AcpSession session = rig.broker.session(id);
        AcpBroker.Reply kept = session.claimDelete(true);
        ok(kept != null && kept.status == 409 && "not_empty".equals(kept.body.get("code")), "a task the Claude app can still write in is kept, not deleted as empty: " + kept);
        said(adapter, "user_message_chunk", "first words, written in the Claude app");
        rig.waitState(id, "running");
        finish(rig, adapter);
        rig.waitState(id, "idle");
        AcpBroker.Reply refused = session.claimDelete(true);
        ok(refused != null && refused.status == 409 && "not_empty".equals(refused.body.get("code")), "a conversation the app wrote in is kept: " + refused);
        eq(Boolean.TRUE, remote(rig, id).get("used"), "and the snapshot says it was used");
        String events = AcpJson.write(rig.events(id));
        ok(events.contains("phoneagent/native_user"), "the host marks the message as the app's, for the phone to show");
        rig.broker.stop();
        Rig again = new Rig(rig);
        AcpBroker.Reply afterRestart = again.broker.session(id).claimDelete(true);
        ok(afterRestart != null && afterRestart.status == 409, "also after a restart: " + afterRestart);
    }

    private static void linksInEveryRecord() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "a prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", turn.get("id"), "error", AcpJson.object("code", AcpJson.num(-32603), "message", "Remote Control failed: HTTPS://CLAUDE.AI/CODE/session_ERRORLINK1 expired")));
        rig.waitState(id, "idle");
        said(adapter, "agent_message_chunk", "see Https://Claude.AI/code/session_CAPITALS2 now");
        adapter.stderr.write("remote control failed for https://claude.ai/code/session_STDERRLINK3 at once\n");
        adapter.stderr.write("and split https://claude.ai/co");
        Thread.sleep(150);
        adapter.stderr.write("de/session_SPLITLINK4 here\n");
        waitFor(() -> adapterLog(rig, id).contains("here"), 5000, "the adapter's own log has the lines");
        Thread.sleep(300);
        String everything = AcpJson.write(rig.events(id)) + rig.text(id, "state.json") + AcpJson.write(rig.snapshot(id)) + rig.text(id, "adapter.log");
        for (String leaked : new String[] {"session_ERRORLINK1", "session_CAPITALS2", "session_STDERRLINK3", "session_SPLITLINK4"}) ok(!everything.toUpperCase().contains(leaked.toUpperCase()), leaked + " is in a record");
        ok(everything.contains("[Claude session link]"), "and the places it was are marked");
    }

    private static void unconfirmedConnectionIsNotOff() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        adapter.expect("session/prompt", 3000); // the call: never answered
        rig.advance(rig.config.remoteOpMillis + 1000);
        waitRc(rig, id, "not_connected");
        // Claude Code may have connected after the time ran out: the host asks it to disconnect by itself, and the phone's prompt waits for that
        Map<String, Object> off = adapter.expect("session/prompt", 3000);
        eq("/remote-control off", textOf(off), "the adapter is asked to disconnect without anyone asking");
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "the phone's prompt is accepted");
        Thread.sleep(300);
        eq(2, promptsSeen(adapter), "and waits for the disconnect: the call and the disconnect are all that went out");
        answer(adapter, off, "Remote Control is off. Run /remote-control to reconnect.");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        eq("hello", textOf(turn), "then the phone's prompt goes");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        eq("not_connected", rcState(rig, id), "the task says Not connected, as before: the clean-up does not make it Off or try again by itself");
        eq(202L, status(setting(rig, id, false)), "a user's Off now");
        eq("off", rcState(rig, id), "has nothing left to disconnect");
    }

    private static void unconfirmedConnectionFencesTheApp() throws Exception {
        Rig rig = rig();
        rig.config.idleParkMillis = 100_000_000L;
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, true);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        adapter.expect("session/prompt", 3000); // the call: not answered yet
        eq(202L, status(setting(rig, id, false)), "Off while the call is in flight");
        eq("turning_off", rcState(rig, id), "not off: the call may still bring the connection up");
        eq(202L, status(setting(rig, id, true)), "On again");
        rig.advance(rig.config.remoteOpMillis + 1000);
        waitRc(rig, id, "not_connected");
        // the clean-up call is refused (Claude is working): the connection stays unconfirmed, and the app writes
        Map<String, Object> off = adapter.expect("session/prompt", 3000);
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", off.get("id"), "error", AcpJson.object("code", AcpJson.num(-32600), "message", "Remote Control can't be changed while Claude is working. Try again when the turn ends.")));
        Thread.sleep(300);
        said(adapter, "user_message_chunk", "written in the Claude app after the connect timed out");
        waitFor(() -> "claude".equals(writer(rig, id)), 5000, "the app's turn is recognised on an unconfirmed connection");
        eq(409L, status(phonePrompt(rig, id, "p1", "no")), "and the phone does not write");
        AcpBroker.Reply kept = rig.broker.session(id).claimDelete(true);
        ok(kept != null && kept.status == 409, "an unconfirmed connection keeps the task from being deleted as empty: " + kept);
    }

    private static void stoppedTurnWithNoToolAndNoResult() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "think for a long time");
        rig.waitState(id, "running");
        said(adapter, "agent_thought_chunk", "thinking");
        eq(202L, status(rig.rpc(id, AcpCoreCheck.cancelFrame())), "Stop");
        adapter.expect("session/cancel", 3000);
        rig.advance(rig.config.nativeQuietMillis); // long silent, no tool: before, this alone ended it
        Thread.sleep(300);
        ok(!"idle".equals(rig.state(id)), "quiet is not the result: the adapter may have ignored the cancel and still be working (" + rig.state(id) + ")");
        rig.waitState(id, "parked");
        ok(hostTypes(rig, id).contains("cancel_forced"), "no result by the deadline: the adapter was stopped for good");
    }

    private static void aSplitLinkIsScrubbedInTheTranscript() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "hello")), "a prompt");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        said(adapter, "agent_message_chunk", "the link is https://claude.ai/co");
        said(adapter, "agent_message_chunk", "de/session_SPLITCHUNKS9 and that is all");
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        Map<String, Object> transcript = rig.call("GET", "/v1/acp/sessions/" + id + "/transcript", null);
        String served = AcpJson.write(transcript);
        ok(served.contains("that is all"), "the merged message is there: " + served);
        ok(!served.contains("session_SPLITCHUNKS9"), "a link split across two chunks is not in the transcript: " + served);
        String raw = AcpJson.write(rig.events(id));
        ok(!raw.contains("session_SPLITCHUNKS9"), "nor in the raw events a phone follows, where each fragment is shown as it came: " + raw);
        ok(raw.contains("[Claude session link]"), "the part after the break is cut there");
    }

    private static void stopThatDoesNotStopAndTheQueue() throws Exception {
        // a Stop while a tool runs on: not over, so the adapter is stopped for good when the grace is out
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "run a long thing");
        rig.waitState(id, "running");
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "build", "kind", "execute", "status", "in_progress");
        Thread.sleep(300);
        eq(202L, status(rig.rpc(id, AcpCoreCheck.cancelFrame())), "Stop is accepted");
        adapter.expect("session/cancel", 3000);
        rig.advance(rig.config.cancelGraceMillis / 2);
        Thread.sleep(300);
        eq("running", rig.state(id), "a tool still runs and no result came: the turn is not over, the gate is kept");
        eq(202L, status(rig.rpc(id, AcpCoreCheck.cancelFrame())), "a second Stop");
        rig.advance(rig.config.cancelGraceMillis / 2 + 1000); // the first Stop's deadline stands: a repeat does not move it
        rig.waitState(id, "parked");
        ok(hostTypes(rig, id).contains("cancel_forced"), "the adapter was stopped for good: " + hostTypes(rig, id));
        waitFor(() -> adapter.stops > 0, 5000, "the adapter's process tree is stopped");
        // the adapter ends in the app's turn with a prompt of the phone's waiting behind a phone turn: it is settled, not stranded
        Rig other = rig();
        other.config.stallMillis = 100_000_000L;
        Fake second = new Fake(true);
        String oid = connected(other, second);
        eq(202L, status(phonePrompt(other, oid, "p1", "first")), "the phone's turn");
        Map<String, Object> first = second.expect("session/prompt", 3000);
        other.waitState(oid, "running");
        eq(Boolean.TRUE, phonePrompt(other, oid, "p2", "second").get("queued"), "a second prompt queues");
        said(second, "user_message_chunk", "typed in the Claude app meanwhile");
        Thread.sleep(200);
        second.reply(first.get("id"), AcpJson.object("stopReason", "end_turn"));
        waitFor(() -> "claude".equals(writer(other, oid)), 5000, "the app's message runs now");
        second.die(1);
        other.waitState(oid, "parked");
        ok(hostTypes(other, oid).contains("queue_dropped"), "the queued prompt is settled: " + hostTypes(other, oid));
        ok(AcpJson.list(other.snapshot(oid).get("send_next")).isEmpty(), "nothing is left in the queue");
    }

    private static void nativeTurnEnds() throws Exception {
        // by its result: the usage update with a cost (the ones in the middle of a turn have none)
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "from the app");
        rig.waitState(id, "running");
        update(adapter, "sessionUpdate", "usage_update", "used", AcpJson.num(500), "size", AcpJson.num(200000));
        Thread.sleep(300);
        eq("running", rig.state(id), "a usage update without a cost is not the end");
        finish(rig, adapter); // the result, and nothing after it for the settle time
        rig.waitState(id, "idle");
        ok(hostTypes(rig, id).contains("native_turn_ended"), "said in the log");
        // by quiet, with no tool running
        said(adapter, "user_message_chunk", "again");
        rig.waitState(id, "running");
        rig.advance(rig.config.nativeQuietMillis - 5000);
        eq("running", rig.state(id), "not yet quiet enough");
        rig.advance(10_000);
        rig.waitState(id, "idle");
        // a tool in progress keeps it going, past the quiet time
        said(adapter, "user_message_chunk", "run a long thing");
        rig.waitState(id, "running");
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t1", "title", "build", "kind", "execute", "status", "in_progress");
        Thread.sleep(300);
        rig.advance(rig.config.nativeQuietMillis + 10_000);
        eq("running", rig.state(id), "a tool in progress keeps the turn");
        update(adapter, "sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed");
        Thread.sleep(300);
        rig.advance(rig.config.nativeQuietMillis + 10_000);
        rig.waitState(id, "idle");
        // by the stall: silent for the stall time
        rig.config.stallMillis = 200_000;
        said(adapter, "user_message_chunk", "hang");
        rig.waitState(id, "running");
        update(adapter, "sessionUpdate", "tool_call", "toolCallId", "t2", "title", "wait", "kind", "execute", "status", "in_progress");
        Thread.sleep(300);
        rig.advance(150_000);
        eq("running", rig.state(id), "silent but below the stall time");
        rig.advance(60_000);
        adapter.expect("session/cancel", 3000);
        Thread.sleep(300);
        eq("running", rig.state(id), "asked to stop, but a tool still runs: not over, the gate is kept");
        rig.advance(rig.config.cancelGraceMillis + 1000);
        rig.waitState(id, "parked");
        ok(hostTypes(rig, id).contains("native_turn_ended") && hostTypes(rig, id).contains("cancel_forced"), "the adapter was stopped for good");
    }

    private static void heldQuestion() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "user_message_chunk", "from the app");
        rig.waitState(id, "running");
        List<Object> options = new ArrayList<>();
        options.add(AcpJson.object("optionId", "allow", "name", "Allow", "kind", "allow_once"));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(5), "method", "session/request_permission",
            "params", AcpJson.object("sessionId", "s-1", "toolCall", AcpJson.object("toolCallId", "t9", "title", "rm"), "options", options)));
        waitFor(() -> AcpJson.list(rig.snapshot(id).get("pending")).size() == 1, 5000, "the question is held");
        Map<String, Object> snapshot = rig.snapshot(id);
        eq(Boolean.TRUE, AcpJson.map(AcpJson.list(snapshot.get("pending")).get(0)).get("handed_off"), "marked as the app's");
        eq("none", snapshot.get("attention"), "the phone is not asked");
        eq("running", snapshot.get("state"), "and the board does not say needs you");
        eq(0, adapter.inbox.size(), "nothing was answered for the user");
        Map<String, Object> answer = AcpJson.object("jsonrpc", "2.0", "id", "a1", "result", AcpJson.object("outcome", AcpJson.object("outcome", "selected", "optionId", "allow")));
        Map<String, Object> refused = rig.rpc(id, answer);
        eq(409L, status(refused), "the phone may not answer"); eq("handed_off", refused.get("code"), "reason");
        // the adapter withdraws it (the app answered first)
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "$/cancel_request", "params", AcpJson.object("requestId", AcpJson.num(5))));
        waitFor(() -> AcpJson.list(rig.snapshot(id).get("pending")).isEmpty(), 5000, "the withdrawn question is gone");
        eq("running", rig.state(id), "the turn goes on");
        // a second one is answered cancelled when the turn ends
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(6), "method", "session/request_permission",
            "params", AcpJson.object("sessionId", "s-1", "toolCall", AcpJson.object("toolCallId", "t10"), "options", options)));
        waitFor(() -> AcpJson.list(rig.snapshot(id).get("pending")).size() == 1, 5000, "held again");
        finish(rig, adapter);
        rig.waitState(id, "idle");
        Map<String, Object> closed = null;
        long until = System.currentTimeMillis() + AcpCoreCheck.ceiling(3000);
        while (closed == null && System.currentTimeMillis() < until) {
            Map<String, Object> frame = adapter.inbox.poll(50, java.util.concurrent.TimeUnit.MILLISECONDS);
            if (frame != null && frame.get("method") == null && frame.get("id") != null && AcpJson.integer(frame.get("id")) == 6) closed = frame;
        }
        ok(closed != null, "the held question was answered when the turn ended");
        eq("cancelled", AcpJson.map(AcpJson.map(closed.get("result")).get("outcome")).get("outcome"), "cancelled, never allowed");
    }

    private static void queuedBehindTheApp() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "first")), "the phone's turn");
        Map<String, Object> first = adapter.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        Map<String, Object> queued = phonePrompt(rig, id, "p2", "second");
        eq(202L, status(queued), "a second prompt queues"); eq(Boolean.TRUE, queued.get("queued"), "queued");
        said(adapter, "user_message_chunk", "typed in the Claude app meanwhile");
        Thread.sleep(200);
        eq("phone", writer(rig, id), "the phone's turn still has it");
        ok(AcpJson.write(rig.events(id)).contains("phoneagent/native_user"), "what was typed in the app is marked as the app's, also while the phone's turn runs (the phone shows it)");
        adapter.reply(first.get("id"), AcpJson.object("stopReason", "end_turn"));
        waitFor(() -> "claude".equals(writer(rig, id)), 5000, "the app's message runs now");
        eq("running", rig.state(id), "never idle in between");
        Thread.sleep(300);
        eq(1, promptsSeen(adapter) - 1, "what the phone queued has not been sent: the call and the first prompt are all");
        eq(409L, status(phonePrompt(rig, id, "p3", "third")), "the phone only watches");
        finish(rig, adapter);
        Map<String, Object> second = adapter.expect("session/prompt", 3000);
        eq("second", textOf(second), "the queued prompt goes next, on the same adapter");
        eq("phone", writer(rig, id), "the phone writes again");
        adapter.reply(second.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        eq(0, adapter.stops, "one adapter all along");
    }

    private static void offAndOn() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(setting(rig, id, false)), "Off");
        Map<String, Object> off = adapter.expect("session/prompt", 3000);
        eq("/remote-control off", textOf(off), "the adapter's own off");
        answer(adapter, off, OFF);
        waitRc(rig, id, "off");
        eq(Boolean.FALSE, remote(rig, id).get("wanted"), "not wanted");
        Thread.sleep(300);
        eq(2, promptsSeen(adapter), "nothing more is sent");
        eq(202L, status(setting(rig, id, true)), "On again");
        Map<String, Object> on = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(on), "connects again");
        answer(adapter, on, ACTIVE);
        waitRc(rig, id, "connected");
        // Off while the app's turn runs waits for the turn
        said(adapter, "user_message_chunk", "from the app");
        rig.waitState(id, "running");
        eq(202L, status(setting(rig, id, false)), "Off during the app's turn");
        Thread.sleep(300);
        eq(3, promptsSeen(adapter), "no call while the turn runs");
        eq("turning_off", rcState(rig, id), "said as turning off");
        finish(rig, adapter);
        Map<String, Object> later = adapter.expect("session/prompt", 3000);
        eq("/remote-control off", textOf(later), "after the turn");
        answer(adapter, later, OFF);
        waitRc(rig, id, "off");
        rig.waitState(id, "idle");
    }

    private static void parkAndRevival() throws Exception {
        Rig rig = rig();
        rig.config.remoteIdleParkMillis = 60_000;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        rig.advance(30_000);
        eq("idle", rig.state(id), "a connected task is not parked at the ordinary idle time");
        eq("connected", rcState(rig, id), "still connected");
        rig.advance(40_000);
        rig.waitState(id, "parked");
        eq("waiting", rcState(rig, id), "a parked task is not connected");
        eq(Boolean.TRUE, remote(rig, id).get("wanted"), "but still wants it");
        // the revival: the call goes first, then the waiting prompt
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        eq(202L, status(phonePrompt(rig, id, "p1", "hello again")), "a prompt wakes it");
        waitFor(() -> second.methods.contains("session/load"), 5000, "the revival");
        offer(second);
        Map<String, Object> call = second.expect("session/prompt", 3000);
        eq("/remote-control", textOf(call), "reconnects before the waiting prompt");
        Thread.sleep(300);
        eq(1, promptsSeen(second), "the prompt waits for the call");
        answer(second, call, ACTIVE);
        Map<String, Object> turn = second.expect("session/prompt", 3000);
        eq("hello again", textOf(turn), "then the prompt");
        waitRc(rig, id, "connected");
        second.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        // a job takes the device from an idle connected task at once
        ok(rig.broker.yieldDevice(5000), "an idle connected task gives way");
        rig.waitState(id, "parked");
        eq("waiting", rcState(rig, id), "and is not connected");
    }

    private static void settingAndHarness() throws Exception {
        Rig rig = rig();
        Fake adapter = new Fake(true);
        String id = create(rig, adapter, false);
        waitFor(() -> adapter.methods.contains("session/new"), 5000, "session/new");
        offer(adapter);
        rig.waitState(id, "idle");
        Thread.sleep(500);
        eq(0, promptsSeen(adapter), "a task made without the setting is never connected by itself");
        eq("off", rcState(rig, id), "off");
        eq(Boolean.FALSE, remote(rig, id).get("wanted"), "not wanted");
        eq(202L, status(setting(rig, id, true)), "turning it on later");
        Map<String, Object> call = adapter.expect("session/prompt", 3000);
        eq("/remote-control", textOf(call), "connects");
        answer(adapter, call, ACTIVE);
        waitRc(rig, id, "connected");
        // an agent without a native app: the feature is ignored and the setting refused
        Fake plain = new Fake(true);
        rig.launcher.prepare(plain);
        Map<String, Object> body = AcpJson.object("harness", "test-acp", "features", AcpJson.object("continue_native", true));
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", body);
        eq(201L, status(made), "create: " + made);
        String other = (String) made.get("id");
        rig.waitState(other, "idle");
        ok(rig.snapshot(other).get("remote_control") == null, "no remote_control for an agent without a native app");
        Map<String, Object> refused = setting(rig, other, true);
        eq(400L, status(refused), "refused"); eq("unsupported", refused.get("code"), "unsupported");
        eq(0, promptsSeen(plain), "nothing was ever sent");
    }

    private static void restart() throws Exception {
        Rig rig = rig();
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        rig.broker.stop();
        Rig again = new Rig(rig);
        Map<String, Object> snapshot = again.snapshot(id);
        eq("parked", snapshot.get("state"), "parked after the restart");
        Map<String, Object> remote = AcpJson.map(snapshot.get("remote_control"));
        eq(Boolean.TRUE, remote.get("wanted"), "the setting is kept");
        eq("waiting", remote.get("state"), "the connection is not");
    }

    private static void linksStayOut() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        said(adapter, "agent_message_chunk", "Open https://claude.ai/code/session_ABCDEF123 or claude.ai/code/xyz to continue; the docs are at claude.ai/code");
        rig.waitState(id, "running");
        finish(rig, adapter);
        rig.waitState(id, "idle");
        String everything = AcpJson.write(rig.events(id)) + rig.text(id, "state.json") + AcpJson.write(rig.snapshot(id));
        ok(!everything.contains("session_ABCDEF123") && !everything.contains("claude.ai/code/xyz"), "no link: " + everything);
        ok(everything.contains("[Claude session link]") && everything.contains("the docs are at claude.ai/code"), "scrubbed where it was, the plain mention kept");
        ok(!AcpNative.scrub("see https://www.claude.ai/code?x=1 now").contains("claude.ai/code?x"), "a link with a query");
        ok("no link here".equals(AcpNative.scrub("no link here")), "other words untouched");
    }

    private static void trailingWordsAndClose() throws Exception {
        Rig rig = rig();
        rig.config.stallMillis = 100_000_000L;
        Fake adapter = new Fake(true);
        String id = connected(rig, adapter);
        eq(202L, status(phonePrompt(rig, id, "p1", "go")), "a phone turn");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        adapter.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        said(adapter, "agent_message_chunk", "a trailing word right after the end");
        Thread.sleep(300);
        eq("idle", rig.state(id), "the trailing words of the phone's turn are not a turn of the app");
        rig.advance(rig.config.remoteSettleMillis + 1000);
        said(adapter, "agent_message_chunk", "Claude Code started this by itself");
        rig.waitState(id, "running");
        eq("claude", writer(rig, id), "later unsolicited work is the app's side");
        Map<String, Object> closed = rig.call("POST", "/v1/acp/sessions/" + id + "/close?client=client-0000000000000001", null);
        eq(200L, status(closed), "Stop everything is the user's, and works: " + closed);
        rig.waitState(id, "parked");
        eq("phone", writer(rig, id), "nothing of the app's turn is left");
    }
}
