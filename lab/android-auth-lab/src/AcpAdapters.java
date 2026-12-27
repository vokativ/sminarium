package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * The adapters of docs/ACP.md section 13 as the broker sees them: a table of the harnesses (which adapter serves each, whether it
 * asks before tools) and the two interfaces the broker needs from a platform, a process and a launcher. Plain Java: the app's
 * launcher is AcpLaunchers, the workstation test's is tests/StubAcpLauncher.java.
 */
final class AcpAdapters {
    private AcpAdapters() { }

    /** One adapter process, started with separate stdout and stderr pipes and an open stdin. */
    interface Adapter {
        OutputStream stdin();
        InputStream stdout();
        InputStream stderr();
        boolean alive();
        /** The exit code once the process has ended, else null. */
        Integer exitCode();
        /** The keeper cut stdout before it was drained (a reader that stalled, or a tool that kept writing): the last words may be lost. */
        default boolean outputCut() { return false; }
        /**
         * Stops the process and everything it started, this task's and no other's: SIGTERM, SIGKILL after termGraceMillis, then the platform's
         * containment (the app: ProcessSupervisor.stopTask, by marker and ancestry below the task's keeper; never the UID-wide sweep, docs/ACP.md 9.6).
         * Blocks, may be called twice, returns the pids that could not be stopped (normally none).
         */
        List<Integer> stop(long termGraceMillis);
        /** The name of the program that was started (the basename of the command after any wrapper), for the adapter_started event. No arguments, no environment. */
        String program();
    }

    interface Launcher {
        /** Why the harness cannot start now, in plain words, or null when it can. */
        String unavailable(String harness);
        /** The adapter's version, or null if unknown. Part of the probe cache's key. */
        String version(String harness);
        /**
         * True if the harness is wired but not yet proven on the tablet and is available only through the test override
         * (adb: action=jobserver test_mode=1 acp_unproven=1). The harness list then says available:true, unproven:true.
         */
        boolean unproven(String harness);
        /**
         * The harness's recommended config (docs/ACP.md section 4): option id to a string or boolean, {} for none (never null).
         * The broker lists it and fills it into every create body that omits a key.
         */
        java.util.Map<String, Object> recommendedConfig(String harness);
        /**
         * Options whose recommendation is an ordered list of values (docs/ACP.md section 4): option id to every value in order of preference, the
         * first being the one recommendedConfig lists. Only options with two or more values appear; {} for none (never null). The session applies
         * the first value its own option list offers.
         */
        default java.util.Map<String, java.util.List<Object>> recommendedChoices(String harness) { return new java.util.LinkedHashMap<String, java.util.List<Object>>(); }
        /**
         * Starts the harness's adapter for a session (the marker of the app's containment is the session id), in the work
         * directory, and returns at once. Throws a plain sentence if it cannot.
         */
        Adapter start(String harness, String sessionId, File work) throws IOException;
    }

    /**
     * A row of the harness table. The last three columns are what the harness really enforces on this device (docs/ACP.md section 13.2
     * rule 8, measured on the tablet on 1 November 2026): the broker invents no gate of its own, it reports the fact, and the phone shows
     * protectionNote verbatim.
     */
    static final class Entry {
        final String harness, adapter;
        /** False where the harness does not ask before it changes files or runs commands (Codex on Android, Pi): the phone says so (docs/ACP.md S1). */
        final boolean asksPermission;
        /** Whether the modes that suggest a restriction ("read-only") are enforced; null where the modes are not restrictions (Pi's thinking levels). */
        final Boolean enforcesModes;
        final String protectionNote;

        Entry(String harness, String adapter, boolean asksPermission, Boolean enforcesModes, String protectionNote) {
            this.harness = harness; this.adapter = adapter; this.asksPermission = asksPermission;
            this.enforcesModes = enforcesModes; this.protectionNote = protectionNote;
        }

        /** The three fields as the harness list and the snapshot's adapter object carry them. */
        void putProtection(Map<String, Object> into) {
            into.put("asks_permission", asksPermission);
            into.put("enforces_modes", enforcesModes);
            into.put("protection_note", protectionNote);
        }
    }

    /** The real harnesses, in the order GET /v1/acp/harnesses lists them. */
    static final List<Entry> TABLE = offered(Arrays.asList(
        new Entry("codex", "codex-acp", false, false,
            "Codex on this device does not ask before it changes files, and its read-only mode is not enforced: it has no operating-system sandbox on Android."),
        new Entry("claude", "claude-agent-acp", true, true, null), new Entry("agy", "agy", true, true, null),
        new Entry("pi", "pi-acp", false, null, "Pi does not ask before it runs tools."),
        new Entry("omp", "omp", true, true, null), new Entry("vibe", "vibe-acp", true, true, null)));

    /** The rows without the paused harnesses (HarnessModules.PAUSED). */
    private static List<Entry> offered(List<Entry> all) {
        List<Entry> out = new ArrayList<Entry>();
        for (Entry entry : all) if (!HarnessModules.paused(entry.harness)) out.add(entry);
        return Collections.unmodifiableList(out);
    }

    /** The test harnesses (test mode only): the same fake agent in capability variants (docs/ACP.md section 14). */
    static final List<String> TEST_HARNESSES = Collections.unmodifiableList(Arrays.asList(
        "test-acp", "test-acp-resume", "test-acp-new", "test-acp-plain", "test-acp-auth", "test-acp-forget", "test-acp-stuck", "test-acp-silent",
        "test-acp-load", "test-acp-full", "test-acp-hangrevive"));

    static boolean isTest(String harness) { return TEST_HARNESSES.contains(harness); }

    static Entry entry(String harness) {
        for (Entry entry : TABLE) if (entry.harness.equals(harness)) return entry;
        return isTest(harness) ? new Entry(harness, "fake_acp_agent", true, true, null) : null; // the fake asks
    }

    /**
     * Harnesses whose adapter can hand a running session to the provider's own app (docs/ACP.md 6.10; owner, 24 November 2026: Claude Code only for now): the adapter's
     * /remote-control command. The host offers it only for these; nothing else is ever sent to another harness.
     */
    static boolean continuesNative(String harness) { return "claude".equals(harness); }

    /** Every harness name the broker knows, real ones first. */
    static List<String> names() {
        List<String> names = new ArrayList<String>();
        for (Entry entry : TABLE) names.add(entry.harness);
        names.addAll(TEST_HARNESSES);
        return names;
    }
}
