package com.vokativ.phoneagent.authlab;

import android.content.Context;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.function.Supplier;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * The app side of JobServer: each job runs as a SessionRunner session, under the activity's one-session gate
 * (AuthLabActivity.LOCK), so a job and a lab session never run at once. A sign-in (docs/PHONE_CLIENT.md section 5) is a
 * login or status SessionRunner under the same gate: LoginFlows holds the state machine and the sentences, and the
 * Launcher below starts the sessions; a job that ends well also marks its harness signed in there. The server's files
 * (token, jobs, accounts.json: the sign-in cache) are in files/jobserver/, which only this app
 * can read. Started by AgentService (ensureServer) or by AuthLabActivity (action=jobserver, start).
 */
final class JobSessions implements JobServer.Runner, JobServer.Logins {
    /**
     * name, provider, model: the same pairings and models as run_suite.py's HARNESSES, each provider's cheapest model
     * (TEST_MODELS, owner decision of 18 October 2026). tests/test_jobserver.py checks that the two agree.
     */
    private static final String[][] HARNESSES = offered(new String[][] {
        {"codex", null, "gpt-6-luna"}, {"claude", null, "claude-haiku-5-5"}, {"agy", null, "gemini-3.8-flash"},
        {"pi", "openai", "gpt-6-luna"}, {"omp", null, "openai-codex/gpt-6-luna"},
        {"vibe", null, "mistral-5-0-nano"},
    });

    /** The rows without the paused harnesses (HarnessModules.PAUSED). */
    private static String[][] offered(String[][] all) {
        List<String[]> out = new ArrayList<>();
        for (String[] row : all) if (!HarnessModules.paused(row[0])) out.add(row);
        return out.toArray(new String[0][]);
    }

    /**
     * agy's one-shot jobs choose their model at launch (SessionRunner.chooseModel: `agy models`, the first of this list the account offers); the
     * HARNESSES row above is what runs if the list fails or has none of these. Owner, 8 December 2026 (a Google AI Pro account lists no Flash; the ACP tasks follow the same rule, ACP_RECOMMENDED). Slugs as `agy models` prints
     * them; a preference without an effort suffix also matches its suffixed slugs (HarnessLaunch.chooseAgyModel).
     */
    static final List<String> AGY_MODEL_PREFERENCE = java.util.Arrays.asList("gemini-3.8-flash", "gemini-4-hydrogen-medium");
    /**
     * ACP's recommended config per harness (docs/ACP.md section 4): the same cheap test models as the jobs above, spelled the way the
     * adapter's own "model" option offers them: codex, agy, omp and vibe (the alias in its config, which HarnessLaunch writes) as in
     * HARNESSES, pi as "provider/model", claude as the alias "haiku" (Claude Code's name for claude-haiku-5-5). The test harnesses have none. The host fills these into every session
     * create that omits the key (AcpBroker); D10: they end before real users. tests/test_jobserver.py checks the model names against
     * HARNESSES, so the two tables cannot drift apart. Rows: harness, option id, value. Several rows for one harness and option are an ordered
     * list: the host applies the first value the session's own option list offers (agy: Gemini 3.8 Flash, which a Google AI Pro account no longer
     * offers, then Gemini 4 Hydrogen; owner, 8 December 2026); the listing and the job above name the first.
     */
    private static final String[][] ACP_RECOMMENDED = offered(new String[][] {
        {"codex", "model", "gpt-6-luna"}, {"claude", "model", "haiku"}, {"claude", "mode", "default"},
        {"agy", "model", "gemini-3.8-flash"}, {"agy", "model", "gemini-4-hydrogen"},
        {"pi", "model", "openai/gpt-6-luna"}, {"omp", "model", "openai-codex/gpt-6-luna"}, {"vibe", "model", "mistral-5-0-nano"},
    });

    /** The recommended config of one harness, {} for none: one value per option, the first of its rows. */
    static Map<String, Object> acpRecommended(String harness) {
        Map<String, Object> out = new LinkedHashMap<>();
        for (String[] row : ACP_RECOMMENDED) if (row[0].equals(harness) && !out.containsKey(row[1])) out.put(row[1], row[2]);
        return out;
    }

    /** The options of one harness with two or more recommended values: option id to the values in order, {} for none. */
    static Map<String, List<Object>> acpChoices(String harness) {
        Map<String, List<Object>> all = new LinkedHashMap<>();
        for (String[] row : ACP_RECOMMENDED) {
            if (!row[0].equals(harness)) continue;
            List<Object> values = all.get(row[1]);
            if (values == null) { values = new ArrayList<Object>(); all.put(row[1], values); }
            values.add(row[2]);
        }
        java.util.Iterator<List<Object>> it = all.values().iterator();
        while (it.hasNext()) if (it.next().size() < 2) it.remove(); // the app is built without lambdas (javac -source 8 against android.jar)
        return all;
    }

    private static volatile JobServer server;
    private static volatile java.util.concurrent.CountDownLatch retiringLatch;
    private static volatile boolean brokerEverStopped;
    private static volatile boolean retiredCleanly;
    /**
     * The ACP broker (docs/ACP.md section 9.2) and the device gate it holds, guarded by AuthLabActivity.LOCK like the one session
     * every job, sign-in and lab session shares. acpHolders are the ACP sessions (and probes) that have the device. The
     * invariants: (1) a non-empty acpHolders and a live AuthLabActivity.active are never true together, because both are set under
     * LOCK after a check of the other; (2) a job or sign-in calls AcpBroker.yieldDevice before it takes the gate, so an idle
     * adapter (which holds no gate but is a live process tree) is parked first, and it never preempts a turn or a pending
     * request: it then waits as it waits for another job; (3) AuthLabApplication's startup sweep has finished before the broker
     * exists (bind runs after it), so no adapter is alive when the sweep kills every process of the UID, and its verdict (no survivors, no
     * error) is what the broker starts with: a session saved failed/not_stopped stays quarantined until that says its processes are gone. The same
     * verdict (AuthLabApplication.awaitStartupContained) gates every local admission, bound broker or not: a sign-in, a job or a lab session is refused until it is true.
     */
    /** How many tasks the user allows at once, 0 for the suggestion by device memory (the preference acp_tasks_at_once; no screen sets it yet, adb does). */
    private static AcpLimits.Environment appLimits(final Context app) {
        return new AcpLimits.Environment() {
            @Override public int chosenMax() { return TaskLimit.chosen(app); }
            @Override public long freeKb() { return meminfo()[1]; }
            @Override public long totalKb() { return meminfo()[0]; }
            @Override public long claudeLoginExpiresAt() {
                try {
                    File credentials = new File(app.getFilesDir(), "harness/claude/home/.claude/.credentials.json");
                    if (!credentials.isFile()) return 0; // a regular file only: the harness writes there
                    return AcpLimits.claudeExpiresAt(new String(com.vokativ.phoneagent.lab.LabFiles.readLimited(credentials, 1 << 16), StandardCharsets.UTF_8)); // only the expiry is read out of it
                } catch (Exception unreadable) { return 0; }
            }
            private long[] meminfo() {
                try { return AcpLimits.memory(new String(com.vokativ.phoneagent.lab.LabFiles.readLimited(new File("/proc/meminfo"), 1 << 16), StandardCharsets.US_ASCII)); }
                catch (Exception unreadable) { return new long[] {-1, -1}; }
            }
        };
    }

    private static volatile AcpBroker acp;
    private static volatile AcpLaunchers.Real acpLauncher;
    /** The ACP sessions (and probes) that hold the device: several tasks run at once (D86), so a set. Guarded by AuthLabActivity.LOCK. */
    private static final java.util.Set<String> acpHolders = new java.util.LinkedHashSet<String>();
    /** A turn may wait on a request for PENDING_TTL (24 h); the wake lock outlasts it by ten minutes, end() releases it earlier. */
    private static final long ACP_WAKE_MILLIS = 24L * 3600 * 1000 + 600_000;
    private final Context context;
    private final Map<String, String> versions = new LinkedHashMap<>();
    private final LoginFlows flows;

    /**
     * Starts the server if it is not up (a 256-bit token is made on first use) and leaves its test mode as it is.
     * Binds only after the startup sweep has finished (the sweep stops every app process, so a server started
     * before it could have a job's processes killed): returns false, with nothing bound, if the sweep did not finish
     * in time; the caller may try again. Throws if the port cannot be bound. Called by AgentService's background thread.
     */
    static synchronized boolean ensureServer(Context context) throws Exception {
        return ensureServer(context, false);
    }

    /**
     * Same as {@link #ensureServer}, for {@link AgentService}'s retry loop: refuses to bind once Always on has been turned off
     * or the device is saved as the phone role (backlog §61) so an in-flight start cannot reopen host ports.
     * {@link PairActivity} and the lab route still call {@link #ensureServer} so pairing works before Always on is enabled.
     */
    static synchronized boolean ensureServerIfAlwaysOn(Context context) throws Exception {
        return ensureServer(context, true);
    }

    private static boolean ensureServer(Context context, boolean requireAlwaysOn) throws Exception {
        if (requireAlwaysOn && (!AlwaysOn.isEnabled() || Role.isPhone(context))) return false;
        if (server != null) return true;
        if (!AuthLabApplication.awaitStartupSweep()) return false;
        if (requireAlwaysOn && (!AlwaysOn.isEnabled() || Role.isPhone(context))) return false;
        if (!awaitRetiredBroker(30_000)) return false;
        if (requireAlwaysOn && (!AlwaysOn.isEnabled() || Role.isPhone(context))) return false;
        bind(context);
        return true;
    }

    /**
     * Waits up to {@code timeoutMillis} for a previous ACP broker started in this process to finish stopping before a replacement
     * broker may open the same session directory (PR #233 review). Returns false if still stopping or interrupted.
     */
    private static boolean awaitRetiredBroker(long timeoutMillis) throws InterruptedException {
        java.util.concurrent.CountDownLatch pending = retiringLatch;
        if (pending == null) return true;
        if (!pending.await(timeoutMillis, java.util.concurrent.TimeUnit.MILLISECONDS)) return false;
        if (retiringLatch == pending) retiringLatch = null;
        return true;
    }

    /**
     * Stops the host servers and foreground service when the device leaves the spare-device role (backlog §61).
     * Returns false (leaving host services unchanged) if disabling Always on fails to persist, so the caller can keep the role UI
     * consistent instead of completing the role switch with Always on still enabled. Sign-ins and pairings are kept.
     */
    static boolean stop(Context context) {
        final Context app = context.getApplicationContext();
        if (AlwaysOn.isEnabled() && !AlwaysOn.setEnabled(app, false)) return false;
        final JobServer runningServer;
        final AcpBroker runningAcp;
        synchronized (JobSessions.class) {
            runningServer = server;
            runningAcp = acp;
            server = null;
            acp = null;
            acpLauncher = null;
            if (runningAcp != null) {
                brokerEverStopped = true;
                retiredCleanly = false;
                final java.util.concurrent.CountDownLatch retired = new java.util.concurrent.CountDownLatch(1);
                retiringLatch = retired;
                Thread stopBroker = new Thread(new Runnable() {
                    @Override public void run() {
                        boolean done = false;
                        try {
                            runningAcp.stop();
                            while (!runningAcp.awaitRetired(10_000)) {
                                // Keep replacement broker gated until every old launch, stop, tick, and state writer has exited.
                            }
                            done = true;
                            retiredCleanly = runningAcp.allGone();
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                        } finally {
                            if (done || runningAcp.isRetired()) retired.countDown();
                        }
                    }
                }, "acp-broker-stop");
                stopBroker.setDaemon(true);
                stopBroker.start();
            }
            PhoneGateway.stop();
            if (runningServer != null) runningServer.stop();
        }
        return true;
    }

    /**
     * Starts the server if it is not up and sets its test mode: the only place that does (action=jobserver). Binds
     * only after the startup sweep like ensureServer; throws if the sweep did not finish in time.
     */
    static synchronized void start(Context context, boolean testMode, boolean acpUnproven, String reviveFirst, String unstable) throws Exception {
        if (server == null) {
            if (!AuthLabApplication.awaitStartupSweep()) throw new IllegalStateException("startup sweep did not finish in 30 s");
            if (!awaitRetiredBroker(30_000)) throw new IllegalStateException("previous ACP broker is still stopping");
            bind(context);
        }
        server.setTestMode(testMode);
        // The ACP override (AcpLaunchers): wired adapters that have not passed acp_suite.py on the tablet are offered only in test
        // mode and only when asked for here, in memory, by adb. Every start through this method sets it again; ensureServer does not.
        AcpLaunchers.Real launcher = acpLauncher;
        if (launcher != null) launcher.setUnprovenOverride(testMode && acpUnproven);
        // docs/ACP.md 9.3 test knob: "load" restores the old revival order so one build measures both; any other value, or no test mode, is the default (resume first).
        AcpBroker broker = acp;
        if (broker != null) broker.cfg.reviveFirst = testMode && "load".equals(reviveFirst) ? "load" : "resume";
        // docs/ACP.md 6.8: the unstable capability flags (a comma list, "fork"), in memory, test mode only, like acp_unproven; every start through here sets them again.
        if (broker != null) {
            java.util.Set<String> flags = new java.util.HashSet<String>();
            if (testMode && unstable != null) for (String name : unstable.split(",")) if (!name.trim().isEmpty()) flags.add(name.trim().toLowerCase(java.util.Locale.ROOT));
            broker.cfg.unstable = flags;
        }
    }

    /** Test mode only (the intent extra acp_scan_now, docs/ACP.md 6.7): the idle scan of that agent is due now. Nothing when the server is not in test mode. */
    static void scanNow(String harness) {
        AcpBroker broker = acp;
        JobServer bound = server;
        if (broker != null && bound != null && bound.isTestMode() && harness != null && !harness.isEmpty()) broker.scanSoon(harness);
    }

    /** True once the server is bound. */
    static boolean running() { return server != null; }

    /** The ACP sessions' lite snapshots for the host dashboard's counts; null while there is no broker (the job server is not up, or ACP is off). Not on the main thread. */
    static java.util.List<Map<String, Object>> acpSnapshots() {
        AcpBroker broker = acp;
        return broker == null ? null : broker.liteSnapshots();
    }

    /** Caller holds the class lock and has checked that there is no server. */
    private static void bind(Context context) throws Exception {
        final Context app = context.getApplicationContext();
        File root = directory(new File(app.getFilesDir(), "jobserver"));
        File token = new File(root, "token");
        if (!token.isFile() || token.length() == 0) {
            byte[] bytes = new byte[32];
            new SecureRandom().nextBytes(bytes);
            StringBuilder hex = new StringBuilder();
            for (byte b : bytes) hex.append(String.format(Locale.ROOT, "%02x", b & 0xff));
            write(token, hex.toString().getBytes(StandardCharsets.US_ASCII));
        }
        JobSessions sessions = new JobSessions(app, new File(root, "accounts.json"));
        JobServer created = new JobServer(root, sessions);
        created.setLogins(sessions);
        final JobSessions accountsOwner = sessions;
        // The ACP redaction rules (lab/shared/acp_redaction_rules.json, the APK asset) come first: without them no frame can be masked, so there is no ACP broker
        // (every /v1/acp route is 503 acp_disabled) and the rest of the job server runs.
        if (acpRulesLoaded(app)) {
            AcpLaunchers.Real launcher = new AcpLaunchers.Real(app);
            acpLauncher = launcher;
            AcpBroker.Config acpConfig = AcpBroker.appConfig();
            acpConfig.limits = appLimits(app); // several tasks at once (D86): by device size, per agent, memory and the Claude login
            acpConfig.previewer = BrowserHost.previewer(app); // GET .../preview: an HTML page of the task as pictures, drawn by pba-browser's WebView (docs/BROWSER.md)
            acpConfig.browser = BrowserHost.live(app); // GET .../browser/frame and the user's turn at the page: the same WebView the agent uses (docs/BROWSER.md "Live view and taking the page over")
            AcpBroker broker = new AcpBroker(directory(new File(root, "acp")), launcher, new DeviceGate(app), new AcpBroker.Accounts() {
                @Override public Boolean signedIn(String harness) { return accountsOwner.signedIn(harness); }

                @Override public void taskSucceeded(String harness) { accountsOwner.flows.jobSucceeded(harness, null); }
            }, acpConfig, null);
            boolean contained;
            if (!brokerEverStopped) {
                contained = AuthLabApplication.sweepContained();
            } else if (AuthLabApplication.sweepContained() && retiredCleanly) {
                // The app-start sweep already confirmed no prior PID remained, and the retired broker stopped every adapter cleanly (all GONE):
                // skip a UID-wide sweep so an active sign-in or local session is never disturbed, and clear any residual holder entries as defense-in-depth.
                releaseStaleAcpHolders();
                contained = true;
            } else {
                contained = sweepExclusively();
                if (contained) releaseStaleAcpHolders();
            }
            broker.start(contained, new AcpBroker.Containment() {
                @Override public boolean retry() { return sweepExclusively(); }
            });
            acp = broker;
            created.setAcp(broker);
        }
        created.setServiceStatus(new Supplier<String>() {
            @Override public String get() { return AlwaysOn.status(app).toString(); }
        });
        int port = JobServer.port(app.getPackageName());
        created.start(port);
        server = created;
        PhoneGateway.ensureStarted(app, port, root);
    }

    /** Loads the shared redaction rules from the APK asset; false (logged, no ACP broker) when it is missing or invalid. */
    private static boolean acpRulesLoaded(Context app) {
        try {
            AcpFrames.useRules(app.getAssets().open("acp_redaction_rules.json"));
            return true;
        } catch (IOException | RuntimeException refused) {
            android.util.Log.e("JobSessions", "ACP sessions are off: " + refused.getMessage());
            return false;
        }
    }

    /**
     * Versions are the packaged ones from build-provenance.json, not a --version run: a probe process would be inside
     * the sweep of a running job (ProcessSupervisor stops every app process).
     */
    private JobSessions(Context context, File accounts) {
        this.context = context;
        this.flows = new LoginFlows(new Launcher(), Wire.LOGIN_SECONDS, accounts);
        JSONObject harnesses = null;
        try {
            harnesses = new JSONObject(new String(readAsset(context, "build-provenance.json"), StandardCharsets.UTF_8)).getJSONObject("harnesses");
        } catch (Exception ignored) { }
        for (String[] row : HARNESSES) {
            JSONObject entry = harnesses == null ? null : harnesses.optJSONObject(row[0]);
            versions.put(row[0], entry == null || entry.optString("version", "").isEmpty() ? null : entry.optString("version"));
        }
    }

    @Override public Map<String, String> versions() { return versions; }

    @Override public Object accounts() { return flows.accounts(); }
    @Override public Object start(Map<?, ?> request, int[] status) { return flows.start(request, status); }
    @Override public Object get(String id, int[] status) { return flows.get(id, status); }
    @Override public Object input(String id, Map<?, ?> request, int[] status) { return flows.input(id, request, status); }
    @Override public Object cancel(String id, int[] status) { return flows.cancel(id, status); }
    @Override public Object logout(String harness, Map<?, ?> request, int[] status) { return flows.logout(harness, request, status); }

    /**
     * Starts a login or status SessionRunner under AuthLabActivity.LOCK, the way prepare() starts a job: Busy while any
     * session is alive. The session runs on its own thread; LoginFlows watches it through the store, and only a
     * link, a device code, the exit code and the flags ever leave it (never the screen).
     */
    private final class Launcher implements LoginFlows.Launcher {
        @Override public int tasks(String harness) { return tasksOf(harness); }
        @Override public String missing(String harness) { return ModuleStore.missing(context, harness); }

        @Override public boolean stopTasks(String harness) {
            AcpBroker broker = acp;
            return broker == null || broker.stopTasks(harness, 45_000);
        }

        @Override public LoginFlows.Session launch(String harness, String provider, String action, int timeoutSeconds) throws IOException, LoginFlows.Busy {
            try {
                if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IOException("interrupted");
            }
            final SessionRunner session;
            // Idle adapters are parked first (docs/ACP.md 9.2); a running turn or a pending request keeps the device: the sign-in is refused as when a job has it.
            AcpBroker broker = acp;
            if (broker != null && !broker.yieldDevice(8000)) throw new LoginFlows.Busy();
            // A process an earlier task left that its own stop could not reach is stopped by SessionRunner's quiet point, once this session holds the device
            // (docs/ACP.md 9.6); one that cannot be stopped fails the session. Refusing here would leave it there for ever.
            synchronized (AuthLabActivity.LOCK) {
                if (AuthLabActivity.busyReason() != null) throw new LoginFlows.Busy();
                if (!acpHolders.isEmpty()) throw new LoginFlows.Busy();
                try {
                    session = new SessionRunner(context, action, harness, provider, null, null, String.valueOf(timeoutSeconds));
                } catch (IOException error) {
                    throw error;
                } catch (Exception error) {
                    throw new IOException(String.valueOf(error));
                }
                AuthLabActivity.active = session;
            }
            final LoginSession login = new LoginSession(session);
            Thread thread = new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        session.run();
                    } catch (Throwable error) { // run() has swept by now; the flag below is all LoginFlows needs to know
                        login.failed = true;
                    } finally {
                        login.done = true; // ended() only now: a failure is published before the session counts as over
                    }
                }
            }, "login-session");
            thread.setDaemon(true);
            thread.start();
            return login;
        }
    }

    /** The tasks of {@code harness} the phone sees as running or waiting: ACP turns that are starting, running, waiting for an answer or queued. Never another agent's. */
    private static int tasksOf(String harness) {
        AcpBroker broker = acp;
        return broker == null ? 0 : broker.activeTasks(harness);
    }

    /** A SessionRunner as LoginFlows sees it: the store's link and code lists, the exit and the flags. */
    private static final class LoginSession implements LoginFlows.Session {
        private final SessionRunner session;
        volatile boolean failed, done;

        LoginSession(SessionRunner session) { this.session = session; }

        @Override public List<String> links() {
            // The channel link (Mistral Vibe) is in memory only; the printed ones come from the store's redacted text.
            List<String> all = session.channelLinks();
            all.addAll(strings(session.store.opt("links")));
            return all;
        }
        @Override public List<String> codes() { return strings(session.store.opt("device_codes")); }
        @Override public boolean ended() { return done && !session.alive(); }
        @Override public Integer exit() {
            Object exit = session.store.opt("exit_code");
            return exit instanceof Integer ? (Integer) exit : null;
        }
        @Override public boolean timedOut() { return session.store.optBoolean("timed_out"); }
        @Override public boolean cancelled() { return session.cancelled; }
        @Override public boolean storeFailed() { return failed || session.store.has("vault_error") || session.store.has("error"); }
        @Override public void cancel() { session.cancel(); }

        /** Appends exactly this text to files/sessions/&lt;id&gt;/input (LoginFlows adds the flow's submit key); SessionRunner's loop forwards it to the harness's stdin and erases the file at the end. */
        @Override public void send(String text) throws IOException {
            if (!session.alive()) throw new IOException("session is not alive");
            session.store.appendInput(text);
        }

        /** Antigravity's sign-in finished and SessionRunner ended the session on purpose (AgyLogin). */
        @Override public boolean signedIn() { return session.store.optBoolean("login_done"); }
        @Override public boolean removed() { return session.store.optBoolean("signout_removed"); }
        @Override public boolean started() { return session.store.optBoolean("signout_started"); }
        @Override public boolean leftover() { return session.store.optBoolean("signout_residue"); }

        private static List<String> strings(Object array) {
            List<String> out = new ArrayList<>();
            if (array instanceof JSONArray) for (int i = 0; i < ((JSONArray) array).length(); i++) out.add(((JSONArray) array).optString(i, null));
            return out;
        }
    }

    @Override public JobServer.Run prepare(String jobId, String harness, String prompt, File work, int timeoutSeconds) throws Exception {
        // A SessionRunner announces itself to the service and the sweep stops every app process: not before it is done.
        try {
            if (!AuthLabApplication.awaitStartupContained()) return null; // the job stays queued; the worker asks again in 1 s (until the sweep is confirmed)
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return null;
        }
        AcpBroker broker = acp;
        if (broker != null && !broker.yieldDevice(0)) return null; // an idle adapter is being parked, or a turn runs: the job stays queued
        // A process an earlier task left is stopped by SessionRunner's quiet point (docs/ACP.md 9.6), once the job holds the device.
        String provider = null, model = null;
        for (String[] row : HARNESSES) if (row[0].equals(harness)) { provider = row[1]; model = row[2]; }
        final String jobProvider = provider;
        final SessionRunner session;
        final long startedAt = System.currentTimeMillis(); // a sign-out of this agent that began later wins over this job's success (LoginFlows.jobSucceeded)
        synchronized (AuthLabActivity.LOCK) {
            if (AuthLabActivity.busyReason() != null) return null;
            if (!acpHolders.isEmpty()) return null;
            session = new SessionRunner(context, jobId, harness, provider, model, "agy".equals(harness) ? AGY_MODEL_PREFERENCE : null, prompt, work, timeoutSeconds);
            AuthLabActivity.active = session;
        }
        return new JobServer.Run() {
            @Override public File log() { return session.store.output; }
            @Override public void cancel() { session.cancel(); }
            @Override public JobServer.Result run() {
                JobServer.Result result = new JobServer.Result();
                try {
                    session.run();
                } catch (Throwable error) { // an Error too: SessionRunner has swept by now, and the survivors below must still be reported
                    result.error = String.valueOf(error);
                }
                Object exit = session.store.opt("exit_code"), stray = session.store.opt("leftover_processes_stopped");
                result.exit = exit instanceof Integer ? (Integer) exit : null;
                result.stray = stray instanceof Integer ? (Integer) stray : null;
                result.timedOut = Boolean.TRUE.equals(session.store.opt("timed_out"));
                result.cancelled = session.cancelled;
                Object survivors = session.store.opt("surviving_processes");
                if (survivors instanceof JSONArray)
                    for (int i = 0; i < ((JSONArray) survivors).length(); i++) result.survivors.add(((JSONArray) survivors).optInt(i));
                // The state JobServer will give this job is exited (no error, no survivors, no cancel, no time-out) with exit 0:
                // the harness used its sign-in, so the account is signed in as of now. Any other outcome changes nothing.
                if (result.error == null && result.survivors.isEmpty() && !result.cancelled && !result.timedOut
                        && result.exit != null && result.exit == 0) flows.jobSucceeded(harness, jobProvider, startedAt);
                AcpBroker done = acp;
                if (done != null) done.deviceFreed(); // queued ACP sessions may start now
                return result;
            }
        };
    }

    private Boolean signedIn(String harness) {
        Object all = flows.accounts();
        if (!(all instanceof Map)) return null;
        Object list = ((Map<?, ?>) all).get("accounts");
        if (list instanceof List) for (Object item : (List<?>) list) {
            if (!(item instanceof Map) || !harness.equals(((Map<?, ?>) item).get("harness"))) continue;
            Object state = ((Map<?, ?>) item).get("state");
            return "signed_in".equals(state) ? Boolean.TRUE : "signed_out".equals(state) ? Boolean.FALSE : null;
        }
        return null;
    }

    /** True while an ACP session holds the device. AuthLabActivity's lab sessions and vault commands refuse to start meanwhile. */
    static boolean acpHoldsDevice() {
        synchronized (AuthLabActivity.LOCK) { return !acpHolders.isEmpty(); }
    }

    /**
     * What every local activity that needs the device to itself calls before it takes AuthLabActivity.LOCK (a lab or sign-in session, the vault
     * switch and its test, the sweep test), as a job and a sign-in over HTTP do: an idle ACP adapter is parked first (docs/ACP.md 9.2), a turn or a
     * pending request is never preempted. True when no adapter process tree is left; false while one runs, starts or is still being stopped.
     */
    static boolean yieldAcpDevice(long waitMillis) {
        AcpBroker broker = acp;
        return broker == null || broker.yieldDevice(waitMillis);
    }

    /** A download from Google Play released the device: queued conversations may start (a queued job asks again by itself). */
    static void deviceFreed() {
        AcpBroker broker = acp;
        if (broker != null) broker.deviceFreed();
    }

    /**
     * Runs the UID-wide containment sweep only while no local session (sign-in, job, lab run), Play download, or other sweep holds
     * the device, reserving {@link AuthLabActivity#sweepReservation} across the signals so new work cannot start mid-sweep (PR #233 review).
     */
    private static boolean sweepExclusively() {
        synchronized (AuthLabActivity.LOCK) {
            if (AuthLabActivity.busyReason() != null) return false;
            AuthLabActivity.sweepReservation = true;
        }
        try {
            return AuthLabApplication.sweepAgain();
        } finally {
            synchronized (AuthLabActivity.LOCK) {
                AuthLabActivity.sweepReservation = false;
            }
        }
    }

    /** Releases any quarantined gate entries left by a retired broker once a fresh exclusive sweep confirms no survivors remain. */
    private static void releaseStaleAcpHolders() {
        List<String> stale;
        synchronized (AuthLabActivity.LOCK) {
            stale = new ArrayList<String>(acpHolders);
            acpHolders.clear();
        }
        for (String id : stale) AgentService.end("acp-" + id);
    }

    /** The broker's gate: the device is free if no SessionRunner is alive and no other ACP holder has it. */
    private static final class DeviceGate implements AcpBroker.Gate {
        private final Context context;

        DeviceGate(Context context) { this.context = context; }

        @Override public boolean tryAcquire(String sessionId, String harness) {
            if (!AuthLabApplication.sweepDone()) return false; // an adapter must not start before the startup sweep has run
            synchronized (AuthLabActivity.LOCK) {
                if (acpHolders.contains(sessionId)) return true;
                if (AuthLabActivity.busyReason() != null) return false;
                try { SignOutFiles.clearStaging(context.getFilesDir()); } catch (java.io.IOException blocked) { return false; } // proves both staging paths clean; lifts a block once gone
                acpHolders.add(sessionId);
            }
            AgentService.begin(context, "acp-" + sessionId, harness, ACP_WAKE_MILLIS); // foreground service and wake lock while the gate is held
            return true;
        }

        @Override public void release(String sessionId) {
            boolean mine;
            synchronized (AuthLabActivity.LOCK) {
                mine = acpHolders.remove(sessionId);
            }
            if (mine) AgentService.end("acp-" + sessionId);
        }
    }
}
