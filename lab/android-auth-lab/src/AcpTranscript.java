package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The compacted log of docs/ACP.md section 5.4, as a pure function of the events (parsed JSON objects, ascending by seq):
 *
 *   1. adjacent text chunks of one message (same sessionUpdate, messageId and epoch) become one event at the last seq;
 *   2. a tool_call and its tool_call_updates become one tool_call at the seq of the last update (the output chunks of a command in _meta,
 *      terminal_output and terminal_output_delta, are appended per terminal_id instead of replaced, capped at 256 KiB keeping the end);
 *   3. of plan, available_commands_update, current_mode_update, config_option_update, session_info_update and usage_update,
 *      only the latest of each kind within a turn stays (a turn starts at a client session/prompt event without queued:true and at a host
 *      turn_started with from_queue:true, see startsTurn);
 *   4. everything else is unchanged (request events keep their place);
 *   5. the redactor runs again over merged text, so a credential split across chunks is masked.
 *
 * The rules run in this order, each over the result of the one before. The input is not changed.
 */
final class AcpTranscript {
    private AcpTranscript() { }

    private static final Set<String> CHUNKS = new HashSet<String>(Arrays.asList("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"));
    private static final Set<String> LATEST = new HashSet<String>(Arrays.asList("plan", "available_commands_update", "current_mode_update",
        "config_option_update", "session_info_update", "usage_update"));
    /** A merged text stops growing here, so one event stays well inside a page. */
    static final int MERGED_TEXT_LIMIT = AcpFrames.LEAF_LIMIT / 2;

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> compact(List<Map<String, Object>> events) {
        List<Map<String, Object>> list = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> event : events) list.add(AcpJson.map(AcpJson.copy(event)));
        list = mergeChunks(list);
        list = mergeTools(list);
        // A Claude session link split across two chunks is whole again in the merged text, and in a command's merged output: scrubbed here, before anything is served or kept (docs/ACP.md 6.10)
        return (List<Map<String, Object>>) AcpNative.scrubbed(latestOfKind(list));
    }

    /** The update object of an update event (a session/update notification), or null. */
    static Map<String, Object> update(Map<String, Object> event) {
        if (!"update".equals(event.get("kind"))) return null;
        Map<String, Object> msg = AcpJson.map(event.get("msg"));
        if (msg == null || !"session/update".equals(msg.get("method"))) return null;
        return AcpJson.map(AcpJson.map(msg, "params"), "update");
    }

    static String sessionUpdate(Map<String, Object> event) {
        Map<String, Object> update = update(event);
        return update == null ? null : AcpJson.str(update, "sessionUpdate");
    }

    static long seq(Map<String, Object> event) {
        Long value = AcpJson.integer(event.get("seq"));
        return value == null ? 0 : value;
    }

    /**
     * True for an event that starts a turn (docs/ACP.md 5.4 rule 3): a client session/prompt event WITHOUT queued:true (a prompt that waits for the
     * running turn starts none) and a host turn_started WITH from_queue:true (the queued prompt's turn begins when it is sent).
     */
    static boolean startsTurn(Map<String, Object> event) {
        String kind = AcpJson.str(event, "kind");
        if ("client".equals(kind)) {
            Map<String, Object> msg = AcpJson.map(event.get("msg"));
            return msg != null && "session/prompt".equals(msg.get("method")) && !AcpJson.isTrue(event.get("queued"));
        }
        if ("host".equals(kind)) {
            Map<String, Object> info = AcpJson.map(event.get("event"));
            return info != null && "turn_started".equals(info.get("type")) && AcpJson.isTrue(info.get("from_queue"));
        }
        return false;
    }

    private static String chunkText(Map<String, Object> update) {
        Map<String, Object> content = AcpJson.map(update, "content");
        return content != null && "text".equals(content.get("type")) ? AcpJson.str(content, "text") : null;
    }

    private static Map<String, Object> meta(Map<String, Object> update) {
        Map<String, Object> meta = AcpJson.map(update.get("_meta"));
        if (meta == null) {
            meta = new LinkedHashMap<String, Object>();
            update.put("_meta", meta);
        }
        return meta;
    }

    private static boolean sameMessage(Map<String, Object> a, Map<String, Object> b) {
        Object x = a.get("messageId"), y = b.get("messageId");
        return x == null ? y == null : x.equals(y);
    }

    private static List<Map<String, Object>> mergeChunks(List<Map<String, Object>> events) {
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        Map<String, Object> previous = null; // the merge target when the event before this one was a chunk
        for (Map<String, Object> event : events) {
            Map<String, Object> update = update(event);
            String kind = update == null ? null : AcpJson.str(update, "sessionUpdate");
            String text = kind != null && CHUNKS.contains(kind) ? chunkText(update) : null;
            if (text == null) {
                out.add(event);
                previous = null;
                continue;
            }
            if (previous != null) {
                Map<String, Object> target = update(previous);
                String targetText = chunkText(target);
                if (kind.equals(target.get("sessionUpdate")) && sameMessage(update, target) && String.valueOf(previous.get("epoch")).equals(String.valueOf(event.get("epoch")))
                    && targetText.length() + text.length() <= MERGED_TEXT_LIMIT) {
                    Map<String, Object> targetMeta = meta(target);
                    Object folded = targetMeta.get("phoneagent/folded");
                    long first = folded instanceof List && !((List<?>) folded).isEmpty() ? AcpJson.integer(((List<?>) folded).get(0)) : seq(previous);
                    long last = seq(event);
                    // A live leaf that ended inside a PEM private key was marked pem_open: the earlier mask stands for the key, so the body
                    // and END line at the start of this chunk are dropped (docs/ACP.md 5.4; agentd does the same).
                    String added = text;
                    boolean open;
                    Map<String, Object> thisMeta = AcpJson.map(update.get("_meta"));
                    if (AcpJson.isTrue(targetMeta.get("phoneagent/pem_open"))) {
                        String[] rest = AcpFrames.maskOpenPem(text);
                        added = rest[0]; open = !rest[1].isEmpty();
                    } else open = thisMeta != null && AcpJson.isTrue(thisMeta.get("phoneagent/pem_open"));
                    AcpJson.map(target, "content").put("text", AcpFrames.redact(targetText + added));
                    if (open) targetMeta.put("phoneagent/pem_open", Boolean.TRUE); else targetMeta.remove("phoneagent/pem_open");
                    targetMeta.put("phoneagent/folded", new ArrayList<Object>(Arrays.asList(AcpJson.num(first), AcpJson.num(last))));
                    targetMeta.put("phoneagent/seq", AcpJson.num(last));
                    Map<String, Object> eventMeta = AcpJson.map(update.get("_meta"));
                    if (eventMeta != null && AcpJson.isTrue(eventMeta.get("phoneagent/truncated"))) targetMeta.put("phoneagent/truncated", Boolean.TRUE);
                    previous.put("seq", event.get("seq"));
                    previous.put("t", event.get("t"));
                    continue;
                }
            }
            out.add(event);
            previous = event;
        }
        return out;
    }

    /** The `_meta` keys that carry a chunk of a command's output (docs/ACP.md 5.4 rule 2): they are appended, never replaced. */
    private static boolean isTerminalChunkKey(String key) { return key.equals("terminal_output") || key.equals("terminal_output_delta"); }

    /** The output of one terminal of one tool call while its chunks are merged: its id, the key of its first chunk, the text so far. */
    private static final class Terminal {
        final String id, key;
        final StringBuilder text = new StringBuilder();
        boolean cut, open;

        Terminal(String id, String key) { this.id = id; this.key = key; }
    }

    private static String terminalId(Map<String, Object> chunk) {
        String id = AcpJson.str(chunk, "terminal_id");
        return id == null ? "" : id;
    }

    /**
     * A chunk of output of a terminal: its data is appended (in event order) to the terminal's text; the first chunk fixes the key. One `_meta` key holds one
     * terminal: a chunk whose key is held by another terminal takes it over (as agentd does), and only the holder gets its concatenation written back.
     */
    private static void appendChunk(Map<String, Terminal> terminals, Map<String, Object> targetMeta, String key, Map<String, Object> chunk, boolean liveOpen) {
        String id = terminalId(chunk);
        Terminal terminal = terminals.get(id);
        if (terminal == null) {
            terminal = new Terminal(id, key);
            terminals.put(id, terminal);
        }
        String data = AcpJson.str(chunk, "data");
        boolean open = liveOpen;
        if (terminal.open) { // the earlier chunk ended inside a PEM private key: its body and END line are dropped, as for message chunks
            String[] rest = AcpFrames.maskOpenPem(data);
            data = rest[0];
            open = !rest[1].isEmpty();
        }
        terminal.open = open;
        terminal.text.append(data);
        if (terminal.text.length() > 2 * AcpFrames.LEAF_LIMIT) { // never hold more than the cap twice: the start is cut, the end stays
            int from = terminal.text.length() - AcpFrames.LEAF_LIMIT;
            if (Character.isLowSurrogate(terminal.text.charAt(from))) from++;
            terminal.text.delete(0, from);
            terminal.cut = true;
        }
        if (key.equals(terminal.key)) {
            Map<String, Object> held = AcpJson.map(targetMeta.get(key));
            if (held == null || !id.equals(terminalId(held))) targetMeta.put(key, new LinkedHashMap<String, Object>(chunk));
        }
    }

    /** The last maxBytes UTF-8 bytes of the text, cut on a character; the cut is reported in cut[0]. */
    private static String keepEnd(String text, int maxBytes, boolean[] cut) {
        if (text.length() * 3 <= maxBytes || AcpJson.utf8Length(text) <= maxBytes) return text;
        int bytes = 0, start = text.length();
        while (start > 0) {
            char c = text.charAt(start - 1);
            int size = c < 0x80 ? 1 : c < 0x800 ? 2 : Character.isLowSurrogate(c) && start > 1 && Character.isHighSurrogate(text.charAt(start - 2)) ? 4 : 3;
            if (bytes + size > maxBytes) break;
            bytes += size;
            start -= size == 4 ? 2 : 1;
        }
        cut[0] = true;
        return text.substring(start);
    }

    /**
     * The concatenated output of the terminals of one retained call, redacted again and cut to 256 KiB keeping its end, written back into the `_meta` key the
     * terminal holds (docs/ACP.md 5.4 rules 2 and 5). A call whose terminal key was taken over by a later terminal keeps what that one wrote.
     */
    private static void finishTerminals(String key, Map<String, Map<String, Object>> calls, Map<String, Map<String, Terminal>> outputs, Set<String> merged) {
        Map<String, Terminal> terminals = outputs.remove(key);
        if (terminals == null || !merged.remove(key)) return;
        Map<String, Object> targetMeta = meta(update(calls.get(key)));
        for (Terminal terminal : terminals.values()) {
            Map<String, Object> held = AcpJson.map(targetMeta.get(terminal.key));
            if (held == null || !terminal.id.equals(terminalId(held))) continue;
            boolean[] cut = new boolean[] {terminal.cut};
            held.put("data", keepEnd(AcpFrames.redact(terminal.text.toString()), AcpFrames.LEAF_LIMIT, cut));
            if (cut[0]) targetMeta.put("phoneagent/terminal_cut", Boolean.TRUE);
        }
    }

    /**
     * Rule 2 (docs/ACP.md 5.4): a tool_call and its updates become one tool_call. Given fields replace, omitted ones stay, except the output chunks of a command,
     * `_meta.terminal_output` and `terminal_output_delta` ({data, terminal_id}): they are appended per terminal_id, in event order, under the key of the
     * terminal's first chunk; the concatenation is redacted again and cut to 256 KiB keeping its end (`phoneagent/terminal_cut`). terminal_exit and
     * terminal_info replace like every other field. A tool_call announced again (an adapter that reuses ids) starts a new call, as in agentd.
     */
    private static List<Map<String, Object>> mergeTools(List<Map<String, Object>> events) {
        Map<String, Map<String, Object>> calls = new HashMap<String, Map<String, Object>>(); // epoch + toolCallId -> the retained tool_call event
        Map<String, Map<String, Terminal>> outputs = new HashMap<String, Map<String, Terminal>>(); // the same key -> the terminals of that call
        Set<String> merged = new java.util.LinkedHashSet<String>(); // the calls that had an update merged into them
        Set<Map<String, Object>> removed = Collections.newSetFromMap(new java.util.IdentityHashMap<Map<String, Object>, Boolean>());
        for (Map<String, Object> event : events) {
            Map<String, Object> update = update(event);
            String kind = update == null ? null : AcpJson.str(update, "sessionUpdate");
            String id = update == null ? null : AcpJson.str(update, "toolCallId");
            if (id == null || kind == null || !("tool_call".equals(kind) || "tool_call_update".equals(kind))) continue;
            String key = event.get("epoch") + "/" + id;
            if ("tool_call".equals(kind)) {
                finishTerminals(key, calls, outputs, merged); // announced again: what was merged so far stays as it is
                calls.put(key, event);
                Map<String, Object> own = AcpJson.map(update.get("_meta")); // a tool_call that already carries output: that is the first chunk
                if (own != null) for (Map.Entry<String, Object> m : new ArrayList<Map.Entry<String, Object>>(own.entrySet())) {
                    Map<String, Object> chunk = isTerminalChunkKey(m.getKey()) ? AcpJson.map(m.getValue()) : null;
                    if (chunk == null || !(chunk.get("data") instanceof String)) continue;
                    Map<String, Terminal> terminals = outputs.get(key);
                    if (terminals == null) { terminals = new LinkedHashMap<String, Terminal>(); outputs.put(key, terminals); }
                    appendChunk(terminals, own, m.getKey(), chunk, AcpJson.isTrue(own.get("phoneagent/pem_open")));
                }
                continue;
            }
            Map<String, Object> call = calls.get(key);
            if (call == null) continue; // an update without a tool_call stays as it is
            Map<String, Object> target = update(call);
            Map<String, Object> targetMeta = meta(target);
            Object folded = targetMeta.get("phoneagent/folded");
            long first = folded instanceof List && !((List<?>) folded).isEmpty() ? AcpJson.integer(((List<?>) folded).get(0)) : seq(call);
            for (Map.Entry<String, Object> field : update.entrySet()) {
                String name = field.getKey();
                if (name.equals("sessionUpdate") || name.equals("toolCallId")) continue;
                if (name.equals("_meta")) {
                    Map<String, Object> given = AcpJson.map(field.getValue());
                    if (given != null) for (Map.Entry<String, Object> m : given.entrySet()) {
                        Map<String, Object> chunk = isTerminalChunkKey(m.getKey()) ? AcpJson.map(m.getValue()) : null;
                        if (chunk != null && chunk.get("data") instanceof String) {
                            Map<String, Terminal> terminals = outputs.get(key);
                            if (terminals == null) { terminals = new LinkedHashMap<String, Terminal>(); outputs.put(key, terminals); }
                            appendChunk(terminals, targetMeta, m.getKey(), chunk, AcpJson.isTrue(given.get("phoneagent/pem_open")));
                            merged.add(key);
                        } else targetMeta.put(m.getKey(), m.getValue());
                    }
                } else target.put(name, field.getValue());
            }
            long last = seq(event);
            targetMeta.put("phoneagent/folded", new ArrayList<Object>(Arrays.asList(AcpJson.num(first), AcpJson.num(last))));
            targetMeta.put("phoneagent/seq", AcpJson.num(last));
            call.put("seq", event.get("seq"));
            call.put("t", event.get("t"));
            removed.add(event);
        }
        for (String key : new ArrayList<String>(outputs.keySet())) finishTerminals(key, calls, outputs, merged);
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> event : events) if (!removed.contains(event)) out.add(event);
        Collections.sort(out, new Comparator<Map<String, Object>>() { // stable: the retained call moves to its last update's place
            @Override public int compare(Map<String, Object> a, Map<String, Object> b) { return Long.compare(seq(a), seq(b)); }
        });
        return out;
    }

    private static List<Map<String, Object>> latestOfKind(List<Map<String, Object>> events) {
        Map<String, Integer> newest = new HashMap<String, Integer>(); // turn + kind -> index of the last such event
        int turn = 0;
        for (int i = 0; i < events.size(); i++) {
            Map<String, Object> event = events.get(i);
            if (startsTurn(event)) turn++;
            String kind = sessionUpdate(event);
            if (kind != null && LATEST.contains(kind)) newest.put(turn + "/" + kind, i);
        }
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        turn = 0;
        for (int i = 0; i < events.size(); i++) {
            Map<String, Object> event = events.get(i);
            if (startsTurn(event)) turn++;
            String kind = sessionUpdate(event);
            if (kind != null && LATEST.contains(kind) && newest.get(turn + "/" + kind) != i) continue;
            out.add(event);
        }
        return out;
    }
}
