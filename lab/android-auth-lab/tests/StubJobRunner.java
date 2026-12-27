package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * JobServer on the workstation, for protocol tests (tests/test_jobserver.py): the server code as the app has it, with
 * this stub in place of SessionRunner. It runs only the test harness, `sh -c PROMPT` in the job's work directory, and
 * contains each job the way HARDENING_BACKLOG.md §9's product plan describes: every process carries a marker variable,
 * found through /proc/<pid>/environ even after setsid. Stop: SIGTERM, then SIGKILL rounds after 3 s, like
 * ProcessSupervisor; abandoned 10 s after the stop if the shell is still alive, like SessionRunner.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.StubJobRunner DIR [--port N] [--test-mode]
 *                                                                    [--service-status JSON | --service-status-fails]
 *                                                                    [--logins SCRIPTS [--login-seconds N]]
 * DIR holds token (and gets jobs/). Prints "listening on <port>" once serving. --service-status gives health a
 * "service" object (the app's AlwaysOn.status); --service-status-fails sets a supplier that throws. A prompt that starts
 * with "#error" makes prepare() throw an Error, and "#run-error" makes run() throw one (the worker must survive both).
 * --logins SCRIPTS adds the sign-in routes over StubLogins (a scripted fake harness per SCRIPTS/<harness>.<action>.sh; the
 * sign-in time limit is --login-seconds, default 1200; the accounts cache is saved in DIR/accounts.json, as the app saves
 * it in files/jobserver/, so a restart on the same DIR keeps it); a login and a job then never run at once, like the app's
 * one-session gate. Without it /v1/accounts and /v1/logins are 404, as on agentd. Java 17.
 */
public final class StubJobRunner implements JobServer.Runner {
    /** AcpServe: asked before a job takes the one-session gate (the ACP broker parks idle adapters; false: still busy), and told when a job ends. */
    static volatile java.util.function.BooleanSupplier yieldDevice;
    static volatile Runnable deviceFreed;

    public static void main(String[] args) throws Exception {
        File root = new File(args[0]);
        int port = 0;
        boolean testMode = false, serviceFails = false;
        File scripts = null;
        int loginSeconds = Wire.LOGIN_SECONDS, startSeconds = LoginFlows.START_SECONDS;
        String service = null;
        for (int i = 1; i < args.length; i++) {
            if (args[i].equals("--port")) port = Integer.parseInt(args[++i]);
            else if (args[i].equals("--test-mode")) testMode = true;
            else if (args[i].equals("--service-status")) service = args[++i];
            else if (args[i].equals("--service-status-fails")) serviceFails = true;
            else if (args[i].equals("--logins")) scripts = new File(args[++i]);
            else if (args[i].equals("--login-seconds")) loginSeconds = Integer.parseInt(args[++i]);
            else if (args[i].equals("--start-seconds")) startSeconds = Integer.parseInt(args[++i]);
            else throw new IllegalArgumentException(args[i]);
        }
        JobServer server = new JobServer(root, new StubJobRunner());
        server.setTestMode(testMode);
        final String status = service;
        if (service != null) server.setServiceStatus(() -> status);
        if (serviceFails) server.setServiceStatus(() -> { throw new IllegalStateException("status unavailable"); });
        if (scripts != null) server.setLogins(new LoginFlows(new StubLogins(root, scripts), loginSeconds, startSeconds, new File(root, "accounts.json")));
        System.out.println("listening on " + server.start(port));
        System.out.flush();
        Thread.sleep(Long.MAX_VALUE);
    }

    @Override public Map<String, String> versions() {
        Map<String, String> versions = new LinkedHashMap<>();
        versions.put("stub", null); // a name a job may ask for, which this runner refuses at prepare()
        return versions;
    }

    @Override public JobServer.Run prepare(String jobId, String harness, String prompt, File work, int timeoutSeconds) throws IOException {
        if (!harness.equals(JobServer.TEST_HARNESS)) throw new IOException("the stub runs " + JobServer.TEST_HARNESS + " only");
        if (prompt.startsWith("#error")) throw new AssertionError("stub prepare error");
        java.util.function.BooleanSupplier ask = yieldDevice;
        if (ask != null && !ask.getAsBoolean()) return null; // an ACP adapter has the device; the job stays queued
        if (!StubLogins.claim("job")) return null; // a sign-in has the device; the job stays queued
        File log = new File(work.getParentFile(), "log");
        byte[] random = new byte[8];
        new SecureRandom().nextBytes(random);
        String marker = jobId + "-" + HexFormat.of().formatHex(random);
        return new JobServer.Run() {
            volatile boolean cancelled;

            @Override public File log() { return log; }
            @Override public void cancel() { cancelled = true; }

            @Override public JobServer.Result run() {
                if (prompt.startsWith("#run-error")) { StubLogins.release("job"); throw new AssertionError("stub run error"); }
                JobServer.Result result = new JobServer.Result();
                try {
                    ProcessBuilder builder = new ProcessBuilder("sh", "-c", prompt).directory(work).redirectErrorStream(true)
                        .redirectInput(ProcessBuilder.Redirect.from(new File("/dev/null")))
                        .redirectOutput(ProcessBuilder.Redirect.appendTo(log));
                    builder.environment().put("STUB_JOB", marker);
                    Process process = builder.start();
                    long deadline = System.nanoTime() + timeoutSeconds * 1_000_000_000L, abandonAt = 0;
                    boolean stopping = false;
                    while (process.isAlive()) {
                        if (!stopping && (cancelled || System.nanoTime() > deadline)) {
                            stopping = true;
                            result.timedOut = !cancelled;
                            stop(marker, result.survivors);
                            abandonAt = System.nanoTime() + 10_000_000_000L;
                        }
                        if (stopping && System.nanoTime() > abandonAt) break;
                        Thread.sleep(250);
                    }
                    result.exit = process.isAlive() ? null : process.exitValue();
                    result.survivors.clear();
                    result.stray = stop(marker, result.survivors);
                    result.cancelled = cancelled;
                } catch (Exception error) {
                    result.error = String.valueOf(error);
                } finally {
                    StubLogins.release("job");
                    Runnable freed = deviceFreed;
                    if (freed != null) freed.run();
                }
                return result;
            }
        };
    }

    /** Stops every process carrying the marker; returns how many were found, and adds those still alive to survivors. */
    private static int stop(String marker, List<Integer> survivors) throws InterruptedException {
        List<ProcessHandle> found = marked(marker);
        for (ProcessHandle process : found) process.destroy();
        long until = System.nanoTime() + 3_000_000_000L;
        while (System.nanoTime() < until && !marked(marker).isEmpty()) Thread.sleep(100);
        for (int round = 0; round < 10 && !marked(marker).isEmpty(); round++) {
            for (ProcessHandle process : marked(marker)) process.destroyForcibly();
            Thread.sleep(200);
        }
        for (ProcessHandle process : marked(marker)) survivors.add((int) process.pid());
        return found.size();
    }

    /** Live processes whose environment holds STUB_JOB=marker (zombies have an empty environ and are skipped). */
    private static List<ProcessHandle> marked(String marker) {
        byte[] wanted = ("\0STUB_JOB=" + marker + "\0").getBytes(StandardCharsets.UTF_8);
        List<ProcessHandle> found = new ArrayList<>();
        ProcessHandle.allProcesses().forEach(process -> {
            try {
                byte[] environ = Files.readAllBytes(Path.of("/proc", Long.toString(process.pid()), "environ"));
                byte[] padded = new byte[environ.length + 1];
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
