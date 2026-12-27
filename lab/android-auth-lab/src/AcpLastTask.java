package com.vokativ.phoneagent.authlab;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The one muted line under each agent on New task: when its last task ran ("Last task 2 h ago") or "No tasks yet" (issue #110). It is read from the
 * session list the phone already fetches for the board (no new host route): the newest turn of any session of that agent, on the host's clock. A session
 * with no turn (New task made it empty and nothing was written) is not a task. The newest time this phone has seen per agent is also kept on the phone
 * ({@code remembered}), so a deleted conversation does not turn the agent into "No tasks yet" (both delete paths keep its time first). Under a minute nothing is said: the user just did it.
 * When the list came back full (the board's limit) an agent missing from it may still have older tasks, so "No tasks yet" is not claimed. Plain Java.
 */
final class AcpLastTask {
    static final String NONE = "No tasks yet";
    /** Under this many seconds the line is left out: a task from the last minute is still in the user's head. */
    static final double QUIET_SECONDS = 60;

    private AcpLastTask() { }

    /** Harness id to the host time (Unix seconds) its newest turn started or ended, over {@code sessions}; an agent with no turn there is absent. */
    static Map<String, Double> newest(List<Map<String, Object>> sessions) {
        Map<String, Double> latest = new HashMap<>();
        for (Map<String, Object> session : sessions) {
            double at = turnTime(session);
            String harness = AcpValues.str(session, "harness");
            if (at <= 0 || harness.isEmpty()) continue;
            Double was = latest.get(harness);
            if (was == null || at > was) latest.put(harness, at);
        }
        return latest;
    }

    /** When the session's newest turn started or ended (host Unix seconds), 0 if it has none: from a session-list entry or a snapshot. */
    static double turnTime(Map<String, Object> session) {
        Map<String, Object> last = AcpValues.map(session, "last_turn");
        return Math.max(AcpValues.dbl(AcpValues.map(session, "turn"), "started", 0), Math.max(AcpValues.dbl(last, "started", 0), AcpValues.dbl(last, "ended", 0)));
    }

    /**
     * Harness id to its line, for the agents in {@code harnesses}; an agent with no line to show is absent. {@code seen} is {@link #newest} of the list,
     * {@code remembered} what this phone kept from earlier lists (by harness), {@code full}: the list came back as long as it was asked for.
     */
    static Map<String, String> lines(Map<String, Double> seen, Map<String, Double> remembered, boolean full, double hostNow, List<String> harnesses) {
        Map<String, String> out = new HashMap<>();
        for (String harness : harnesses) {
            Double listed = seen.get(harness), kept = remembered.get(harness);
            Double at = listed == null ? kept : kept == null ? listed : Double.valueOf(Math.max(listed, kept));
            if (at == null) {
                if (!full) out.put(harness, NONE);
            } else if (hostNow - at >= QUIET_SECONDS) {
                out.put(harness, "Last task " + ago(hostNow - at));
            }
        }
        return out;
    }

    /** "5 min ago", "2 h ago", "3 days ago", "2 weeks ago", "4 months ago". */
    static String ago(double seconds) {
        long s = (long) Math.max(0, seconds);
        if (s < 3600) return Math.max(1, s / 60) + " min ago";
        if (s < 86400) return (s / 3600) + " h ago";
        long days = s / 86400;
        if (days < 14) return days + (days == 1 ? " day ago" : " days ago");
        if (days < 60) return (days / 7) + " weeks ago";
        return (days / 30) + " months ago";
    }
}
