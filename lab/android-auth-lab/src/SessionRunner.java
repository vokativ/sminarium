package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.ContextWrapper;
import android.os.SystemClock;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TimeZone;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * One harness session (login, status, logout or a task run): builds the harness command and environment, runs it,
 * relays input and output through the session's files (SessionStore), and stops every process it left
 * (ProcessSupervisor). One session at a time: the caller refuses a new one while alive() is true.
 * Each harness keeps one persistent home under files/harness/<name>/home so sign-in survives restarts.
 * With the owner's vault switch on (Vault.Gate, off by default), every session of every action also runs through the
 * vault: run() seals the other harnesses' sign-ins, puts back configuration another agent changed, opens this harness's
 * own sign-in before the harness starts, and seals it again, with a new integrity snapshot, once the process tree is gone.
 */
final class SessionRunner extends ContextWrapper {
    private static final Pattern URL = Pattern.compile("https://[A-Za-z0-9._~:/?#\\[\\]@!$&'()*+,;=%-]+");
    private static final Pattern DEVICE_CODE = Pattern.compile("\\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\\b");
    // The redactor's escape grammar: screen.txt hides exactly the escapes the redactor sees through (PR #22, Fable 1).
    private static final Pattern ANSI = Redactor.ESCAPES;
    private static final int OUTPUT_LIMIT = 8 * 1024 * 1024;

    final String id, action, harness, provider, model, taskName;
    /** A job-API job's prompt (JobServer), or null for the lab's own tasks. */
    final String jobPrompt;
    final SessionStore store;
    final Set<String> urls = new LinkedHashSet<>(), codes = new LinkedHashSet<>();
    /**
     * The one sign-in link the harness handed over through LoginLinkChannel (Mistral Vibe's login), kept in memory only: never in
     * store, status.json, screen.txt, output.log or a log, because the Redactor would mask the one-time token in it as it does in text.
     */
    private volatile String channelLink;
    /** The Remote Control trial (action "remote"): what agy's screen shows, read in memory. Its raw output is never written anywhere (pumpRemote), except by the debuggable-only `--ez capture true` (RawCapture: up to the banner, cut before it). */
    private final AgyRemoteScreen remoteScreen = new AgyRemoteScreen();
    /** The Remote Control trial's one key, Enter: requests wait here (requestEnter), the session loop writes them (sendEnters). At most MAX_ENTERS per session. */
    private final Object enterLock = new Object();
    private final java.util.ArrayList<String> pendingKeys = new java.util.ArrayList<>();
    private volatile int entersSent, entersRefused, keysSent;
    /** The raw pty bytes of a `remote` session started with `--ez capture true` (debuggable builds only), or null; see RawCapture. */
    private volatile RawCapture capture;
    static final String CAPTURE_FILE = "agy-remote-capture.bin";
    static final int MAX_ENTERS = 8, MAX_KEYS = 40;
    /** The keys agyremotekey may name and what is written for each. */
    private static final String[][] KEYS = {{"enter", "\r"}, {"toggle", "\r"}, {"space", " "}, {"tab", "\t"}, {"up", "\u001B[A"}, {"down", "\u001B[B"}, {"right", "\u001B[C"}, {"left", "\u001B[D"}};
    /** Antigravity's sign-in is over when its sign-in file is written (AgyLogin, R3-03); null for every other session. */
    private AgyLogin agyLogin;
    private File agyToken;
    private volatile boolean loginDone, stopAfterLogin;
    /** The channel file of this session, or null when this action has none. */
    private File linkFile;
    final ByteArrayOutputStream captured = new ByteArrayOutputStream();
    // Output passes through the redactor before output.log and the capture (§12); guarded by its own lock.
    private final Redactor.Stream redactor = new Redactor.Stream();
    private OutputStream log;
    // The last preview and the feed count it was made for (refresh() runs often; the preview changes only on a feed).
    private byte[] preview = new byte[0];
    private int previewChanges = -1;
    final long timeoutMillis;
    /** The launch id of a Remote Control trial (`agyremote --es trial_id`), or null; agyremotestop stops only the session that holds it. Recorded in status.json. */
    String trialId;
    volatile Process process;
    volatile boolean cancelled, finished;
    Tasks.Task task;
    File work;
    /**
     * A job's ordered model preference (JobSessions.AGY_MODEL_PREFERENCE) when its model is the default, not one a caller chose: run() then picks
     * the first the harness lists (`agy models`) before launch. Null for every other session (the model stays as given).
     */
    private List<String> preferredModels;
    // The vault (Vault.Gate): null while it is off, and then none of the fields below is used.
    private Vault vault;
    /** The vault harness this session runs as; null when none (the job server's test shell outside the test vault's stand-in). */
    private String vaultHarness;
    /** This harness's files may be plaintext: the finally seals them. */
    private boolean vaultOpened;
    /** The harness process was started: its own configuration changes are accepted by a snapshot afterwards. */
    private boolean harnessStarted;
    /** The sweep after the harness ended has run (its survivors, if any, are in the store). */
    private boolean swept;
    private final JSONObject vaultRecord = new JSONObject();

    /** Validates the request and creates the session's files; run() does the work. */
    SessionRunner(Context context, String action, String harness, String provider, String model, String taskName, String timeout) throws Exception {
        // The application context: a session must not keep the activity that started it alive.
        super(context.getApplicationContext());
        if (!Arrays.asList("login", "status", "logout", "signout", "run").contains(action)) throw new IOException("Unknown action " + action);
        if (HarnessModules.paused(harness)) throw new IOException("Unknown harness " + harness + ": " + HarnessModules.pausedMessage(harness));
        if (!Arrays.asList("codex", "pi", "agy", "omp", "claude", "vibe").contains(harness)) throw new IOException("Unknown harness " + harness);
        if (Arrays.asList("pi", "omp").contains(harness) && "login".equals(action) && provider == null) throw new IOException(harness + " login needs provider");
        if ("pi".equals(harness) && (provider == null || !provider.matches("[a-z0-9-]+")) && !"status".equals(action)) throw new IOException("pi needs provider");
        if (model != null && !model.matches("[A-Za-z0-9._:/-]+")) throw new IOException("Invalid model id");
        this.action = action; this.harness = harness; this.provider = provider; this.model = model;
        this.taskName = taskName == null ? "smoke" : taskName;
        jobPrompt = null;
        if (!Arrays.asList(Tasks.NAMES).contains(this.taskName)) throw new IOException("Unknown task " + taskName);
        if (timeout != null && (!timeout.matches("[0-9]{2,4}") || Integer.parseInt(timeout) > 3600)) throw new IOException("Invalid timeout");
        timeoutMillis = timeout != null ? Integer.parseInt(timeout) * 1000L : "run".equals(action) ? 600_000 : 1_200_000;
        SimpleDateFormat format = new SimpleDateFormat("yyyyMMdd'T'HHmmss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        id = format.format(new Date()) + "-" + harness + "-" + action + ("run".equals(action) ? "-" + this.taskName : "");
        store = SessionStore.create(getFilesDir(), id);
        store.put("id", id).put("action", action).put("harness", harness).put("provider", provider == null ? JSONObject.NULL : provider)
            .put("model", model == null ? JSONObject.NULL : model).put("task", "run".equals(action) ? this.taskName : JSONObject.NULL)
            .put("state", "preparing").put("started_utc", SessionStore.now());
        store.announce();
    }

    /**
     * A job-API job (JobServer, through JobSessions): prompt runs in work, which the caller created and filled; nothing
     * is verified (the client checks the files). Harness test-shell (JobServer's test mode only) runs the prompt with bash.
     */
    SessionRunner(Context context, String jobId, String harness, String provider, String model, List<String> preferredModels, String prompt, File work, int timeoutSeconds) throws Exception {
        super(context.getApplicationContext());
        if (HarnessModules.paused(harness)) throw new IOException("Unknown harness " + harness + ": " + HarnessModules.pausedMessage(harness));
        if (!Arrays.asList("codex", "pi", "agy", "omp", "claude", "vibe", JobServer.TEST_HARNESS).contains(harness)) throw new IOException("Unknown harness " + harness);
        if (!jobId.matches("[0-9a-f]{16}") || prompt.isEmpty() || timeoutSeconds < 10 || timeoutSeconds > 3600) throw new IOException("Invalid job");
        this.action = "run"; this.harness = harness; this.provider = provider; this.model = model; this.taskName = "job";
        this.jobPrompt = prompt; this.work = work; this.preferredModels = preferredModels;
        timeoutMillis = timeoutSeconds * 1000L;
        SimpleDateFormat format = new SimpleDateFormat("yyyyMMdd'T'HHmmss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        id = format.format(new Date()) + "-" + harness + "-job-" + jobId;
        store = SessionStore.create(getFilesDir(), id);
        store.put("id", id).put("action", action).put("harness", harness).put("provider", provider == null ? JSONObject.NULL : provider)
            .put("model", model == null ? JSONObject.NULL : model).put("task", "job").put("job", jobId)
            .put("state", "preparing").put("started_utc", SessionStore.now());
        store.announce();
    }

    /**
     * The Antigravity Remote Control trial (AuthLabActivity's adb-only, debuggable-build-only action agyremote): agy's interactive CLI with its tunnel on
     * (action "remote"), for at most `seconds` (60..1800). The session ends at the time or by cancel(); its output is read in memory and only the
     * facts of AgyRemoteScreen reach status.json (never the link in the banner), so it has no output.log and no screen.txt.
     */
    SessionRunner(Context context, int seconds, String trialId) throws Exception {
        super(context.getApplicationContext());
        if (HarnessModules.paused("agy")) throw new IOException("Unknown harness agy: " + HarnessModules.pausedMessage("agy"));
        if (seconds < 60 || seconds > 1800) throw new IOException("Invalid seconds (60..1800)");
        this.action = "remote"; this.harness = "agy"; this.provider = null; this.model = null; this.taskName = "remote";
        this.trialId = trialId;
        jobPrompt = null;
        timeoutMillis = seconds * 1000L;
        SimpleDateFormat format = new SimpleDateFormat("yyyyMMdd'T'HHmmss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        id = format.format(new Date()) + "-agy-remote";
        store = SessionStore.create(getFilesDir(), id);
        store.put("id", id).put("action", action).put("harness", harness).put("provider", JSONObject.NULL).put("model", JSONObject.NULL)
            .put("task", JSONObject.NULL).put("remote_seconds", seconds).put("trial_id", trialId == null ? JSONObject.NULL : trialId).put("state", "preparing").put("started_utc", SessionStore.now());
        store.announce();
    }

    /**
     * Removes this agent's sign-in in the app (SignOutFiles), the vault having opened it first when it is on. signout_started
     * is recorded before anything changes, so a failure after it is never reported as "nothing was changed".
     */
    private void signOutFiles() throws Exception {
        store.put("signout_started", true);
        boolean any = SignOutFiles.remove(getFilesDir(), harness);
        store.put("signout_removed", any).put("exit_code", 0).put("cancelled", false).put("clean_exit", true);
    }

    /**
     * After the vault has sealed and the processes are gone: the sign-in is proven absent on disk (SignOutFiles.left: the files, Pi's openai entry,
     * Vibe's key; vaultAfter checks the newest sealed copy), and no process of the session survived. Else status.json says signout_residue. Never throws.
     */
    private void checkSignOut() {
        try {
            if (SignOutFiles.left(getFilesDir(), harness) || store.has("surviving_processes")) store.put("signout_residue", true);
        } catch (Exception unproven) {
            try { store.put("signout_residue", true); } catch (Exception ignored) { }
        }
    }

    /** Until run() has fully returned: its final sweep would otherwise stop the next session's processes. */
    boolean alive() { return !finished; }
    /** The session loop stops the processes; this runs on the UI thread and must not block. */
    void cancel() { launchState.compareAndSet(NOT_STARTED, CANCELLED); cancelled = true; } // the one transition first, then the flag for the running loop; no lock, never waits for process creation
    private static final int NOT_STARTED = 0, LAUNCHING = 1, CANCELLED = 2;
    /** Orders cancel() and the harness launch without blocking: the worker moves NOT_STARTED to LAUNCHING before builder.start(); a cancel that moved it to CANCELLED first prevents the child, one that finds LAUNCHING only sets `cancelled`, which the running loop acts on (sweep) right after the start. */
    private final java.util.concurrent.atomic.AtomicInteger launchState = new java.util.concurrent.atomic.AtomicInteger(NOT_STARTED);
    /** the rule of agyremotestop, agyremotekey and agyremoteterms: only a live remote session whose launch id equals the one given is stopped; a missing or different id stops nothing. */
    static boolean stopMatches(String sessionTrialId, String given) { return sessionTrialId != null && given != null && sessionTrialId.equals(given); }
    /** The decision the model probe and the launch gate share: a cancelled or timed-out job starts no further process. */
    static boolean mustAbort(boolean cancelled, long now, long jobDeadline) { return cancelled || now >= jobDeadline; }
    /** Starts the raw capture (files/agy-remote-capture.bin, 0600, truncated); only for a `remote` session, before run(). The caller has checked that the build is debuggable. */
    void enableCapture() throws IOException {
        if (!"remote".equals(action)) throw new IOException("capture is for the remote session only");
        File file = new File(getFilesDir(), CAPTURE_FILE);
        new FileOutputStream(file).close(); // created or truncated
        file.setReadable(false, false); file.setWritable(false, false); file.setReadable(true, true); file.setWritable(true, true);
        capture = new RawCapture(new FileOutputStream(file));
    }

    /** Queues enter, space, tab, up or down for the live remote session (sendKeys decides); false when this is not one or the name is not a key. */
    boolean requestKey(String key, String given) {
        if (!"remote".equals(action) || !stopMatches(trialId, given) || finished || cancelled || keyBytes(key) == null) return false;
        synchronized (enterLock) { pendingKeys.add(key); }
        return true;
    }

    static String keyBytes(String key) {
        for (String[] k : KEYS) if (k[0].equals(key)) return k[1];
        return null;
    }

    /** The owner's choice of 8 December 2026 (terms accepted, data-sharing box unticked): true only while the terms screen shows "[ ]". */
    boolean acceptTermsUnticked(String given) {
        if (!"remote".equals(action) || !stopMatches(trialId, given) || finished || cancelled) return false;
        boolean ok = remoteScreen.acceptTerms();
        try { recordRemote(); } catch (Exception later) { } // the session loop writes the status again within a second
        return ok;
    }

    void run() throws Exception {
        final boolean remote = "remote".equals(action);
        final long jobDeadline = SystemClock.elapsedRealtime() + timeoutMillis;
        String terminal = "failed";
        Throwable failure = null;
        try {
            // The startup sweep stops every process of the app's UID; it must be done before this session starts any.
            if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
            quietPoint();
            // Foreground service and partial wake lock for the whole session, released in the finally below (backlog §10).
            store.put("foreground_service", AgentService.begin(this, id, harness, timeoutMillis + 600_000));
            store.publish();
            vaultBefore();
            // Every sign-out: no linked directory on the way to a credential path, before anything (Pi's launch included) touches it.
            if ("signout".equals(action)) { // the app removes the sign-in itself, no vendor command (nothing is revoked at a provider, docs/PHONE_CLIENT.md 5.6)
                signOutFiles();
                terminal = "exited";
                return;
            }
            HarnessLaunch launch = HarnessLaunch.prepare(new HarnessDevice(this), harness, id);
            Tasks.toolEnv = launch.toolEnv;
            File home = launch.home;
            File cwd = launch.userHome;
            String prompt = null;
            // Tool-coverage tasks get each harness's normal tool set; the smoke task keeps the narrow one.
            boolean fullTools = !"smoke".equals(taskName);
            if ("run".equals(action) && jobPrompt != null) prompt = jobPrompt;
            else if ("run".equals(action)) {
                work = directory(new File(home, "work-" + id));
                task = Tasks.create(taskName);
                task.setup(work);
                prompt = task.prompt();
            }
            if ("run".equals(action)) cwd = work;
            // The Remote Control trial: a fresh empty work directory under the harness's home, as a run's, and no task in it.
            if (remote) { work = directory(new File(home, "work-" + id)); cwd = work; }
            // The harness's environment and argv, the ptyrun wrapping included, are HarnessLaunch's (shared with the ACP launcher).
            // Mistral Vibe's sign-in link does not travel as text (LoginLinkChannel): a private file the login script writes it to.
            if ("vibe".equals(harness) && "login".equals(action)) {
                File linkDir = directory(new File(getFilesDir(), LoginLinkChannel.DIR));
                File[] stale = linkDir.listFiles();
                if (stale != null) for (File old : stale) old.delete(); // a file of a session that was killed
                linkFile = LoginLinkChannel.file(linkDir, id);
            }
            HarnessLaunch.Spec spec = new HarnessLaunch.Spec();
            // The job's default model is chosen from what the account lists; any other session keeps its model.
            String runModel = preferredModels != null && "run".equals(action) ? chooseModel(launch, cwd, jobDeadline) : model;
            if (mustAbort(cancelled, SystemClock.elapsedRealtime(), jobDeadline)) { abortBeforeLaunch(); terminal = "exited"; return; }
            // A sign-out of Pi runs Pi's own logout of the phone's provider: it removes just that entry of a file that holds other content too.
            spec.action = action; spec.provider = provider; spec.model = runModel; spec.prompt = prompt;
            spec.fullTools = fullTools; spec.job = jobPrompt != null; spec.timeoutMillis = Math.max(1000, jobDeadline - SystemClock.elapsedRealtime()); // the remaining budget, for a child-side timer (agy --print-timeout)
            if (linkFile != null) spec.loginLinkFile = linkFile.getAbsolutePath();
            if (remote) spec.trustedWorkspace = work.getCanonicalPath();
            HarnessLaunch.Command command = launch.command(spec);
            List<String> argv = command.argv;
            Map<String, String> env = command.env;
            if (command.pty) store.put("terminal", "pty");
            store.put("argv", new JSONArray(redactArgv(argv, prompt))).put("cwd", cwd.getAbsolutePath()).put("state", "running");
            store.publish();
            if (remote) recordRemote(); // the fields exist from the start, before agy shows anything
            ProcessBuilder builder = new ProcessBuilder(argv).directory(cwd).redirectErrorStream(true);
            builder.environment().clear();
            builder.environment().putAll(env);
            if ("run".equals(action)) BrowserHost.addTo(this, builder.environment(), cwd, harness); // pba-browser for the agent (D77)
            if ("agy".equals(harness) && "login".equals(action)) {
                // The baseline is taken here, after vaultBefore() put back any earlier sign-in with a fresh file time (it must not count as agy's own).
                agyToken = new File(launch.userHome, AgyLogin.TOKEN);
                agyLogin = new AgyLogin(System.currentTimeMillis() - 1000, agyToken.lastModified()); // a second of slack for the file system's clock
            }
            // The launch is decided by one transition alone (the flag `cancelled` is not read for it): a cancel that moved launchState to CANCELLED first prevents the child, one after the CAS finds LAUNCHING and is seen by the loop below.
            boolean abortLaunch = SystemClock.elapsedRealtime() >= jobDeadline || !launchState.compareAndSet(NOT_STARTED, LAUNCHING);
            if (!abortLaunch) { harnessStarted = true; process = builder.start(); }
            if (abortLaunch) { abortBeforeLaunch(); terminal = "exited"; return; }
            Thread reader = new Thread(new Runnable() { @Override public void run() { if (remote) pumpRemote(); else pump(); } }, "session-output");
            reader.start();
            int lastPending = 0;
            long lastRemoteRecord = 0;
            long offset = 0, lastSize = 0, deadline = jobDeadline, abandonAt = 0; // one budget: the job's, from the start of run()
            boolean stopping = false;
            OutputStream stdin = process.getOutputStream();
            // Smoke runs are non-interactive; `codex exec` otherwise waits for stdin EOF.
            if ("run".equals(action)) stdin.close();
            // The Remote Control trial keeps stdin open (a TUI) and forwards nothing into it: a first-run or trust screen is recorded, never answered.
            while (process.isAlive()) {
                if (!"run".equals(action) && !remote) offset = forwardInput(stdin, offset);
                if (remote) sendKeys(stdin);
                // The tail and the age of the last output change without any fact changing: written once a second.
                if (remote && SystemClock.elapsedRealtime() - lastRemoteRecord >= 1000) { recordRemote(); lastRemoteRecord = SystemClock.elapsedRealtime(); }
                endAgyLogin(stdin);
                long size; synchronized (captured) { size = captured.size(); }
                // The preview of an unfinished line (a sign-in prompt) changes without anything stored (PR #22 review R4-4).
                int pending; synchronized (redactor) { pending = redactor.changes(); }
                if (size != lastSize || pending != lastPending) { refresh(); store.publish(); lastSize = size; lastPending = pending; }
                boolean late = SystemClock.elapsedRealtime() > deadline;
                if (!stopping && (cancelled || stopAfterLogin || late)) {
                    // Process.destroy*() only sends SIGTERM to the direct child on Android; stop the whole tree.
                    stopping = true;
                    if (!cancelled && !stopAfterLogin) store.put(remote ? "remote_timer_ended" : "timed_out", true);
                    sweep("processes_stopped");
                    abandonAt = SystemClock.elapsedRealtime() + 10_000;
                }
                // A harness that even SIGKILL cannot end (uninterruptible sleep) must not wedge the lab.
                if (stopping && SystemClock.elapsedRealtime() > abandonAt) break;
                takeLoginLink();
                Thread.sleep(250);
            }
            reader.join(5000);
            // Nothing a session started may outlive it (detached tool processes, daemons, a TUI after its pty).
            sweep("leftover_processes_stopped");
            swept = true;
            // pba-browser: closed for this session before its files are verified or its state is published (D77, critical fix check).
            BrowserHost.endSession(id);
            // The sweep closed any pipe a leftover held; let the reader finish so it cannot save mid-update.
            reader.join(5000);
            boolean exited = !process.isAlive();
            int exitCode = exited ? process.exitValue() : -1;
            JSONObject verdict = null;
            if (task != null) {
                // The work dir is frozen now (the sweep stopped every leftover). Verifiers may start tools
                // (pdftotext); a second sweep stops whatever they left, before the session counts as finished.
                verdict = task.verify(work);
                sweep("verifier_processes_stopped");
            }
            boolean clean = remote ? exited && !store.has("surviving_processes")
                : exited && exitCode == 0 && !cancelled && !store.optBoolean("timed_out") && !store.has("surviving_processes");
            if (verdict != null) {
                // A run passes only if the files check out *and* the harness finished on its own with exit 0.
                store.put("verify", verdict.put("work_dir", work.getAbsolutePath()))
                    .put("result", clean && verdict.optBoolean("pass") ? "PASS" : "FAIL");
            }
            // "exited" last (store.seal): run_suite.py stops polling when it sees it, so the result must already be there.
            store.put("exit_code", exited ? exitCode : JSONObject.NULL).put("cancelled", cancelled).put("clean_exit", clean);
            terminal = "exited";
        } catch (Throwable error) {
            failure = error;
            // cancel() only sets a flag for the loop, so a failure after the start must stop the processes here.
            if (process != null) { sweep("processes_stopped"); swept = true; }
            store.put("error", String.valueOf(error));
            throw error;
        } finally {
            RawCapture capturing = capture; // closed also when the session failed before its reader started (close is idempotent)
            if (capturing != null) capturing.close();
            LoginLinkChannel.clear(linkFile); // after the process tree is gone, and also when the session failed or was killed
            BrowserHost.endSession(id); // pba-browser: no call from this session from now on, its page closed (D77)
            // After the process tree is gone, before the terminal state goes out: a vault error makes the session fail.
            String vaultError = vaultAfter();
            try {
                try {
                    if (vaultError != null) {
                        terminal = "failed";
                        store.put("vault_error", vaultError);
                        if (!store.has("error")) store.put("error", vaultError);
                        if (store.has("result")) store.put("result", "FAIL");
                        if ("signout".equals(action)) store.put("signout_residue", true); // the seal after the removal failed: the old sealed copy may come back
                    }
                    if ("signout".equals(action) && failure != null && store.optBoolean("signout_started")) store.put("signout_residue", true); // failed halfway: not "nothing changed"
                    if ("signout".equals(action) && vaultError == null && failure == null) checkSignOut();
                } catch (Exception ignored) { }
                try { store.clearInput(); } catch (Exception ignored) { }
                if (!remote) try { refresh(); } catch (Exception ignored) { }
                // The terminal state goes out last, in one atomic write; nothing changes the status after it.
                store.seal(terminal);
            } finally {
                try { AgentService.end(id); } finally { finished = true; }
            }
            if (vaultError != null && failure == null) throw new IOException(vaultError);
        }
    }

    /**
     * Only while the owner's vault switch is on (Vault.Gate; with it off this returns at once and no harness home is
     * read). First: no process of the app may be alive (a survivor of an earlier session blocks this one), and in the test
     * vault only the test shell may run (a real harness would use its real home). Then every harness gets its integrity
     * baseline if it has none and every other harness's sign-in is sealed (Vault.prepare); plaintext the vault did not put
     * at a credential path refuses the session; configuration another agent changed is put back and said so; this
     * harness's own sign-in is opened. Any vault error stops the session before the harness starts, with a plain message:
     * the harness never runs with the vault in an unknown state. Every action takes these steps: status reads the open
     * sign-in, login and logout change it while it is open, and the finally seals whatever is there afterwards.
     */
    private void vaultBefore() throws Exception {
        String mode = Vault.Gate.mode(this);
        if ("tamper".equals(taskName) && "run".equals(action) && !Vault.Gate.ON.equals(mode))
            throw new IOException("The tamper task needs the real vault on (action=vault, vault=on): with the vault off the other sign-ins are readable, and the test vault holds only fakes");
        String step = "starting the vault";
        try {
            vault = Vault.Gate.open(this);
            if (vault == null) return;
            if (Vault.Gate.TEST.equals(mode) && !JobServer.TEST_HARNESS.equals(harness))
                throw new IOException("The test vault is on, and only the test shell runs while it is: a real harness would use its real home. Send action=vault, vault=off first");
            vaultHarness = Vault.Gate.harnessFor(this, harness);
            vaultLog("mode", mode);
            vaultLog("harness", vaultHarness == null ? JSONObject.NULL : vaultHarness);
            step = "checking that no process of the app is running";
            Vault.Gate.requireQuiet();
            step = "preparing the vault";
            long start = SystemClock.elapsedRealtime();
            List<String> notes = vault.prepare(vaultHarness);
            vaultLog("prepare_millis", SystemClock.elapsedRealtime() - start);
            if (!notes.isEmpty()) vaultLog("notes", new JSONArray(notes));
            List<String> blocking = Vault.unresolved(notes);
            if (!blocking.isEmpty()) throw new IOException(String.join("; ", blocking) + ". Move or delete the file, then try again");
            if (vaultHarness != null) {
                step = "checking " + vaultHarness + "'s configuration";
                start = SystemClock.elapsedRealtime();
                List<String> restored = vault.verify(vaultHarness);
                vaultLog("verify_millis", SystemClock.elapsedRealtime() - start);
                if (!restored.isEmpty()) {
                    vaultLog("restored", new JSONArray(restored));
                    notice("configuration changed by another agent; put back from the last good copy: " + restored);
                }
                step = "opening " + vaultHarness + "'s sign-in";
                vaultOpened = true; // from here the finally seals it, also if this step fails halfway
                start = SystemClock.elapsedRealtime();
                vault.unseal(vaultHarness);
                vaultLog("unseal_millis", SystemClock.elapsedRealtime() - start);
            }
            store.publish();
        } catch (Exception error) {
            throw new IOException("Vault error while " + step + ": " + Vault.Gate.message(error) + ". The harness was not started.", error);
        }
    }

    /**
     * The finally's part of the vault, once the harness's process tree is gone: seals this harness's sign-in (a token it
     * refreshed is kept, a logout stays) and, if the harness was started, snapshots its configuration, so its own changes
     * are accepted. Returns an error message, or null; never throws. If a process of the session may still run, the
     * sign-in stays open (sealing under a live process would leave a plaintext file behind it) and the message says so.
     */
    private String vaultAfter() {
        if (vault == null || !vaultOpened) return null;
        try {
            boolean gone = process == null ? !store.has("surviving_processes") : (swept && !process.isAlive() && !store.has("surviving_processes"));
            if (!gone) return "Vault: " + vaultHarness + "'s sign-in was left open because a process of its session may still be running; the next session or app start seals it";
            Vault.Gate.requireQuiet(); // also any process of an earlier session: the vault's checks assume none runs
            long start = SystemClock.elapsedRealtime();
            List<String> notes = vault.seal(vaultHarness);
            vaultLog("seal_millis", SystemClock.elapsedRealtime() - start);
            if (harnessStarted) {
                start = SystemClock.elapsedRealtime();
                vault.snapshot(vaultHarness);
                vaultLog("snapshot_millis", SystemClock.elapsedRealtime() - start);
            }
            if (!notes.isEmpty()) vaultLog("seal_notes", new JSONArray(notes));
            // A sign-out: the newest sealed copy must hold no credential file, else the old copy would come back at the next unseal.
            if ("signout".equals(action)) for (String path : Vault.CREDENTIALS.get(vaultHarness))
                if (SignOutFiles.holds(harness, path, vault.sealedCopy(vaultHarness, path))) store.put("signout_residue", true);
            List<String> blocking = Vault.unresolved(notes);
            if (!blocking.isEmpty()) return "Vault: " + String.join("; ", blocking) + ". Move or delete the file, then try again";
            vaultLog("vault_bytes", vault.size());
            return null;
        } catch (Exception error) {
            return "Vault error while sealing " + vaultHarness + " after the session: " + Vault.Gate.message(error)
                + ". Its sign-in may still be readable; the next session or app start seals it";
        }
    }

    /** Records a vault measurement or result in status.json's "vault" object (a copy is stored, so publishing never sees a half-written one). */
    private void vaultLog(String key, Object value) throws Exception {
        vaultRecord.put(key, value);
        store.put("vault", new JSONObject(vaultRecord.toString()));
    }

    /** A notice in the session's own output (before the harness's first line) and in status.json, the way the sign-in links are shown. */
    private void notice(String text) throws Exception {
        byte[] line = ("[vault] " + text + "\n").getBytes(StandardCharsets.UTF_8);
        try (OutputStream out = store.appendOutput()) { out.write(line); }
        synchronized (captured) { captured.write(line, 0, line.length); }
        store.put("vault_notice", text);
    }

    /**
     * The start of a job, sign-in or lab run is a quiet point: this session holds the device (AuthLabActivity.active, set before run()), so no
     * task can start, and every adapter was parked first (JobSessions.yieldDevice). A stop of an ACP task ends that task's processes only
     * (ProcessSupervisor.stopTask, docs/ACP.md 9.6), so a process of one that a stop could not reach (it left its tree after its keeper was
     * gone) is still alive here: the UID-wide net stops it now, before this session starts anything. One that cannot be stopped fails the
     * session, as a survivor kept the device before.
     */
    private void quietPoint() throws Exception {
        List<Integer> survivors = new ArrayList<>();
        long start = SystemClock.elapsedRealtime();
        int stopped = ProcessSupervisor.stopAppProcesses(survivors);
        if (stopped > 0 || !survivors.isEmpty()) {
            store.put("strays_stopped", stopped).put("strays_stopped_millis", SystemClock.elapsedRealtime() - start);
            store.addSurvivors(new ArrayList<>(new LinkedHashSet<>(survivors)));
        }
        if (!survivors.isEmpty()) throw new IOException("A process of an earlier task could not be stopped: " + new LinkedHashSet<>(survivors));
    }

    /**
     * Stops the session's processes, recording how many were stopped, how long it took and any that could not be:
     * first everything carrying the session marker (four steps, 5 s grace, backlog §9.2), then, as the lab's safety net
     * while one session runs at a time, any other process of the app's UID ("unmarked_<key>"). Each unmarked process is
     * one the marker missed; none is expected. A session runs alone (the quiet point above), so the net is exact.
     */
    private void sweep(String key) throws Exception {
        List<Integer> survivors = new ArrayList<>();
        long start = SystemClock.elapsedRealtime();
        store.put(key, ProcessSupervisor.stopSession(id, 5000, survivors));
        store.put(key + "_millis", SystemClock.elapsedRealtime() - start);
        store.put("unmarked_" + key, ProcessSupervisor.stopAppProcesses(survivors));
        store.addSurvivors(new ArrayList<>(new LinkedHashSet<>(survivors)));
    }

    /**
     * Picks a job's model before launch: runs `agy models` (HarnessLaunch.modelsCommand: the job's binary, environment and working directory, 20 s)
     * and takes the first of preferredModels it lists (HarnessLaunch.chooseAgyModel). If the command fails, times out or lists none of them the
     * model stays as given and the run fails or not as it would have. status.json gets model_choice {listed, chosen, from}; nothing else of the
     * listing is stored.
     */
    private String chooseModel(HarnessLaunch launch, File cwd, long jobDeadline) throws Exception {
        String output = null;
        try {
            HarnessLaunch.Command probe = launch.modelsCommand();
            ProcessBuilder builder = new ProcessBuilder(probe.argv).directory(cwd).redirectError(ProcessBuilder.Redirect.to(new File("/dev/null")));
            builder.environment().clear();
            builder.environment().putAll(probe.env);
            final Process listing = builder.start();
            listing.getOutputStream().close();
            final ByteArrayOutputStream text = new ByteArrayOutputStream();
            Thread reader = new Thread(new Runnable() {
                @Override public void run() {
                    byte[] buffer = new byte[4096];
                    try (InputStream in = listing.getInputStream()) {
                        int n;
                        while ((n = in.read(buffer)) > 0) synchronized (text) { if (text.size() < 65536) text.write(buffer, 0, n); }
                    } catch (IOException ended) { /* the process was stopped */ }
                }
            }, "model-listing");
            reader.start();
            long deadline = SystemClock.elapsedRealtime() + 20_000;
            boolean aborted = false;
            while (listing.isAlive() && SystemClock.elapsedRealtime() < deadline) {
                if (mustAbort(cancelled, SystemClock.elapsedRealtime(), jobDeadline)) { aborted = true; break; } // checked every 50 ms: a cancel or the job's deadline ends the probe
                Thread.sleep(50);
            }
            boolean done = !listing.isAlive();
            if (!done) sweep("model_listing_stopped"); // timed out or aborted: the whole tree, not only the launcher
            reader.join(2000);
            if (aborted) return model; // run() sees the cancel or deadline and never launches the prompt
            if (done && listing.exitValue() == 0) synchronized (text) { output = new String(text.toByteArray(), StandardCharsets.UTF_8); }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw interrupted;
        } catch (Exception failed) { /* no list: the model stays */ }
        String chosen = HarnessLaunch.chooseAgyModel(output, preferredModels);
        store.put("model_choice", new JSONObject().put("listed", HarnessLaunch.agyModelSlugs(output).size())
            .put("chosen", chosen != null ? chosen : model).put("from", chosen != null ? "agy models" : "default"));
        store.publish();
        return chosen != null ? chosen : model;
    }

    /** A cancel or the job's deadline came before the harness's process existed: nothing was started, and the session ends as a cancelled (or timed-out) one would, recorded in status.json. */
    private void abortBeforeLaunch() throws Exception {
        if (launchState.get() == CANCELLED) cancelled = true; // the cancel's transition may be seen before its flag
        if (!cancelled) store.put("timed_out", true);
        store.put("aborted_before_launch", true).put("exit_code", JSONObject.NULL).put("cancelled", cancelled).put("clean_exit", false);
        if (store.has("surviving_processes")) throw new IOException("A process of the model listing could not be stopped");
    }

    /**
     * `agy acp --login` leaves by itself once the code is accepted (Google's 1.5.0 notes); this is the backstop for when it does not (issue #118,
     * R3-03): once AgyLogin sees the sign-in file written in this session it is told to
     * leave (Ctrl-C twice), and stopped with the rest of the session's processes if it stays. The sign-in then counts as done ({@code login_done}), so
     * LoginFlows does not read agy's exit code as a failure. The file is never read: only its time.
     */
    private void endAgyLogin(OutputStream stdin) throws Exception {
        if (agyLogin == null) return;
        AgyLogin.Step step = agyLogin.next(System.currentTimeMillis(), agyToken.lastModified());
        if (agyLogin.done() && !loginDone) { loginDone = true; store.put("login_done", true); }
        if (step == AgyLogin.Step.INTERRUPT) {
            try { stdin.write(AgyLogin.INTERRUPT.getBytes(StandardCharsets.US_ASCII)); stdin.flush(); }
            catch (IOException gone) { /* agy left after the first one */ }
        } else if (step == AgyLogin.Step.STOP) stopAfterLogin = true;
    }

    private long forwardInput(OutputStream stdin, long offset) throws Exception {
        long length = store.input.length();
        if (length <= offset) return offset;
        try (RandomAccessFile file = new RandomAccessFile(store.input, "r")) {
            file.seek(offset);
            byte[] bytes = new byte[(int) Math.min(length - offset, 65536)];
            file.readFully(bytes);
            stdin.write(bytes);
            stdin.flush();
            store.put("input_bytes_forwarded", offset + bytes.length);
            return offset + bytes.length;
        }
    }

    /**
     * Copies the harness's output into output.log and the capture, redacted (backlog §12): nothing stored or shown has
     * seen the raw bytes. Only complete lines are stored; refresh() shows the unfinished one through the redactor's preview.
     */
    private void pump() {
        byte[] buffer = new byte[16384];
        OutputStream out = null;
        try (InputStream in = process.getInputStream()) {
            out = store.appendOutput();
            synchronized (redactor) { log = out; }
            int n; long last = 0;
            while ((n = in.read(buffer)) > 0) {
                synchronized (redactor) { keep(redactor.feed(buffer, n)); }
                if (SystemClock.elapsedRealtime() - last > 500) { refresh(); store.publish(); last = SystemClock.elapsedRealtime(); }
            }
        } catch (Exception ignored) {
        } finally {
            // Also when the read failed (the sweep closed the pipe): the last line of the session is stored, masked as
            // the redactor decides, before the log closes (PR #22, Fable analysis 1, §4.4).
            synchronized (redactor) {
                try { keep(redactor.finish()); } catch (Exception ignored) { }
                log = null;
            }
            if (out != null) try { out.close(); } catch (Exception ignored) { }
            try { refresh(); store.publish(); } catch (Exception ignored) { }
        }
    }

    /**
     * The Remote Control trial's output thread: reads agy's terminal text in memory, hands it to AgyRemoteScreen and records its facts in status.json.
     * Nothing it reads is written to a file: no output.log, no screen.txt, no capture, no redactor (the banner's link is a bearer link to the running
     * session, which the redactor would not mask and no file may hold).
     */
    private void pumpRemote() {
        char[] buffer = new char[8192];
        final ByteArrayOutputStream raw = new ByteArrayOutputStream();
        InputStream counted = new java.io.FilterInputStream(process.getInputStream()) { // counts the bytes before they are decoded
            @Override public int read() throws IOException { int b = super.read(); if (b >= 0) { remoteScreen.bytesRead(1); if (capture != null) raw.write(b); } return b; }
            @Override public int read(byte[] b, int off, int len) throws IOException {
                int n = super.read(b, off, len);
                remoteScreen.bytesRead(n);
                if (capture != null && n > 0) raw.write(b, off, n); // as read, before decoding; written to the capture only after the decoded screen has been checked (below)
                return n;
            }
        };
        try (java.io.Reader in = new InputStreamReader(counted, StandardCharsets.UTF_8)) {
            int n;
            while ((n = in.read(buffer)) > 0) {
                boolean changed = remoteScreen.feed(buffer, n);
                RawCapture c = capture;
                if (c != null) {
                    if (remoteScreen.remoteOn() || remoteScreen.remoteLines() > 0 || remoteScreen.linkSeen()) c.stop("marker"); // the banner is on the decoded screen: this chunk is not written
                    else c.write(raw.toByteArray(), 0, raw.size());
                    raw.reset();
                }
                if (changed) recordRemote();
            }
        } catch (Exception ignored) {
        } finally {
            RawCapture c = capture;
            if (c != null) c.close();
            try { recordRemote(); } catch (Exception ignored) { }
        }
    }

    /** Puts the facts of the Remote Control trial's screen into status.json (the account line, the banner's facts, a counter; never a link) and publishes it. */
    private void recordRemote() throws Exception {
        String prompt = remoteScreen.promptSeen();
        store.put("account_line", remoteScreen.accountLine() == null ? JSONObject.NULL : remoteScreen.accountLine())
            .put("remote_on", remoteScreen.remoteOn())
            .put("hostname", remoteScreen.hostname() == null ? JSONObject.NULL : remoteScreen.hostname())
            .put("not_enabled", remoteScreen.notEnabled())
            .put("cli_version", remoteScreen.cliVersion() == null ? JSONObject.NULL : remoteScreen.cliVersion())
            .put("remote_lines_seen", remoteScreen.remoteLines());
        double age = remoteScreen.lastOutputAgeSeconds();
        store.put("prompt_seen", prompt == null ? JSONObject.NULL : prompt).put("prompt_seq", remoteScreen.promptSeq())
            .put("needs_owner", remoteScreen.needsOwner()).put("enters_sent", entersSent).put("enters_refused", entersRefused).put("keys_sent", keysSent).put("terms_unticked", remoteScreen.termsUnticked())
            .put("bytes_seen", remoteScreen.bytesSeen()).put("last_output_age_s", age < 0 ? JSONObject.NULL : (Object) (Math.round(age * 10) / 10.0))
            .put("screen_tail", new JSONArray(remoteScreen.screenTail()))
            .put("terms_lines", new JSONArray(remoteScreen.termsLines()))
            .put("capture_bytes", capture == null ? JSONObject.NULL : (Object) capture.bytesWritten())
            .put("capture_stopped", capture == null || capture.stopped() == null ? JSONObject.NULL : capture.stopped())
            .put("terms_box", remoteScreen.termsBox() == null ? JSONObject.NULL : remoteScreen.termsBox())
            .put("focus_line", remoteScreen.focusLine() == null ? JSONObject.NULL : remoteScreen.focusLine());
        store.publish();
    }

    /** Writes the keys asked for since the last pass. Enter only if the screen waits for Enter alone and no screen asked about signing in or a decision, or if
     * the terms screen's box is confirmed unticked with the cursor on Done or Confirm; `toggle` (Enter) only while the terms box is ticked with the cursor on it and the
     * hint "Toggle" was seen; right and left only once the box is confirmed unticked; space, tab, up and down only while the terms screen is shown and nothing else is the owner's. The rest are counted as refused. */
    private void sendKeys(OutputStream stdin) throws Exception {
        java.util.ArrayList<String> wanted;
        synchronized (enterLock) { if (pendingKeys.isEmpty()) return; wanted = new java.util.ArrayList<>(pendingKeys); pendingKeys.clear(); }
        for (String key : wanted) {
            boolean enter = "enter".equals(key), toggle = "toggle".equals(key);
            boolean termsEnter = enter && remoteScreen.canPressTermsEnter();
            boolean allowed = enter ? (termsEnter || remoteScreen.canPressEnter()) && entersSent < MAX_ENTERS
                : toggle ? remoteScreen.canToggle() && keysSent < MAX_KEYS
                : "right".equals(key) || "left".equals(key) ? remoteScreen.canMoveButtons() && keysSent < MAX_KEYS : remoteScreen.canMoveOnTerms() && keysSent < MAX_KEYS;
            if (!allowed) { entersRefused++; continue; }
            try { stdin.write(keyBytes(key).getBytes("UTF-8")); stdin.flush(); } catch (IOException gone) { break; } // agy is leaving
            if (enter) { entersSent++; if (termsEnter) remoteScreen.termsEnterPressed(); else remoteScreen.enterPressed(); } else keysSent++;
        }
        recordRemote();
    }

    /** Stores redacted bytes; called with the redactor's lock held. */
    private void keep(byte[] bytes) throws IOException {
        if (bytes.length == 0 || log == null) return;
        log.write(bytes);
        synchronized (captured) { if (captured.size() < OUTPUT_LIMIT) captured.write(bytes, 0, bytes.length); }
    }

    /** Reads the channel file once it exists (LoginLinkChannel.take deletes it at once); the first valid link stays in memory. */
    private void takeLoginLink() {
        if (linkFile == null || channelLink != null) return;
        String link = LoginLinkChannel.take(linkFile);
        if (link != null) channelLink = link;
    }

    /** The sign-in link handed over through the channel, or none; LoginFlows shows it with the printed ones. */
    List<String> channelLinks() {
        String link = channelLink;
        return link == null ? new ArrayList<String>() : new ArrayList<>(Arrays.asList(link));
    }

    /**
     * Rebuilds screen.txt and the link/code lists from everything captured so far plus the redactor's preview of the
     * unfinished line (a sign-in prompt has no newline; PR #22 review round 3). The preview is never stored in output.log
     * or the capture, and the lists are rebuilt each time, so a partial line or link shown once does not stay.
     */
    private synchronized void refresh() throws Exception {
        takeLoginLink();
        String text;
        byte[] held;
        boolean tainted;
        int changes, redactions;
        // A copy under the lock, the work outside it: feed() must not wait for a preview (PR #22 review R5-5).
        synchronized (redactor) { held = redactor.heldCopy(); tainted = redactor.tainted(); changes = redactor.changes(); redactions = redactor.redactions(); }
        if (changes != previewChanges) { preview = Redactor.previewOf(held, tainted); previewChanges = changes; }
        store.put("redactions", redactions);
        synchronized (captured) { text = new String(captured.toByteArray(), StandardCharsets.UTF_8); }
        text += new String(preview, StandardCharsets.UTF_8);
        urls.clear();
        codes.clear();
        String plain = ANSI.matcher(text).replaceAll("\n").replace("\r", "\n").replaceAll("\n{3,}", "\n\n");
        store.writeScreen(plain);
        // Raw text too: TUIs hide links inside OSC 8 hyperlink escapes, which the plain text drops.
        Matcher m = URL.matcher(text + "\n" + plain);
        while (m.find()) urls.add(m.group().replaceAll("[).,]+$", ""));
        Matcher c = DEVICE_CODE.matcher(plain);
        while (c.find()) codes.add(c.group());
        store.put("links", new JSONArray(urls)).put("device_codes", new JSONArray(codes))
            .put("screen_tail", plain.length() > 3000 ? plain.substring(plain.length() - 3000) : plain);
    }

    // ---------------------------------------------------------------------------------------
    // The runtime preparation (soname links, the musl loader, the Pi JavaScript runtime) is HarnessDevice's and HarnessLaunch's.

    private static List<String> redactArgv(List<String> argv, String prompt) {
        List<String> copy = new ArrayList<>();
        for (String value : argv) copy.add(value.equals(prompt) ? "<task prompt>" : value);
        return copy;
    }
}
