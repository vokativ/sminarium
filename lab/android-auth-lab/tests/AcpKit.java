package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * Shared helpers of the workstation checks of the phone's ACP client (tests/Acp*Check.java, run by tests/test_acp_*.py): the PASS or FAIL
 * line of a check, assertions, JSON built from text or pairs, the event shapes of docs/ACP.md section 5.1, and a store in memory. The
 * checks extend it to call these unqualified. Not a check itself: it prints nothing of its own.
 */
class AcpKit {
    interface Body { void run() throws Exception; }

    static int failures;

    static synchronized void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + String.valueOf(error).replace('\n', ' ').replace('\t', ' '));
        }
    }

    /** Prints ALL PASS, or the number of failures and exits 1. */
    static void finish() {
        if (failures > 0) {
            System.out.println(failures + " FAILED");
            System.exit(1);
        }
        System.out.println("ALL PASS");
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static void eq(Object want, Object got, String what) {
        if (!Objects.equals(want, got)) throw new AssertionError(what + ": expected <" + want + "> but got <" + got + ">");
    }

    static Map<String, Object> o(Object... pairs) { return AcpValues.object(pairs); }

    static List<Object> list(Object... items) {
        List<Object> out = new ArrayList<>();
        for (Object item : items) out.add(item);
        return out;
    }

    /** A map from JSON text where a single quote stands for a double quote. */
    static Map<String, Object> j(String text) { return AcpValues.map(Json.parse(text.replace('\'', '"'))); }

    // --- the event shapes of docs/ACP.md section 5.1 ---------------------------------------------------------------------------

    static Map<String, Object> ev(long seq, long epoch, String kind, Object... pairs) {
        Map<String, Object> event = o("seq", seq, "t", (double) seq, "epoch", epoch, "kind", kind);
        for (int i = 0; i + 1 < pairs.length; i += 2) event.put((String) pairs[i], pairs[i + 1]);
        return event;
    }

    static Map<String, Object> upd(long seq, long epoch, Map<String, Object> update) {
        return ev(seq, epoch, "update", "msg", o("jsonrpc", "2.0", "method", "session/update", "params", o("sessionId", "adapter-session", "update", update)));
    }

    static Map<String, Object> chunk(long seq, long epoch, String sessionUpdate, String messageId, String text) {
        Map<String, Object> update = o("sessionUpdate", sessionUpdate, "content", o("type", "text", "text", text));
        if (messageId != null) update.put("messageId", messageId);
        return upd(seq, epoch, update);
    }

    static Map<String, Object> toolCall(long seq, long epoch, String id, String title, String status) {
        return upd(seq, epoch, o("sessionUpdate", "tool_call", "toolCallId", id, "title", title, "kind", "execute", "status", status));
    }

    static Map<String, Object> toolUpdate(long seq, long epoch, String id, Object... pairs) {
        Map<String, Object> update = o("sessionUpdate", "tool_call_update", "toolCallId", id);
        for (int i = 0; i + 1 < pairs.length; i += 2) update.put((String) pairs[i], pairs[i + 1]);
        return upd(seq, epoch, update);
    }

    static Map<String, Object> hostEvent(long seq, long epoch, String type, Object... pairs) {
        Map<String, Object> info = o("type", type);
        for (int i = 0; i + 1 < pairs.length; i += 2) info.put((String) pairs[i], pairs[i + 1]);
        return ev(seq, epoch, "host", "event", info);
    }

    static Map<String, Object> promptEvent(long seq, long epoch, String rpcId, String text) {
        return ev(seq, epoch, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", rpcId, "method", "session/prompt",
            "params", o("prompt", list(o("type", "text", "text", text)))));
    }

    static Map<String, Object> requestEvent(long seq, long epoch, String id, String method, Map<String, Object> params) {
        return ev(seq, epoch, "request", "msg", o("jsonrpc", "2.0", "id", id, "method", method, "params", params));
    }

    static Map<String, Object> errorResponse(long seq, long epoch, String id, String message) {
        return ev(seq, epoch, "response", "msg", o("jsonrpc", "2.0", "id", id, "error", o("code", -32603L, "message", message)));
    }

    // --- an in-memory task store (as tests/TaskRecordCheck.java) --------------------------------------------------------------

    static final class MemoryTaskStore implements TaskRecord.Store {
        Map<String, String> kept = new HashMap<>();

        @Override public String get(String name) { return kept.get(name); }

        @Override public boolean commit(Map<String, String> values) { kept = new HashMap<>(values); return true; }
    }
}
