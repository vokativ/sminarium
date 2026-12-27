package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.List;

/**
 * The workstation's adapter launcher (docs/ACP.md 14): runs the fake ACP agent (lab/client/tests/fake_acp_agent.py) for the
 * test harnesses of AcpAdapters.TEST_HARNESSES, in the session's work directory, with separate stdout and stderr pipes and an
 * open stdin. The variant is the harness name's suffix (test-acp-resume is --variant resume). Sessions persist in one store
 * directory, so session/load works across adapter processes and server restarts. The real harnesses are reported "adapter
 * not staged yet", like the app's launcher.
 *
 * Containment is the job stub's: every process of an adapter carries STUB_ACP=<session>-<random>, found through
 * /proc/&lt;pid&gt;/environ even after setsid; stop() is SIGTERM to all of them, SIGKILL rounds after the grace, then a final check.
 * Not shipped.
 */
final class StubAcpLauncher implements AcpAdapters.Launcher {
    private final List<String> command, extra;
    private final File store;
    /** Real harness names the stub treats as wired (running the fake agent), those of them that are proven, and the test override. */
    private final java.util.Set<String> wired = new java.util.HashSet<>(), proven = new java.util.HashSet<>();
    private final boolean override;
    /** AcpServe --profiles: a wired real name runs the fake with that agent's own modes, levels and commands (fake_acp_agent.py --profile). */
    boolean profiles;

    /** command: the fake agent's command line (for example python3, /path/fake_acp_agent.py); extra: arguments added to every start, after the harness's own,
     * so an extra --variant wins (argparse keeps the last): a wired real name can run a variant, as the Vibe mode tests need. */
    StubAcpLauncher(List<String> command, File store, List<String> extra) { this(command, store, extra, new ArrayList<String>(), new ArrayList<String>(), false); }

    StubAcpLauncher(List<String> command, File store, List<String> extra, List<String> wired, List<String> proven, boolean override) {
        this.command = new ArrayList<>(command);
        this.extra = new ArrayList<>(extra);
        this.store = store;
        this.wired.addAll(wired); this.proven.addAll(proven); this.override = override;
    }

    @Override public String unavailable(String harness) {
        if (AcpAdapters.isTest(harness)) return null;
        if (!wired.contains(harness)) return "adapter not staged yet";
        return proven.contains(harness) || override ? null : "wired but not proven on the tablet yet";
    }

    @Override public boolean unproven(String harness) { return wired.contains(harness) && !proven.contains(harness) && override; }

    /** harness -> option id -> values in order, from --recommended harness:option=value (repeated for one option: an ordered list, AcpAdapters.Launcher.recommendedChoices); the fake agent's own options are model (fast, smart) and verbose. */
    final java.util.Map<String, java.util.Map<String, java.util.List<Object>>> recommended = new java.util.HashMap<>();

    @Override public java.util.Map<String, Object> recommendedConfig(String harness) {
        java.util.Map<String, Object> out = new java.util.LinkedHashMap<String, Object>();
        java.util.Map<String, java.util.List<Object>> found = recommended.get(harness);
        if (found != null) for (java.util.Map.Entry<String, java.util.List<Object>> entry : found.entrySet()) out.put(entry.getKey(), entry.getValue().get(0));
        return out;
    }

    @Override public java.util.Map<String, java.util.List<Object>> recommendedChoices(String harness) {
        java.util.Map<String, java.util.List<Object>> out = new java.util.LinkedHashMap<String, java.util.List<Object>>();
        java.util.Map<String, java.util.List<Object>> found = recommended.get(harness);
        if (found != null) for (java.util.Map.Entry<String, java.util.List<Object>> entry : found.entrySet()) if (entry.getValue().size() > 1) out.put(entry.getKey(), new ArrayList<Object>(entry.getValue()));
        return out;
    }

    @Override public String version(String harness) { return AcpAdapters.isTest(harness) || wired.contains(harness) ? "fake-1" : null; }

    @Override public AcpAdapters.Adapter start(String harness, String sessionId, File work) throws IOException {
        String why = unavailable(harness);
        if (why != null) throw new IOException(why);
        String variant = !AcpAdapters.isTest(harness) || harness.equals("test-acp") ? "default" : harness.substring("test-acp-".length());
        List<String> argv = new ArrayList<>(command);
        argv.addAll(Arrays.asList("--variant", variant, "--store", store.getPath()));
        if (profiles && !AcpAdapters.isTest(harness) && Arrays.asList("agy", "codex", "claude", "pi", "vibe").contains(harness)) argv.addAll(Arrays.asList("--profile", harness)); // a wired real name shows that agent's own modes, levels and commands
        argv.addAll(extra);
        byte[] random = new byte[8];
        new SecureRandom().nextBytes(random);
        final String marker = sessionId + "-" + HexFormat.of().formatHex(random);
        ProcessBuilder builder = new ProcessBuilder(argv).directory(work); // no redirectErrorStream: stderr is its own pipe
        builder.environment().put("STUB_ACP", marker);
        final Process process = builder.start();
        AcpAdapters.Adapter adapter = new AcpAdapters.Adapter() {
            @Override public OutputStream stdin() { return process.getOutputStream(); }
            @Override public InputStream stdout() { return process.getInputStream(); }
            @Override public InputStream stderr() { return process.getErrorStream(); }
            @Override public boolean alive() { return process.isAlive(); }
            @Override public Integer exitCode() { return process.isAlive() ? null : process.exitValue(); }
            @Override public String program() { return new File(command.get(0)).getName(); }

            @Override public List<Integer> stop(long termGraceMillis) {
                List<Integer> left = new ArrayList<>();
                try {
                    for (ProcessHandle each : marked(marker)) each.destroy();
                    long until = System.nanoTime() + termGraceMillis * 1_000_000L;
                    while (System.nanoTime() < until && !marked(marker).isEmpty()) Thread.sleep(20);
                    for (int round = 0; round < 10 && !marked(marker).isEmpty(); round++) {
                        for (ProcessHandle each : marked(marker)) each.destroyForcibly();
                        Thread.sleep(50);
                    }
                    for (ProcessHandle each : marked(marker)) left.add((int) each.pid());
                    process.waitFor(2, java.util.concurrent.TimeUnit.SECONDS);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
                return left;
            }
        };
        started.add(adapter);
        return adapter;
    }

    /** Every adapter this launcher started, so a server that is going away can stop what the broker did not get to. */
    private final java.util.List<AcpAdapters.Adapter> started = new java.util.concurrent.CopyOnWriteArrayList<>();

    /**
     * Stops (the marker sweep of the adapter's own stop: its process and every process that carries its marker, in any session or
     * group) each adapter started here, in start order, until budgetMillis has passed. Safe for one already stopped.
     */
    void stopAll(long termGraceMillis, long budgetMillis) {
        long until = System.nanoTime() + budgetMillis * 1_000_000L;
        for (AcpAdapters.Adapter adapter : started) {
            if (System.nanoTime() >= until) break;
            adapter.stop(termGraceMillis);
        }
    }

    /** Live processes whose environment holds STUB_ACP=marker (zombies have an empty environ and are skipped). */
    static List<ProcessHandle> marked(String marker) {
        byte[] wanted = ("\0STUB_ACP=" + marker + "\0").getBytes(StandardCharsets.UTF_8);
        List<ProcessHandle> found = new ArrayList<>();
        ProcessHandle.allProcesses().forEach(process -> {
            try {
                byte[] environ = Files.readAllBytes(Path.of("/proc", Long.toString(process.pid()), "environ"));
                byte[] padded = new byte[environ.length + 2];
                System.arraycopy(environ, 0, padded, 1, environ.length);
                if (indexOf(padded, wanted) >= 0 && process.isAlive()) found.add(process);
            } catch (IOException | SecurityException other) { // another user's process, or gone
            }
        });
        return found;
    }

    private static int indexOf(byte[] haystack, byte[] needle) {
        outer:
        for (int i = 0; i + needle.length <= haystack.length; i++) {
            for (int j = 0; j < needle.length; j++) if (haystack[i + j] != needle[j]) continue outer;
            return i;
        }
        return -1;
    }
}
