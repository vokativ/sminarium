package com.vokativ.phoneagent.authlab;

import android.content.Context;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import org.json.JSONObject;
import java.io.File;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * Tests the startup sweep's kill path (PR #18 review R2-1): after a force-stop Android has already killed everything, so
 * that test cannot show the sweep stopping anything. This starts one marked process (through the launcher, like a
 * session) and one unmarked process, then makes the startup sweep's two calls. Pass: the marker stop ends the marked
 * process and leaves the unmarked one alone, and the UID-wide net then ends the unmarked one. Run only with no session
 * alive (the activity refuses otherwise): both calls stop every matching process of the app.
 */
final class SweepTest {
    static JSONObject run(Context context) throws Exception {
        File ptyrun = new File(context.getApplicationInfo().nativeLibraryDir, "libptyrun_exec.so");
        ProcessBuilder markedBuilder = new ProcessBuilder(ptyrun.getAbsolutePath(), "-setsid", "--", "/system/bin/sleep", "300");
        markedBuilder.environment().put(ProcessSupervisor.MARKER, "sweeptest-" + System.nanoTime());
        ProcessBuilder unmarkedBuilder = new ProcessBuilder("/system/bin/sleep", "301");
        unmarkedBuilder.environment().remove(ProcessSupervisor.MARKER);
        Process marked = markedBuilder.start(), unmarked = unmarkedBuilder.start();
        Thread.sleep(500);
        int seen = ProcessSupervisor.markedProcesses(null).size();
        List<Integer> survivors = new ArrayList<>();
        int stopped = ProcessSupervisor.stopSession(null, 0, survivors);
        boolean markedEnded = marked.waitFor(3, TimeUnit.SECONDS), unmarkedSpared = unmarked.isAlive();
        int net = ProcessSupervisor.stopAppProcesses(survivors);
        boolean unmarkedEnded = unmarked.waitFor(5, TimeUnit.SECONDS);
        boolean pass = seen == 1 && stopped == 1 && markedEnded && unmarkedSpared && net == 1 && unmarkedEnded && survivors.isEmpty();
        return new JSONObject().put("marked_seen", seen).put("marker_stopped", stopped).put("marked_ended", markedEnded)
            .put("unmarked_spared_by_marker_stop", unmarkedSpared).put("net_stopped", net).put("unmarked_ended", unmarkedEnded)
            .put("survivors", survivors.size()).put("pass", pass).put("time_utc", SessionStore.now());
    }
}
