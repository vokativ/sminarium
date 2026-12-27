package com.vokativ.phoneagent.authlab;

import android.content.Context;
import com.vokativ.phoneagent.lab.LabFiles;
import java.io.File;
import java.nio.charset.StandardCharsets;

/** The user's number of tasks at once (D86): the preference the broker reads (JobSessions.appLimits) and the settings screen sets. 0 means the suggestion. */
final class TaskLimit {
    private static final String PREFS = "acp_limits", KEY = "acp_tasks_at_once";
    static final int MOST = 6;

    private TaskLimit() { }

    static int chosen(Context context) { return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getInt(KEY, 0); }

    static void choose(Context context, int number) { context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putInt(KEY, Math.max(1, Math.min(MOST, number))).apply(); }

    /** MemTotal in kB, 0 if unreadable. Off the main thread is not needed: one small read. */
    static long totalKb() {
        try { return AcpLimits.memory(new String(LabFiles.readLimited(new File("/proc/meminfo"), 1 << 16), StandardCharsets.US_ASCII))[0]; }
        catch (Exception unreadable) { return 0; }
    }

    /** MemAvailable in kB (falling back to MemFree + Cached on older kernels), -1 if unreadable. */
    static long freeKb() {
        try { return AcpLimits.memory(new String(LabFiles.readLimited(new File("/proc/meminfo"), 1 << 16), StandardCharsets.US_ASCII))[1]; }
        catch (Exception unreadable) { return -1; }
    }

    static int suggested() { return AcpLimits.suggested(totalKb()); }

    /** What is in force: the user's number, else the suggestion. */
    static int effective(Context context) { int c = chosen(context); return c > 0 ? c : suggested(); }
}
