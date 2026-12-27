package com.vokativ.phoneagent.authlab;

import android.content.Context;
import com.vokativ.phoneagent.lab.LabFiles;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The live test of the per-task clean-up (docs/ACP.md 9.6; adb extra action=taskcleanup): two tasks started the way the broker starts an adapter (the keeper
 * ptyrun -setsid -keep, the session marker, AcpLaunchers.spawn) and stopped through the adapter's own stop, with the awkward processes of
 * TaskCleanupScenario. Passes only if stopping A ends all of A and leaves B, a process with no marker, and every other thing the app runs (a live host
 * session's adapter included) exactly as it was. The study of 27 November 2026 reproduced the old stop killing a neighbour: exit 143.
 *
 * It takes no device gate and kills nothing outside its two tasks, so it may run beside a real session; cancel_test.py --test neighbour does that. The
 * result is in files/sessions/task-cleanup-test.json.
 */
final class TaskCleanupTest {
    private TaskCleanupTest() { }

    /**
     * legacy: the control. Task A is stopped the way the broker stopped every adapter before 27 November 2026 (the marker stop and then the UID-wide net), which kills
     * B, the bystander and every other process of the app; the test must then FAIL on exactly those checks, which shows it can see what it guards. Never run it
     * beside a real session (it ends that one too).
     */
    static JSONObject run(final Context context, final boolean legacy) throws Exception {
        final String system = "/system/bin/";
        TaskCleanupScenario.Tools tools = new TaskCleanupScenario.Tools(system + "sh", system + "sleep", system + "setsid", system + "env");
        final File ptyrun = new File(context.getApplicationInfo().nativeLibraryDir, "libptyrun_exec.so");
        long nonce = System.nanoTime();
        int run = (int) (nonce % 900);
        final String markerA = "cleanup-test-a-" + nonce;
        File dir = new File(LabFiles.directory(new File(context.getFilesDir(), "cleanup-test")), String.valueOf(nonce));
        List<Integer> before = ProcessSupervisor.appProcesses();
        long started = System.currentTimeMillis();
        List<TaskCleanupScenario.Check> checks;
        try {
            checks = TaskCleanupScenario.run(new TaskCleanupScenario.Spawner() {
                @Override public TaskCleanupScenario.Task spawn(final String marker, File script, File work) throws IOException {
                    Map<String, String> env = new LinkedHashMap<String, String>();
                    env.put("PATH", "/system/bin");
                    env.put("HOME", work.getAbsolutePath());
                    env.put(ProcessSupervisor.MARKER, marker);
                    final AcpAdapters.Adapter adapter = AcpLaunchers.spawn(Arrays.asList(ptyrun.getAbsolutePath(), "-setsid", "-keep", "--", "/system/bin/sh", script.getAbsolutePath(), work.getAbsolutePath()),
                        env, work, marker, "sh", new File(work.getParentFile(), marker + ".keeper-done"));
                    return new TaskCleanupScenario.Task() {
                        @Override public boolean alive() { return adapter.alive(); }
                        @Override public List<Integer> stop(long graceMillis) {
                            if (!legacy || !marker.equals(markerA)) return adapter.stop(graceMillis);
                            List<Integer> survivors = new ArrayList<Integer>();
                            ProcessSupervisor.stopSession(marker, graceMillis, survivors);
                            ProcessSupervisor.stopAppProcesses(survivors);
                            return survivors;
                        }
                    };
                }
            }, tools, dir, markerA, "cleanup-test-b-" + nonce, 31000 + run * 10, 32000 + run * 10, 33000 + run, 2000);
        } finally {
            LabFiles.deleteTree(dir);
        }
        // Everything the app ran before the test is still running: nothing outside the two tasks was touched.
        List<Integer> after = ProcessSupervisor.appProcesses();
        List<Integer> lost = new ArrayList<Integer>(before);
        lost.removeAll(after);
        checks = new ArrayList<TaskCleanupScenario.Check>(checks);
        checks.add(new TaskCleanupScenario.Check("every other process of the app is still running", lost.isEmpty(), "before " + before.size() + ", after " + after.size() + ", lost " + lost));
        JSONArray rows = new JSONArray();
        for (TaskCleanupScenario.Check check : checks) rows.put(new JSONObject().put("name", check.name).put("pass", check.pass).put("detail", check.detail));
        return new JSONObject().put("checks", rows).put("pass", TaskCleanupScenario.passed(checks)).put("others_before", new JSONArray(before))
            .put("legacy_control", legacy).put("started_ms", started).put("time_utc", SessionStore.now());
    }
}
