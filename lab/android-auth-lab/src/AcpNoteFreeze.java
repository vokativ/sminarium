package com.vokativ.phoneagent.authlab;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Whether the preferences note rides on one message, decided once per JSON-RPC id and kept until that message is accepted. A retry of the same
 * message (after a lost reply) sends the same frame whatever the record says by then: the host refuses a changed body under the same id
 * ({@code 422 id_reused}). Plain Java, the workstation runs it.
 */
final class AcpNoteFreeze {
    private static final int MAX = 32;
    private final Map<String, Boolean> decided = new LinkedHashMap<>();

    /** The decision for {@code rpcId}: the first one made stays; {@code owedNow} is read only for an id not seen yet. */
    synchronized boolean decide(String rpcId, boolean owedNow) {
        Boolean before = decided.get(rpcId);
        if (before != null) return before;
        decided.put(rpcId, owedNow);
        while (decided.size() > MAX) decided.remove(decided.keySet().iterator().next());
        return owedNow;
    }

    /** The decision as it stands, or null if none was made (for saving with the screen's state). */
    synchronized Boolean get(String rpcId) { return decided.get(rpcId); }

    /** Puts back a decision saved with the screen's state. */
    synchronized void restore(String rpcId, boolean note) { if (rpcId != null && !decided.containsKey(rpcId)) decided.put(rpcId, note); }

    /** The message was accepted (or will never be sent again): its id is free. */
    synchronized void done(String rpcId) { decided.remove(rpcId); }
}
