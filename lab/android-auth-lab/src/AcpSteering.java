package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The messages this phone sent into a running turn ({@code _session/steering}, docs/ACP.md section 6.5) whose outcome decides what else happens
 * (review round 3, CLIENT-04). When the adapter answers {@code promptRequired} (the turn had just ended) the text goes on as a normal message, once.
 *
 * Nothing here depends on the order of the HTTP answer and the follower's events: a steering message is {@link #register registered} on the
 * screen's thread BEFORE it is sent, and {@link #reconcile} looks at the timeline (the events as applied, however they arrived, also after a
 * resync) and says which ordinary messages are due. The ordinary message has a fixed id made from the steering id, so sending it again after
 * an uncertain failure or a screen that came back is never a second message (the host's idempotency, section 6). An entry stays until its
 * outcome is terminal, so an answer that comes late is still handled; at most {@link #MAX} entries are kept.
 */
final class AcpSteering {
    static final int MAX = 32;
    static final String SENDING = "sending", SENT = "sent", FAILED = "failed";

    /** An ordinary message that is due: send {@code text} as a prompt with {@code promptId}, then report {@link #sent} or {@link #failed}. */
    static final class Late {
        final String steerId, promptId, text;

        Late(String steerId, String promptId, String text) { this.steerId = steerId; this.promptId = promptId; this.text = text; }
    }

    private static final class Entry {
        final String text;
        String fallback = "";

        Entry(String text) { this.text = text; }
    }

    private final Map<String, Entry> entries = new LinkedHashMap<>();

    static String promptIdFor(String steerId) { return "p-late-" + steerId; }

    /** Before the steering message is dispatched. */
    synchronized void register(String steerId, String text) {
        if (entries.containsKey(steerId)) return;
        entries.put(steerId, new Entry(text));
        while (entries.size() > MAX) { Iterator<String> eldest = entries.keySet().iterator(); eldest.next(); eldest.remove(); }
    }

    /** The host refused the message (or this phone is not the controller): it was not delivered, nothing to follow. */
    synchronized void refused(String steerId) { entries.remove(steerId); }

    synchronized boolean tracking(String steerId) { return entries.containsKey(steerId); }

    synchronized void sent(String steerId) { Entry entry = entries.get(steerId); if (entry != null) entry.fallback = SENT; }

    synchronized void failed(String steerId) { Entry entry = entries.get(steerId); if (entry != null) entry.fallback = FAILED; }

    /**
     * Brings the timeline and the entries together: the ordinary messages due now (each once; one that is in flight is not returned again), and the
     * timeline's steering items told how their fallback stands. An entry whose steering message was injected or failed is done.
     */
    synchronized List<Late> reconcile(AcpTimeline timeline) {
        List<Late> due = new ArrayList<>();
        for (AcpTimeline.Item item : new ArrayList<>(timeline.items)) {
            if (!(item instanceof AcpTimeline.Text)) continue;
            AcpTimeline.Text steered = (AcpTimeline.Text) item;
            if (!steered.steering) continue;
            Entry entry = entries.get(steered.rpcId);
            if (entry == null) continue;
            if (steered.steerOutcome.isEmpty()) continue; // not answered yet: stays uncertain, whatever the HTTP call said
            if (!"promptRequired".equals(steered.steerOutcome)) { entries.remove(steered.rpcId); continue; }
            String promptId = promptIdFor(steered.rpcId);
            if (entry.fallback.isEmpty() && timeline.hasPrompt(promptId)) entry.fallback = SENT; // it went out earlier, the log shows it
            if (entry.fallback.isEmpty()) {
                entry.fallback = SENDING;
                due.add(new Late(steered.rpcId, promptId, entry.text));
            }
            timeline.setFallback(steered.rpcId, entry.fallback);
        }
        return due;
    }
}
