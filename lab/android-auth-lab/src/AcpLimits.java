package com.vokativ.phoneagent.authlab;

import java.util.Map;

/**
 * How many tasks may run at once on this device (docs/ACP.md S3, D86). Plain Java, no Android classes: the broker asks, the app fills in memory and the login
 * clock, the workstation test fills in numbers.
 *
 * The rules (owner, 27 November 2026): the suggested number follows the device's memory (7 GB or more 3, 3.5 to 7 GB 2, below 1); going over it is allowed with the
 * warning "this may be too much for this device"; a task never starts while less than about 0.6 GB is free; each agent has its own most at once (Claude Code 2,
 * Codex 3); a second Claude Code does not start while its login expires within 30 minutes. A task that may not start now is not refused: it waits ("In line").
 */
final class AcpLimits {
    /** A device that reports 7 GB or more (a "8 GB" phone reports about 7.6, a "7 GB" one 6.9 or less) runs 3, one that reports 3.5 GB or more (a "4 GB" phone reports 3.9) runs 2. */
    static final long THREE_ABOVE_KB = 6_500_000L, TWO_ABOVE_KB = 3_300_000L;
    /** Below this much free memory no task starts. */
    static final long FLOOR_KB = 600_000L;
    /** The Claude login must stay valid this long for a second Claude Code to start. */
    static final long CLAUDE_LOGIN_MARGIN_MILLIS = 30L * 60_000L;

    /** Why a task waits: the reason the phone shows. */
    static final String AGENT_FULL = "agent_busy", DEVICE_FULL = "device_full", LOW_MEMORY = "low_memory", LOGIN_EXPIRING = "login_expiring";

    /** What the app tells the limits: the number the user chose (0 or less: the suggestion), the free memory now, the Claude login's expiry. Read at each start. */
    interface Environment {
        int chosenMax();
        long freeKb();
        long totalKb();
        long claudeLoginExpiresAt();
        /** The most tasks of this agent at once; the rule of AcpLimits unless a test says otherwise. */
        default int agentMax(String harness) { return perAgent(harness); }
    }

    private AcpLimits() { }

    /** The suggested number of tasks at once for a device with this MemTotal. */
    static int suggested(long memTotalKb) {
        return memTotalKb >= THREE_ABOVE_KB ? 3 : memTotalKb >= TWO_ABOVE_KB ? 2 : 1;
    }

    /** The most tasks of one agent at once. Agents not measured with several tasks stay at one. */
    static int perAgent(String harness) {
        if ("codex".equals(harness)) return 3;
        if ("claude".equals(harness) || "pi".equals(harness)) return 2;
        return 1;
    }

    /** The words shown beside a number above the suggestion; null at or below it. */
    static String warning(int chosen, int suggested) {
        return chosen > suggested ? "This may be too much for this device." : null;
    }

    /** A free-memory reading in kB (-1: not readable), taken when asked for. */
    interface Reading { long kb(); }

    /** What the broker knows when a task asks to start. */
    static final class Ask {
        final String harness;
        /** Live adapters now (tasks and one-shots that hold a slot), in all and of this harness. */
        final int liveTotal, liveOfHarness;
        /** Read once, and only when the decision reaches the memory floor. */
        final Reading free;
        /** The most tasks of this agent at once. */
        final int agentMax;
        /** The Claude login's expiry (epoch millis), or 0 when unknown. */
        final long claudeLoginExpiresAt, now;

        Ask(String harness, int liveTotal, int liveOfHarness, Reading free, long claudeLoginExpiresAt, long now, int agentMax) {
            this.agentMax = agentMax;
            this.harness = harness; this.liveTotal = liveTotal; this.liveOfHarness = liveOfHarness; this.free = free;
            this.claudeLoginExpiresAt = claudeLoginExpiresAt; this.now = now;
        }
    }

    /** Null when the task may start now, else the reason it waits. The memory floor holds every task, the first included; the login clock holds only a second Claude Code. */
    static String waitReason(Ask ask, int chosenMax) {
        if (ask.liveTotal >= chosenMax) return DEVICE_FULL;
        if (ask.liveOfHarness >= ask.agentMax) return AGENT_FULL;
        long freeKb = ask.free.kb(); // the one reading of this decision
        if (freeKb < 0 || freeKb < FLOOR_KB) return LOW_MEMORY; // no task starts under the floor, the first included (D86); a reading that cannot be had is no proof of headroom
        // A second Claude Code needs positive proof that the login stays valid: an unknown expiry (0) waits like a near one.
        if ("claude".equals(ask.harness) && ask.liveOfHarness > 0 && (ask.claudeLoginExpiresAt <= 0 || ask.claudeLoginExpiresAt - ask.now < CLAUDE_LOGIN_MARGIN_MILLIS)) return LOGIN_EXPIRING;
        return null;
    }

    /** MemTotal and MemAvailable from the text of /proc/meminfo, in kB; -1 for a value that is missing or unreadable (0 is a reading). */
    static long[] memory(String meminfo) {
        long total = -1, available = -1, free = -1, cached = 0; // -1: not found or not readable
        if (meminfo != null) for (String line : meminfo.split("\n")) {
            if (line.startsWith("MemTotal:")) total = kb(line);
            else if (line.startsWith("MemAvailable:")) available = kb(line);
            else if (line.startsWith("MemFree:")) free = kb(line);
            else if (line.startsWith("Cached:")) cached = Math.max(0, kb(line));
        }
        if (available < 0 && free >= 0) available = free + cached; // a kernel with no MemAvailable (before 3.14): what is free plus what the cache can give back
        return new long[] {total, available};
    }

    private static long kb(String line) {
        String[] parts = line.split("\\s+");
        try { return parts.length > 1 ? Long.parseLong(parts[1]) : -1; } catch (NumberFormatException broken) { return -1; }
    }

    /**
     * The expiry of the Claude login from the text of its credentials file: the integer field expiresAt of the object claudeAiOauth at the top, read by the JSON parser
     * (a sibling object, a nested field or a null claudeAiOauth never stands in for it), 0 if it is not there. Nothing of the file is kept or shown.
     */
    static long claudeExpiresAt(String credentials) {
        if (credentials == null) return 0;
        try {
            Object root = AcpJson.parse(credentials);
            if (!(root instanceof Map)) return 0;
            Object oauth = ((Map<?, ?>) root).get("claudeAiOauth");
            if (!(oauth instanceof Map)) return 0;
            Long at = AcpJson.integer(((Map<?, ?>) oauth).get("expiresAt"));
            return at == null || at < 0 ? 0 : at;
        } catch (RuntimeException unreadable) {
            return 0; // damaged or not JSON: no proof of an expiry
        }
    }

    /** For the health route: the numbers a phone shows ("2 of 3 tasks, this may be too much"). */
    static Map<String, Object> describe(int chosen, long memTotalKb, long freeKb) {
        Map<String, Object> out = new java.util.LinkedHashMap<String, Object>();
        int suggested = suggested(memTotalKb);
        out.put("tasks_at_once", chosen);
        out.put("tasks_suggested", suggested);
        out.put("warning", warning(chosen, suggested));
        out.put("memory_total_kb", memTotalKb);
        out.put("memory_free_kb", freeKb);
        return out;
    }
}
