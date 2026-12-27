package com.vokativ.phoneagent.authlab;

import java.util.Map;

/**
 * What a turn cost and what is left of a plan, read from what adapters send: {@code PromptResponse.usage} (the host keeps it in
 * {@code last_turn.usage}: totalTokens, inputTokens, outputTokens, thoughtTokens, cachedReadTokens, cachedWriteTokens) and Claude's
 * {@code _meta["_claude/rateLimit"]} on a {@code usage_update} (status, rateLimitType, utilization, resetsAt). Plain Java; every field is optional.
 */
final class AcpUsage {
    private AcpUsage() { }

    static final class Turn {
        final long input, output, total, thought, cached;

        Turn(long input, long output, long total, long thought, long cached) { this.input = input; this.output = output; this.total = total; this.thought = thought; this.cached = cached; }

        boolean known() { return input > 0 || output > 0 || total > 0; } // a turn that says all zeros has told nothing
    }

    static final class Quota {
        final String status, type;
        final int percent; // -1 if not said
        final long resetsAt; // Unix seconds, 0 if not said

        Quota(String status, String type, int percent, long resetsAt) { this.status = status; this.type = type; this.percent = percent; this.resetsAt = resetsAt; }
    }

    /** The usage of a finished turn ({@code last_turn.usage}); fields not given are -1. */
    static Turn turn(Map<String, Object> usage) {
        return new Turn(AcpValues.lng(usage, "inputTokens", -1), AcpValues.lng(usage, "outputTokens", -1), AcpValues.lng(usage, "totalTokens", -1),
            AcpValues.lng(usage, "thoughtTokens", -1), AcpValues.lng(usage, "cachedReadTokens", -1));
    }

    /** The plan limit Claude reports with a usage update, or null if the update carries none. */
    static Quota quota(Map<String, Object> usageUpdate) {
        Map<String, Object> limit = AcpValues.map(AcpValues.map(usageUpdate, "_meta"), "_claude/rateLimit");
        if (limit.isEmpty()) return null;
        double utilization = AcpValues.dbl(limit, "utilization", -1);
        int percent = utilization < 0 ? -1 : (int) Math.round(utilization <= 1.0 ? utilization * 100 : utilization);
        return new Quota(AcpValues.str(limit, "status"), AcpValues.str(limit, "rateLimitType"), percent, AcpValues.lng(limit, "resetsAt", 0));
    }
}
