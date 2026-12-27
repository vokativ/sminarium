package com.vokativ.phoneagent.authlab;

import android.content.Context;
import com.vokativ.phoneagent.lab.LabFiles;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;

/**
 * The app's adapter launcher: starts a harness's ACP adapter the way SessionRunner starts the harness for a job (HarnessLaunch:
 * same home, environment, loader, ptyrun wrapper and session marker), but with separate stdout and stderr pipes and an open
 * stdin, behind a keeper (ptyrun -setsid -keep: the adapter's parent and a child subreaper), and stops it with the exact stop of one
 * task (ProcessSupervisor.stopTask), so no detached tool process survives a parked session and no other task is touched (docs/ACP.md 9.2, 9.6).
 *
 * Which harnesses a phone may use. A harness is wired when HarnessLaunch has a recipe for it (omp, pi, codex, claude, agy, vibe). A
 * wired harness is offered only if it is in PROVEN, the harnesses that passed
 * acp_suite.py on the tablet (the coordinator adds a name here, with the run's evidence, after each proof), or if the server is
 * in the test override: `adb shell am start -n com.vokativ.phoneagent.authlab/.AuthLabActivity --es action jobserver --es
 * test_mode 1 --es acp_unproven 1`. The override is in memory only, needs test mode, is never saved and is not set by the
 * always-on service's start, so a restart of the app puts every unproven harness back to "wired but not proven on the tablet
 * yet". In the override the harness list says available:true and unproven:true. What is not wired yet is the owner's vault
 * (Vault.Gate): while it is on, nothing starts, because SessionRunner opens and seals sign-ins around a session and an adapter
 * that outlives a turn would need the same around its whole life.
 */
final class AcpLaunchers {
    private AcpLaunchers() { }

    /**
     * The harnesses proven on the tablet by acp_suite.py (app backend), with the cheap test model of D10, all tasks PASS (cancel of
     * codex PASS_AFTER_CLOSE, see ACP.md 9.2; permission tasks of codex and pi PASS as "does not ask", ACP.md 13.2 rule 8), on
     * 1 November 2026: omp and pi on APK 7e29dc7f (acp-omp-app-2026-11-01-3.jsonl, acp-pi-app-2026-11-01-2.jsonl); claude, codex and
     * agy on APK 19b65293 (acp-claude-app-2026-11-01-3.jsonl, acp-codex-app-2026-11-01-3.jsonl, acp-agy-app-2026-11-01-2.jsonl).
     * Vibe, added 3 November 2026 on APK 50d2bd17 (acp-vibe-app-2026-11-03-gaps3-vibe-ask{1,2,3}.jsonl, `--permission-mode ask`): create_file, memory,
     * both permission tasks, modes, cancel (the script style: 11 of 11 runs after the after-cancel prompt was fixed) and transcript PASS in all three
     * runs; restart_mid_turn is PASS_NO_MEMORY, the accepted harness limit of ACP.md 13.5: Vibe's load after a restart in the middle of a tool does
     * not answer, so the host starts a new session with a visible context_reset after 46 s.
     * docs/TESTING.md lists the final run of each harness on the shipped APK.
     */
    static final String[] PROVEN = HarnessModules.offered("omp", "pi", "codex", "claude", "agy", "vibe");

    private static final Object PREPARE = new Object();

    static final class Real implements AcpAdapters.Launcher {
        private final Context context;
        private volatile boolean unprovenOverride;
        private volatile Boolean runtimeInBuild;

        Real(Context context) { this.context = context.getApplicationContext(); }

        /** Sets the test override. Called only by JobSessions.start with test mode on (the adb action), never persisted. */
        void setUnprovenOverride(boolean on) { unprovenOverride = on; }

        private static boolean wired(String harness) {
            if (HarnessModules.paused(harness)) return false;
            return harness.equals("omp") || harness.equals("pi") || harness.equals("codex") || harness.equals("claude") || harness.equals("vibe")
                || (harness.equals("agy") && HarnessLaunch.AGY_ACP_ARGS.length > 0);
        }

        private boolean proven(String harness) { return Arrays.asList(PROVEN).contains(harness); }

        private boolean runtimeInBuild() {
            Boolean known = runtimeInBuild;
            if (known == null) { known = new HarnessDevice(context).acpRuntimeRecord() != null; if (known) runtimeInBuild = known; } // "no" can become "yes" under a running app: Google Play adds the part later
            return known;
        }

        @Override public String unavailable(String harness) {
            if (AcpAdapters.isTest(harness)) return "the fake agent is not packaged in this build";
            if (HarnessModules.paused(harness)) return HarnessModules.pausedMessage(harness);
            if (!wired(harness)) return "adapter not staged yet";
            String missing = ModuleStore.missing(context, harness);
            if (missing != null) return missing;
            HarnessDevice device = new HarnessDevice(context);
            boolean node = harness.equals("pi") || harness.equals("codex") || harness.equals("claude");
            if (node && !runtimeInBuild()) return "adapter runtime not in this build";
            if (harness.equals("pi") && !com.vokativ.phoneagent.lab.HarnessEnv.hasArchive(context, "pi-runtime.zip")) return "Pi is not in this build";
            List<String> binaries = new ArrayList<String>();
            if (node) binaries.add("libnode_exec.so");
            if (harness.equals("omp")) binaries.add("libomp_exec.so");
            if (harness.equals("codex")) binaries.add("libcodex_exec.so");
            if (harness.equals("claude")) binaries.add("libclaude_exec.so");
            if (harness.equals("agy")) binaries.add("libagy_exec.so");
            // Mistral Vibe: the glibc loader, its shim, Python and the runtime ZIP (D45, docs/MISTRAL_VIBE.md); it needs the owner's Mistral sign-in
            // and is proven (PROVEN above, with its restart limit).
            if (harness.equals("vibe")) for (String name : new String[] {"libvibe_glibc_ld.so", "libvibe_compat.so", "libvibe_python_exec.so", "libvibe_runtime.so"}) binaries.add(name);
            for (String binary : binaries) if (!device.hasNative(binary)) return binary + " is not in this build";
            if (!Vault.Gate.OFF.equals(Vault.Gate.mode(context))) return "the vault is on; ACP sessions do not open it yet";
            if (!proven(harness) && !unprovenOverride) return "wired but not proven on the tablet yet";
            return null;
        }

        @Override public boolean unproven(String harness) { return wired(harness) && !proven(harness) && unprovenOverride && unavailable(harness) == null; }

        @Override public java.util.Map<String, Object> recommendedConfig(String harness) { return JobSessions.acpRecommended(harness); }

        @Override public java.util.Map<String, java.util.List<Object>> recommendedChoices(String harness) { return JobSessions.acpChoices(harness); }

        @Override public String version(String harness) {
            HarnessDevice device = new HarnessDevice(context);
            try {
                switch (harness) {
                    case "omp": return device.ompVersion();
                    case "pi": return device.acpPackageVersion("pi-acp");
                    case "codex": return device.acpPackageVersion("@agentclientprotocol/codex-acp");
                    case "claude": return device.acpPackageVersion("@agentclientprotocol/claude-agent-acp");
                    case "vibe": return device.vibeVersion();
                    default: return null;
                }
            } catch (Exception unknown) {
                return null;
            }
        }

        @Override public AcpAdapters.Adapter start(String harness, final String sessionId, File work) throws IOException {
            String why = unavailable(harness);
            if (why != null) throw new IOException(why);
            try {
                HarnessLaunch launch;
                HarnessLaunch.Command command;
                // Several adapters start together (D86): preparing the launch unpacks and re-links the shared toolset and runtimes (files/usr, the adapter runtime,
                // the library links), which is idempotent but not safe to run twice at once. One at a time here; the processes themselves start in parallel.
                Map<String, String> env;
                synchronized (PREPARE) {
                    launch = HarnessLaunch.prepare(new HarnessDevice(context), harness, sessionId);
                    command = launch.acpCommand();
                    env = new LinkedHashMap<String, String>(command.env);
                    BrowserHost.addTo(context, env, work, harness); // pba-browser for the agent (D77): it rewrites two helper files, so it is inside the same lock
                }
                int after = command.argv.indexOf("--");
                String program = new File(command.argv.get(after >= 0 && after + 1 < command.argv.size() ? after + 1 : 0)).getName();
                File statusDir = new File(new File(context.getFilesDir(), "acp-launch"), sessionId);
                statusDir.mkdirs();
                File status = new File(statusDir, "keeper-status-" + Long.toHexString(System.nanoTime()) + Long.toHexString(java.util.concurrent.ThreadLocalRandom.current().nextLong())); // one name per launch: no earlier launch's evidence can confirm this one
                return spawn(command.argv, env, work, sessionId, program, status);
            } catch (IOException error) {
                throw error;
            } catch (Exception error) {
                throw new IOException(String.valueOf(error));
            }
        }
    }

    /**
     * Starts argv (an adapter behind its keeper, ptyrun -setsid -keep) with exactly env as its environment, and returns the adapter the broker
     * holds: separate stdout and stderr pipes, stdin open, and the stop of this task and no other. The one place an adapter process is created
     * and stopped (the broker's launch and the live test TaskCleanupTest).
     */
    /** The command's exit status from the keeper's status file ("exit N" at its exit, "done N" at the end of the task), or null. */
    private static Integer keeperRecorded(File file) {
        try {
            String text = new String(LabFiles.readLimited(file, 64), java.nio.charset.StandardCharsets.US_ASCII).trim();
            String[] parts = text.split(" ");
            if (parts.length == 2 && (parts[0].equals("exit") || parts[0].equals("done"))) return Integer.valueOf(parts[1]);
        } catch (Exception none) { /* no file, or not a status */ }
        return null;
    }

    static AcpAdapters.Adapter spawn(List<String> argv, Map<String, String> env, File work, final String sessionId, final String program, final File keeperDone) throws IOException {
        if (keeperDone.exists() && !keeperDone.delete()) throw new IOException("a stale keeper status cannot be removed");
        final File drained = new File(keeperDone.getPath() + ".drained");
        if (drained.exists() && !drained.delete()) throw new IOException("a stale keeper status cannot be removed"); // never launch with evidence of an earlier launch in place
        List<String> withStatus = new ArrayList<String>(argv);
        final int keep = withStatus.indexOf("-keep");
        if (keep >= 0) withStatus.addAll(keep + 1, Arrays.asList("-status", keeperDone.getAbsolutePath()));
        // No redirectErrorStream: stdout is protocol only, stderr is the broker's adapter.log.
        ProcessBuilder builder = new ProcessBuilder(withStatus).directory(work);
        builder.environment().clear();
        builder.environment().putAll(env);
        final Process process = builder.start();
        return new AcpAdapters.Adapter() {
            @Override public OutputStream stdin() { return process.getOutputStream(); }
            @Override public InputStream stdout() { return process.getInputStream(); }
            @Override public InputStream stderr() { return process.getErrorStream(); }
            @Override public boolean alive() { return process.isAlive(); }
            @Override public Integer exitCode() {
                if (!process.isAlive()) { Integer own = keeperRecorded(keeperDone); return own != null ? own : process.exitValue(); } // the command's own status when the keeper recorded it
                return keeperRecorded(keeperDone); // the command has exited but the keeper still relays its last words: the status is already known
            }
            @Override public String program() { return program; }
            @Override public boolean outputCut() { return keep >= 0 && !drained.exists(); } // only the keeper's mark proves a drained stdout; no mark (cut, or a failed write) counts as cut

            /**
             * The end of this task and no other (ProcessSupervisor.stopTask): everything that carries the session marker or hangs below it
             * or below its keeper, killed; the keeper exits by itself. The UID-wide sweep is not run here: another task may be running, and it
             * would end it (docs/ACP.md 9.6).
             */
            @Override public List<Integer> stop(long termGraceMillis) {
                List<Integer> survivors = new ArrayList<Integer>();
                BrowserHost.endSession(sessionId); // pba-browser closed for this session first (D77)
                ProcessSupervisor.stopTask(sessionId, Math.max(termGraceMillis, 1), survivors, keeperDone);
                return new ArrayList<Integer>(new LinkedHashSet<Integer>(survivors));
            }
        };
    }
}
