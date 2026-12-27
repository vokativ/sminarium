package com.vokativ.phoneagent.authlab;

/** The rules of AcpLimits (D86): by device size, per agent, memory floor, Claude login margin, the parsers. Prints PASS/FAIL lines; exit 1 on a failure. */
public final class AcpLimitsCheck {
    private static int failures;

    private static void check(String name, boolean ok) { System.out.println((ok ? "PASS " : "FAIL ") + name); if (!ok) failures++; }

    private static String wait(String harness, int total, int ofHarness, long freeKb, long loginAt, long now, int max) {
        return AcpLimits.waitReason(new AcpLimits.Ask(harness, total, ofHarness, new AcpLimits.Reading() { @Override public long kb() { return freeKb; } }, loginAt, now, AcpLimits.perAgent(harness)), max);
    }

    public static void main(String[] args) {
        check("a 7.6 GB tablet suggests 3", AcpLimits.suggested(7_600_000L) == 3);
        check("a 3.9 GB phone suggests 2", AcpLimits.suggested(3_900_000L) == 2);
        check("a 2 GB phone suggests 1", AcpLimits.suggested(2_000_000L) == 1);
        check("per agent: Claude Code 2, Codex 3, Antigravity 1", AcpLimits.perAgent("claude") == 2 && AcpLimits.perAgent("codex") == 3 && AcpLimits.perAgent("agy") == 1);
        check("a first task starts", wait("claude", 0, 0, 2_000_000L, 0, 0, 2) == null);
        check("the device number makes the next task wait", AcpLimits.DEVICE_FULL.equals(wait("codex", 2, 0, 2_000_000L, 0, 0, 2)));
        check("a third Claude Code waits for its agent even where the device has room", AcpLimits.AGENT_FULL.equals(wait("claude", 2, 2, 2_000_000L, 0, 0, 3)));
        check("under 0.6 GB free a second task waits", AcpLimits.LOW_MEMORY.equals(wait("codex", 1, 0, 500_000L, 0, 0, 3)));
        check("under 0.6 GB free the first task waits too (D86: never starts under the floor)", AcpLimits.LOW_MEMORY.equals(wait("codex", 0, 0, 500_000L, 0, 0, 3)));
        long now = 1_000_000_000L;
        check("a second Claude Code waits while its login expires within 30 minutes", AcpLimits.LOGIN_EXPIRING.equals(wait("claude", 1, 1, 2_000_000L, now + 10 * 60_000L, now, 3)));
        check("a second Claude Code starts with a login valid for an hour", wait("claude", 1, 1, 2_000_000L, now + 60 * 60_000L, now, 3) == null);
        check("a second Claude Code waits when the login expiry is unknown", AcpLimits.LOGIN_EXPIRING.equals(wait("claude", 1, 1, 2_000_000L, 0, now, 3)));
        check("the login guard never holds the first Claude Code", wait("claude", 0, 0, 2_000_000L, now + 1000L, now, 3) == null);
        check("going over the suggestion carries the warning", AcpLimits.warning(3, 2) != null && AcpLimits.warning(2, 2) == null);
        long[] m = AcpLimits.memory("MemTotal:        7970000 kB\nMemFree:  1 kB\nMemAvailable:    3100000 kB\n");
        check("meminfo is read", m[0] == 7_970_000L && m[1] == 3_100_000L);
        check("the expiry is read, nothing else of the credentials", AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"accessToken\":\"x\",\"expiresAt\": 1764000000000,\"scopes\":[]}}") == 1_764_000_000_000L && AcpLimits.claudeExpiresAt("{}") == 0 && AcpLimits.claudeExpiresAt("{\"expiresAt\": 5}") == 0 && AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"scopes\":[]},\"other\":{\"expiresAt\": 9}}") == 0);
        check("the expiry belongs to the OAuth object itself: not a null object's next sibling, not a nested field, not a string, not text that is not JSON",
              AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":null,\"other\":{\"expiresAt\": 9999999999999}}") == 0
              && AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"nested\":{\"expiresAt\": 9999999999999}}}") == 0
              && AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"expiresAt\":\"9999999999999\"}}") == 0
              && AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"note\":\"a } brace and \\\"expiresAt\\\": 5\",\"expiresAt\": 7}}") == 7
              && AcpLimits.claudeExpiresAt("{\"claudeAiOauth\":{\"expiresAt\": 7") == 0 && AcpLimits.claudeExpiresAt("[]") == 0 && AcpLimits.claudeExpiresAt(null) == 0);
        check("zero free memory is a reading: a second task waits", AcpLimits.LOW_MEMORY.equals(wait("codex", 1, 0, 0L, 0, 0, 3)));
        check("an unknown reading (-1) is no proof of headroom: the task waits", AcpLimits.LOW_MEMORY.equals(wait("codex", 1, 0, -1L, 0, 0, 3)));
        // The table (AcpTable): one decision of rows, a request and the readings.
        final int[] reads = {0};
        AcpLimits.Reading mem = new AcpLimits.Reading() { @Override public long kb() { reads[0]++; return 2_000_000L; } };
        AcpLimits.Environment env = new AcpLimits.Environment() {
            @Override public int chosenMax() { return 3; }
            @Override public long freeKb() { return 2_000_000L; }
            @Override public long totalKb() { return 7_600_000L; }
            @Override public long claudeLoginExpiresAt() { return 0; }
        };
        java.util.List<AcpTable.Entry> none = new java.util.ArrayList<AcpTable.Entry>();
        AcpTable.Request task = new AcpTable.Request("codex", false), background = new AcpTable.Request("codex", true);
        check("an empty table grants a task, with one memory reading", AcpTable.decide(none, task, false, 3, mem, 0, 0, env).granted() && reads[0] == 1);
        java.util.List<AcpTable.Entry> starting = java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STARTING, "codex", false, 0));
        reads[0] = 0;
        check("one start at a time: a row that has not answered initialize makes the next wait, with no memory reading", AcpTable.STARTING.equals(AcpTable.decide(starting, task, false, 3, mem, 0, 0, env).reason) && reads[0] == 0);
        java.util.List<AcpTable.Entry> loaded = java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.LOADED, "codex", false, 0));
        check("a loaded row lets the next start", AcpTable.decide(loaded, task, false, 3, mem, 0, 0, env).granted());
        java.util.List<AcpTable.Entry> restored = java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.RESTORED, "unknown", false, 0));
        check("a restored record holds every start (cleaning up), the first included", AcpTable.CLEANING_UP.equals(AcpTable.decide(restored, task, false, 3, mem, 0, 0, env).reason) && !AcpTable.decide(restored, background, false, 3, mem, 0, 0, env).granted());
        check("after three failed clean-ups the reason says to restart the app", AcpTable.NEEDS_RESTART.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.RESTORED, "unknown", false, 3)), task, false, 3, mem, 0, 0, env).reason));
        java.util.List<AcpTable.Entry> scan = java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STOPPING, "codex", true, 0));
        AcpTable.Decision behindScan = AcpTable.decide(scan, task, false, 3, mem, 0, 0, env);
        check("a task waits for a background row until it is gone, and asks it to stop", !behindScan.granted() && behindScan.stopBackground);
        check("a background request is granted only into an empty table", AcpTable.decide(none, background, false, 3, mem, 0, 0, env).granted() && !AcpTable.decide(loaded, background, false, 3, mem, 0, 0, env).granted());
        check("a job or sign-in that waits for the device holds every start", AcpTable.DEVICE_BUSY.equals(AcpTable.decide(none, task, true, 3, mem, 0, 0, env).reason));
        java.util.List<AcpTable.Entry> stuck = java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STUCK, "codex", false, 0));
        check("a stuck row keeps its place: with the number at one the reason is needs restart, with room the next task starts", AcpTable.NEEDS_RESTART.equals(AcpTable.decide(stuck, task, false, 1, mem, 0, 0, env).reason) && AcpTable.decide(stuck, task, false, 3, mem, 0, 0, env).granted());
        check("a stopping row still counts toward the number", AcpLimits.DEVICE_FULL.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STOPPING, "codex", false, 0)), task, false, 1, mem, 0, 0, env).reason));
        check("a background adapter on an empty table still needs the memory floor", !AcpTable.decide(none, background, false, 3, new AcpLimits.Reading() { @Override public long kb() { return 100_000L; } }, 0, 0, env).granted() && !AcpTable.decide(none, background, false, 3, new AcpLimits.Reading() { @Override public long kb() { return -1L; } }, 0, 0, env).granted());
        check("a stuck row does not hide that a loaded row could be parked", AcpLimits.DEVICE_FULL.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STUCK, "codex", false, 0), new AcpTable.Entry(AcpTable.Row.LOADED, "codex", false, 0)), task, false, 2, mem, 0, 0, env).reason));
        check("a stuck Antigravity row with a loaded Codex row: the agent limit binds and only the restart helps (the Codex row cannot make room)", AcpTable.NEEDS_RESTART.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STUCK, "agy", false, 0), new AcpTable.Entry(AcpTable.Row.LOADED, "codex", false, 0)), new AcpTable.Request("agy", false), false, 3, mem, 0, 0, env).reason));
        check("an unrelated stuck row does not make the restart hint: the agent that binds has a stop in flight that frees its place", !AcpTable.NEEDS_RESTART.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STUCK, "claude", false, 0), new AcpTable.Entry(AcpTable.Row.LOADED, "codex", false, 0), new AcpTable.Entry(AcpTable.Row.STOPPING, "agy", false, 0)), new AcpTable.Request("agy", false), false, 4, mem, 0, 0, env).reason));
        check("stuck rows alone fill the lowered number: restart, whatever else is leaving", AcpTable.NEEDS_RESTART.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STUCK, "codex", false, 0), new AcpTable.Entry(AcpTable.Row.STOPPING, "pi", false, 0)), task, false, 1, mem, 0, 0, env).reason));
        check("a stopped launch that never answered initialize still holds the start", AcpTable.STARTING.equals(AcpTable.decide(java.util.Arrays.asList(new AcpTable.Entry(AcpTable.Row.STOPPING, "codex", false, 0, true)), task, false, 3, mem, 0, 0, env).reason));
        check("without limits the number is the broker's own", AcpTable.decide(loaded, task, false, 2, mem, 0, 0, null).granted() && !AcpTable.decide(loaded, task, false, 1, mem, 0, 0, null).granted());
        long[] old = AcpLimits.memory("MemTotal: 100 kB\nMemFree: 40 kB\nCached: 10 kB\n");
        check("without MemAvailable the free memory plus the cache stands in", old[1] == 50);
        long[] missing = AcpLimits.memory("MemTotal: 100 kB\n");
        check("a value that is not in meminfo is unknown, not zero", missing[0] == 100 && missing[1] == -1 && AcpLimits.memory(null)[0] == -1);
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
