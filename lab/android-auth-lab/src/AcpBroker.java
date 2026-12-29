package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The ACP broker of docs/ACP.md for the app: the routes under /v1/acp (served by JobServer, behind its bearer token), the table
 * of sessions, the harness list with its probe cache, the device gate and the one-live-adapter rule (S3). Plain Java, no Android
 * classes: the adapters come from an AcpAdapters.Launcher and the gate from an AcpBroker.Gate, so the workstation test runs the
 * same code with a fake agent (tests/AcpServe.java).
 *
 * Locks: this object's monitor guards the registry, the live set and the idempotency table and is never held across a call
 * out (gate, launcher, a session). A session's own monitor guards the session; its AcpLifecycle (docs/ACP.md 9.7) has a monitor of its own that is
 * innermost. gateLock serializes every change of a lifecycle's reservation (the slot in the live set and the gate): it is taken before a
 * lifecycle's monitor and never while a session's monitor is held.
 *
 * The reservation (docs/ACP.md 9.7): a session's slot and gate belong to its lifecycle, which is the only one that says when they are given
 * back (when it is gone; the gate also when an idle live adapter needs none). admit() grants them for a start, syncReservation() brings them in
 * line with what the lifecycle wants after each of its transitions.
 *
 * The device (app mode): at most one adapter process tree exists (maxLive = 1). The broker holds the gate for a session while
 * the session starts, runs a turn or waits on a request; an idle adapter holds none. Before a job or a sign-in takes the gate
 * it calls yieldDevice(): idle adapters are parked (their process tree is stopped) and the call says whether the device is
 * free of adapters; a running turn or a pending request is never preempted, so the job waits behind it exactly as it waits
 * behind another job. While a job waits, no queued session starts an adapter (jobs go first). A queued session retries on the
 * tick (every 100 ms) and when the device is freed.
 */
final class AcpBroker implements JobServer.Acp {
    static final String VERSION = "1";
    static final long PAGE_BYTES = 900 * 1024;
    /** adapter.log of a session: redacted stderr, capped. */
    static final long ADAPTER_LOG_BYTES = 2L << 20;
    /** A session whose adapter could not be confirmed stopped is tried again this often, at most MAX_STOP_RETRIES times by the timer (close and delete try too). */
    static final long STOP_RETRY_MILLIS = 60_000;
    static final int MAX_STOP_RETRIES = 5;
    private static final Pattern SESSION_PATH = Pattern.compile("/v1/acp/sessions/([0-9a-f]{16})(?:/(events|transcript|files|ls|file|preview|attach|rpc|close|delete|fork|browser/(?:frame|hold|release|input)))?");
    /** At most this many file streams (GET .../file) at a time per host (docs/ACP.md section 4): each holds one of the job server's 16 workers for as long as it runs. */
    static final int FILE_STREAMS = 3;
    private static final long KEY_MILLIS = 24L * 3600 * 1000;
    private static final long JOB_WAIT_MILLIS = 3000;

    /** The device gate as the broker uses it. The app's is JobSessions' (AuthLabActivity.LOCK, AgentService). */
    interface Gate {
        /** Takes the device for the session if it is free (or already the caller's) without waiting for anyone; false if busy. */
        boolean tryAcquire(String sessionId, String harness);
        /** Gives it back. Idempotent. */
        void release(String sessionId);
    }

    /** Whether a harness is signed in on this device (the app's accounts cache): null when unknown. */
    interface Accounts {
        Boolean signedIn(String harness);

        /**
         * A conversation turn of this harness ended normally (stop reason end_turn, no error): the harness used its sign-in, so the account is signed
         * in as of now. The only proof a harness with no status command (Antigravity) can get, and what a one-shot job already gives (#110, #140 R6-28).
         */
        default void taskSucceeded(String harness) { }
    }

    interface Clock {
        long millis();
    }

    /** The timers and limits. The defaults are the contract's; the test server shortens them (docs/ACP.md 9.5). */
    static final class Config {
        long idleParkMillis = 300_000, pendingTtlMillis = 86_400_000L, cancelGraceMillis = 30_000, stallMillis = 1_800_000,
            exitDrainMillis = 15_000, startTimeoutMillis = 120_000, termGraceMillis = 5_000, tickMillis = 100;
        /** A delete that cannot reach gone within this (real time) is refused 409 not_stopped; shutdown waits this long for the stops and launches in flight (docs/ACP.md 9.7). */
        long deleteWaitMillis = 60_000, shutdownWaitMillis = 15_000;
        /** How long a stop waits for the pipe pumps of the adapter it stopped (adapter.log must not be touched by an old epoch after that). */
        long pumpJoinMillis = 3_000;
        int maxSessions = 200, maxPending = 64, longPolls = 8, maxLive = 1, maxFrameBytes = 8 << 20;
        /** App mode, several tasks at once (D86, AcpLimits): the device-size, per-agent, memory and login rules. Null (tests, Linux): maxLive alone decides. */
        AcpLimits.Environment limits;
        long logBytes = 8L << 20;
        /** The most encoded bytes of replayed session/update frames one import keeps in memory (docs/ACP.md 6.7); more is a 422 import_failed, the adapter stopped, nothing published. */
        long importBytes = 32L << 20;
        /** Prompts that may wait behind a running turn (docs/ACP.md 6.4); a ninth is 409 queue_full. */
        int sendNextMax = 8;
        /** How long a one-shot adapter operation (a delete asking the harness, docs/ACP.md 6.6) may take in all, from the wait for the device to the adapter's answer. */
        long harnessOpWaitMillis = 30_000;
        /**
         * The idle scan that fills the importable count (docs/ACP.md 6.7): how long after a good scan the next scan of the same agent is due; 0 turns the scan off (the default, so a test
         * or a tool that builds a broker never gets an adapter it did not ask for). The app turns it on ({@link #IMPORT_SCAN_MILLIS}). The first scan comes importScanFirstMillis after
         * the broker started; a scan that found the device busy or failed is tried again after {@link AcpImportable#RETRY_MILLIS}.
         */
        long importScanMillis = 0, importScanFirstMillis = 300_000, importScanRetryMillis = AcpImportable.RETRY_MILLIS;
        /** Test knob: false answers 404 on {@code GET /v1/acp/importable}, as a host older than the route does (the phone then hides its entry). */
        boolean importableRoute = true;
        /** Which call brings a parked session's context back first when the adapter offers both (docs/ACP.md 9.3): "resume" (the default) or "load" (the old order, for measuring both). Test knob. */
        String reviveFirst = "resume";
        /** How long one revival call (session/resume, session/load) may stay unanswered before it counts as failed (docs/ACP.md 9.3, never longer than what is left of startTimeoutMillis). */
        long reviveWaitMillis = 45_000;
        /**
         * Continue in Claude (docs/ACP.md 6.10). remoteIdleParkMillis: how long an idle session that is connected to the Claude app waits before it parks (never less than idleParkMillis).
         * nativeQuietMillis: a turn the Claude app started ends when the adapter has been silent this long with no tool running and nothing pending (after a Stop only its result, or the stop of the adapter after cancelGraceMillis, ends it).
         * remoteOpMillis: how long a /remote-control call may stay unanswered. remoteOfferWaitMillis: how long a start waits for the adapter to advertise the command
         * before it goes on without. remoteSettleMillis: after a turn ends, how long the adapter's trailing words are not taken for new work (and the first turn's re-advertising is waited for).
         */
        long remoteIdleParkMillis = 1_800_000, nativeQuietMillis = 120_000, remoteOpMillis = 30_000, remoteOfferWaitMillis = 2_000, remoteSettleMillis = 3_000;
        /**
         * Capability flags for unstable ACP methods, by name; "fork" turns on session/fork (docs/ACP.md 6.8). Default none. The app takes it from the test-mode intent
         * extra acp_unstable (in memory only, like acp_unproven).
         */
        java.util.Set<String> unstable = new java.util.TreeSet<String>();
        String backend = "app";
        /**
         * Harnesses known to load a session only under the directory it was recorded with (docs/ACP.md 6.7), by name, with the note shown for them. They can neither import
         * nor fork. Default: omp. Tests replace it (AcpServe --cwd-bound).
         */
        java.util.Map<String, String> cwdBound = defaultCwdBound();
        /** Draws a page of the work folder for GET .../preview (docs/ACP.md section 4); null (the default) answers 501 preview_unavailable. The app sets {@link BrowserHost#preview}. */
        AcpPreview.Previewer previewer;
        /** How long one GET .../preview may take in all (the wait for the browser included); a test shortens it. */
        long previewMillis = AcpPreview.MILLIS;
        /**
         * The live view of the agent's browser page and the user's turn at it (docs/BROWSER.md "Live view and taking the page over"); null (the default) answers 501 browser_unavailable
         * on the four .../browser/... routes and leaves {@code browser} out of the snapshot. The app sets {@link BrowserHost#live}.
         */
        AcpBrowserLive browser;
        /** The time allowed for a browser mutation, including waiting behind another phone request; attach uses the same bound. */
        long browserMillis = 20_000;
    }

    /** The app's period between idle scans of one agent (docs/ACP.md 6.7): 6 hours. */
    static final long IMPORT_SCAN_MILLIS = 6L * 3_600_000L;

    /** The configuration the app runs with: the defaults plus the idle scan of the importable count (docs/ACP.md 6.7). Tests build {@code new Config()}, which scans never. */
    static Config appConfig() {
        Config config = new Config();
        config.importScanMillis = IMPORT_SCAN_MILLIS;
        return config;
    }

    /** What the broker waits for the adapter after the answers, beyond the term grace: the confirmed stop (docs/ACP.md 6.7). */
    static final long STOP_SLACK_MILLIS = 15_000;

    /** How long an import's or a fork's adapter has for its answers once it runs (a load replays a whole conversation; 120 s by default). */
    static long loadAnswerMillis(Config cfg) { return 4 * cfg.harnessOpWaitMillis; }

    /**
     * The most one import or fork takes in the broker, from the wait for the device to the confirmed stop: waitMillis + answerMillis + the stop
     * (term grace and slack). 170 s by default. Every connection deadline that carries these two routes (JobServer.LONG_OPERATION_SECONDS,
     * PhoneListener.LOAD_SECONDS, PhoneLink.LOAD_READ_MILLIS, lab/client/phonelink.py LOAD_TIMEOUT) stays above it; AcpCoreCheck asserts that.
     */
    static long loadWorstCaseMillis(Config cfg) { return cfg.harnessOpWaitMillis + loadAnswerMillis(cfg) + cfg.termGraceMillis + STOP_SLACK_MILLIS; }

    /**
     * The app's containment of processes the broker does not own (docs/ACP.md 9.7, startup): the verdict of the start sweep is given to
     * {@link #start(boolean, Containment)}, and a quarantine that was saved on disk is retried through {@link #retry()}, which runs the sweep again.
     */
    interface Containment {
        /** True when every process of an earlier instance is confirmed gone (no survivors, no error). May block; called on a worker. */
        boolean retry();
    }

    /** For tests and backends without a start sweep: nothing was left, nothing is left. */
    static final Containment CONTAINED = new Containment() { @Override public boolean retry() { return true; } };

    /** What a route answers: a status and a JSON object, or a session's work directory to stream as tar. */
    static final class Reply {
        final int status;
        final Map<String, Object> body;
        /** Added to the body when it is written (for example the controller of a 409 not_controller). */
        final Map<String, Object> extra = new LinkedHashMap<String, Object>();
        final Map<String, String> headers = new LinkedHashMap<String, String>();
        File tar;
        JobServer.FileStream file;

        private Reply(int status, Map<String, Object> body) { this.status = status; this.body = body; }

        static Reply ok(Map<String, Object> body) { return new Reply(200, body); }

        static Reply of(int status, Map<String, Object> body) { return new Reply(status, body); }

        static Reply error(int status, String code, String message) {
            return new Reply(status, AcpJson.object("error", message, "code", code));
        }

        static Reply busy() {
            Reply reply = new Reply(503, AcpJson.object("error", "too many long-polls are open; try again", "code", "busy", "retry_after", AcpJson.num(1)));
            reply.headers.put("Retry-After", "1");
            return reply;
        }

        /** 503: a one-shot operation could not get the device within harness_op_wait (docs/ACP.md 6.7): a turn runs or a request is pending. */
        static Reply deviceBusy() {
            Reply reply = new Reply(503, AcpJson.object("error", "the device is busy with a running turn; try again", "code", "busy", "retry_after", AcpJson.num(2)));
            reply.headers.put("Retry-After", "2");
            return reply;
        }

        /** 429: the adapter's outgoing queue is full or too many of its setting calls are unanswered; nothing was recorded (docs/ACP.md 6.2). */
        static Reply tooMany() {
            Reply reply = new Reply(429, AcpJson.object("error", "the agent has too many requests waiting; try again", "code", "busy", "retry_after", AcpJson.num(2)));
            reply.headers.put("Retry-After", "2");
            return reply;
        }

        static Reply tar(File root) {
            Reply reply = new Reply(200, null);
            reply.tar = root;
            return reply;
        }

        /** 200 with one opened file as the whole reply: JobServer writes the head and the bytes and closes it. */
        static Reply file(JobServer.FileStream opened) {
            Reply reply = new Reply(200, null);
            reply.file = opened;
            return reply;
        }

        /** 503: three file streams already run; the phone tries again. */
        static Reply filesBusy() {
            Reply reply = new Reply(503, AcpJson.object("error", "the device is busy with files; try again", "code", "busy", "retry_after", AcpJson.num(1)));
            reply.headers.put("Retry-After", "1");
            return reply;
        }
    }

    /** What the adapter's own initialize said, cached per adapter version (GET /v1/acp/harnesses). */
    private static final class Probe {
        String version;
        Long protocolVersion;
        Map<String, Object> capabilities, info;
        List<Object> authMethods;
        String defaultMode;
    }

    private static final class Idem {
        String sha256, id;
        long created;
        boolean pending;

        Idem(String sha256, String id, long created, boolean pending) { this.sha256 = sha256; this.id = id; this.created = created; this.pending = pending; }
    }

    final Config cfg;
    final AcpAdapters.Launcher launcher;
    final ExecutorService executor = Executors.newCachedThreadPool(daemon("acp-worker"));
    private final Gate gate;
    private final Clock clock;
    private final File root, sessionsDir, probeOwners;
    private final Accounts accounts;
    private final Map<String, AcpSession> sessions = new HashMap<String, AcpSession>();
    private final Map<String, Idem> keys = new HashMap<String, Idem>();
    private final Set<Object> live = new HashSet<Object>();
    private final Map<String, Probe> probes = new HashMap<String, Probe>();
    private final Object gateLock = new Object(), tickLock = new Object();
    /** One one-shot adapter operation (a capability probe included) runs at a time per backend (docs/ACP.md 6.6). */
    private final java.util.concurrent.locks.ReentrantLock oneShotLock = new java.util.concurrent.locks.ReentrantLock();
    /** The operation that holds oneShotLock is one that waits for its turn (a delete): a list, an import or a fork then waits too, within harness_op_wait (docs/ACP.md 6.6). */
    private volatile boolean waiterHolds;
    private final AtomicInteger polls = new AtomicInteger(), fileStreams = new AtomicInteger(), previews = new AtomicInteger();
    private final AtomicInteger activeHelpers = new AtomicInteger();
    /** Count of admitted request handlers still executing (guarded by this). */
    private int activeRequests;
    /** Innermost lock. BrowserHold can register a release here without acquiring the broker or a session monitor. */
    private final Object logWriters = new Object();
    private int activeTakeovers, pendingBrowserReleases; // guarded by logWriters
    private boolean logShutdown, closingLogs; // guarded by logWriters
    private volatile boolean logsClosed;
    /** Test seam invoked after admission and before routing (null in production). */
    volatile Runnable beforeRoute;
    /** Test seam invoked after browserReleased() admission and before session.browserReleased() (null in production). */
    volatile Runnable beforeBrowserRelease;
    private final SecureRandom random = new SecureRandom();
    private volatile long jobWaitUntil;
    private volatile boolean stopped;
    private volatile boolean retired;
    /** Capability probes in flight or quarantined: each is a lifecycle of its own (no session), so a probe's launch, stop, quarantine, retry and shutdown follow docs/ACP.md 9.7. Guarded by this. */
    private final List<AcpLifecycle> probeLives = new ArrayList<AcpLifecycle>();
    /**
     * A session directory that an unconfirmed one-shot process (an import, a fork, a harness delete) may still work in (docs/ACP.md 9.7): it is never deleted, and the
     * session of it never published or deleted, while the one-shot's lifecycle is not confirmed gone. discard: the operation failed or was refused, so the directory
     * goes once containment is confirmed. Guarded by this.
     */
    private final List<Retained> retained = new ArrayList<Retained>();

    private static final class Retained {
        final AcpLifecycle life;
        final File dir;
        /** A fork's source session: its lease lasts as long as the unconfirmed adapter may still read it. */
        final AcpSession lease;
        boolean discard;

        Retained(AcpLifecycle life, File dir, AcpSession lease) { this.life = life; this.dir = dir; this.lease = lease; }
    }
    private int creating;
    /** An import is under way (one at a time, docs/ACP.md 6.7). Guarded by this. */
    private boolean importing;
    private Thread ticker;
    /** The importable count's cache and scan schedule (docs/ACP.md 6.7); {@code scanning}: a scan runs (never two); {@code startedMillis}: when start() ran. */
    private final AcpImportable importable;
    private final AtomicBoolean scanning = new AtomicBoolean();
    private volatile long startedMillis;
    /** The lifecycle of the idle scan's one-shot while it lives (docs/ACP.md 6.7): the one adapter a user's start, prompt or job stops at once instead of waiting for it. */
    private volatile AcpLifecycle scanLife;

    AcpBroker(File root, AcpAdapters.Launcher launcher, Gate gate, Accounts accounts, Config cfg, Clock clock) throws IOException {
        this.root = root; this.launcher = launcher; this.gate = gate; this.accounts = accounts; this.cfg = cfg;
        importable = new AcpImportable(cfg.importScanRetryMillis);
        this.clock = clock != null ? clock : new Clock() { @Override public long millis() { return System.currentTimeMillis(); } };
        sessionsDir = new File(root, "sessions");
        probeOwners = new File(root, "probe-owners");
        if (!sessionsDir.isDirectory() && !sessionsDir.mkdirs()) throw new IOException("cannot create " + sessionsDir);
    }

    long nowMillis() { return clock.millis(); }

    double now() { return clock.millis() / 1000.0; }

    /** A turn of {@code harness} ended normally: the app's accounts cache records it as signed in ({@link Accounts#taskSucceeded}). */
    void taskSucceeded(String harness) { if (accounts != null) accounts.taskSucceeded(harness); }

    /**
     * Loads the sessions on disk (a session that was running is marked host_restarted and parked: docs/ACP.md 5.5) and starts
     * the tick. Call once, before the first request, and after the startup sweep (an adapter must not exist before it).
     */
    void start() { start(true, CONTAINED); }

    /**
     * startupContained: the start sweep finished with no survivors and no error. A session that was saved failed/not_stopped is quarantined until
     * that is true (docs/ACP.md 9.7); with survivors or an error it stays quarantined, holds the slot and the gate, and the retry timer runs the
     * containment again (retry).
     */
    void start(boolean startupContained, Containment containment) {
        this.containment = containment;
        if (cfg.browser != null) cfg.browser.listen(new AcpBrowserLive.Released() {
            @Override public Runnable prepareRelease(String sessionId, String holderClient, String why) { return prepareBrowserRelease(sessionId, why); }
        });
        startedMillis = nowMillis();
        File[] dirs = sessionsDir.listFiles();
        if (dirs != null) for (File dir : dirs) {
            if (!dir.isDirectory() || !dir.getName().matches("[0-9a-f]{16}")) continue;
            AcpSession session = null;
            if (new File(dir, "state.json").isFile()) {
                try {
                    session = AcpSession.load(this, dir, startupContained);
                } catch (IOException | RuntimeException unreadable) {
                    System.err.println("acp: session " + dir.getName() + " is not readable: " + unreadable);
                }
            }
            if (session == null) { restoreOrphan(dir, startupContained); continue; } // damaged or missing metadata: its ownership record still counts
            synchronized (this) { sessions.put(session.id, session); }
            loadKey(dir);
            syncReservation(session.lifecycle());
        }
        restoreProbes(startupContained);
        startupBarrier(startupContained);
        ticker = daemon("acp-tick").newThread(new Runnable() { @Override public void run() { tickLoop(); } });
        ticker.start();
    }

    /**
     * Capability probes have a write-ahead ownership record like a session (docs/ACP.md 9.7): a file per probe in probe-owners/. A record that says "may
     * own" at startup means a probe's adapter may still run: with a false or unknown sweep verdict the probe comes back as a quarantined lifecycle that holds
     * slot and gate (so nothing is admitted beside it, with or without any session) and is retried; a confirmed verdict removes the records.
     */
    private void restoreProbes(boolean startupContained) {
        File[] files = probeOwners.listFiles();
        if (files == null) return;
        for (File file : files) {
            String name = file.getName();
            if (!name.endsWith(".json")) { file.delete(); continue; } // a half-written record: the last whole one (or none) stands
            OneShotRun run = new OneShotRun();
            AcpLifecycle life = new AcpLifecycle(this, null, name.substring(0, name.length() - 5), "probe", new File(root, "probe"), file, run);
            run.life = life;
            if (!life.loadOwnership() || startupContained) { life.discardOwnership(); continue; }
            synchronized (this) { probeLives.add(life); }
            life.restoreQuarantine(life.epoch(), false);
            String recorded = life.recordedWork();
            File recordedDir = recorded == null ? null : new File(recorded).getParentFile();
            if (recordedDir != null && sessionsDir.getAbsoluteFile().equals(recordedDir.getParentFile())) retain(life, recordedDir); // the directory of a session stays while its operation may run
            syncReservation(life);
        }
    }

    /**
     * Stops the tick and every adapter; the sessions stay on disk. For tests and an orderly exit. No new adapter starts once this began; the
     * stops and the launches in flight are waited for (bounded) before the executor goes.
     */
    void stop() {
        List<AcpSession> all;
        List<AcpLifecycle> probesNow;
        synchronized (this) { // the barrier: from here no session is registered and no lifecycle is admitted or launched (createSession, admit and the launch commit check it)
            if (stopped) return;
            stopped = true;
            all = new ArrayList<AcpSession>(sessions.values());
            probesNow = new ArrayList<AcpLifecycle>(probeLives);
        }
        wakePump();
        for (AcpSession session : all) session.shutdownBegin();
        for (AcpLifecycle probe : probesNow) probe.beginShutdown();
        for (AcpSession session : all) session.awaitShutdown(cfg.shutdownWaitMillis);
        for (AcpLifecycle probe : probesNow) probe.awaitShutdown(cfg.shutdownWaitMillis);
        awaitLogWriters(cfg.shutdownWaitMillis);
        closeDrainedLogs();
        executor.shutdown();
    }

    private void awaitLogWriters(long waitMillis) {
        long until = System.nanoTime() + Math.max(0L, waitMillis) * 1_000_000L;
        synchronized (logWriters) {
            logShutdown = true;
            while (activeTakeovers != 0 || pendingBrowserReleases != 0) {
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) break;
                try {
                    logWriters.wait(left);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
    }

    private void closeDrainedLogs() {
        synchronized (logWriters) {
            if (closingLogs || !logShutdown || activeTakeovers != 0 || pendingBrowserReleases != 0) return;
            closingLogs = true;
        }
        List<AcpSession> toClose;
        synchronized (this) { toClose = new ArrayList<AcpSession>(sessions.values()); }
        for (AcpSession session : toClose) session.closeLog();
        logsClosed = true;
    }

    /** True once stop() began: nothing new is registered, admitted or launched. */
    boolean isStopped() { return stopped; }

    /** Starts a tracked daemon helper thread (fallback tasks, remote-op worker, one-shot stderr drain) so {@link #isRetired()} waits for it. */
    Thread runFallback(String name, final Runnable task) {
        activeHelpers.incrementAndGet();
        Thread thread = new Thread(new Runnable() {
            @Override public void run() {
                try { task.run(); } finally { activeHelpers.decrementAndGet(); }
            }
        }, name);
        thread.setDaemon(true);
        thread.start();
        return thread;
    }

    private boolean threadsAndLifecyclesSettled() {
        if (!stopped) return false;
        Thread tick = ticker;
        if (tick != null && tick.isAlive()) return false;
        if (!executor.isTerminated()) return false;
        if (activeHelpers.get() != 0 || oneShotLock.isLocked()) return false;
        synchronized (logWriters) {
            if (!logShutdown || activeTakeovers != 0 || pendingBrowserReleases != 0) return false;
        }
        List<AcpSession> all;
        List<AcpLifecycle> probesNow;
        synchronized (this) {
            if (activeRequests != 0) return false;
            all = new ArrayList<AcpSession>(sessions.values());
            probesNow = new ArrayList<AcpLifecycle>(probeLives);
        }
        for (AcpSession session : all) if (!session.lifecycle().isSettled()) return false;
        for (AcpLifecycle probe : probesNow) if (!probe.isSettled()) return false;
        return true;
    }

    /**
     * Releases gate and slot reservations for every lifecycle confirmed GONE after shutdown (a late stop whose
     * reservationChanged() callback was dropped by the shut-down executor). Quarantined lifecycles keep theirs.
     */
    private void reconcileRetiredReservations() {
        List<AcpSession> all;
        List<AcpLifecycle> probesNow;
        synchronized (this) {
            all = new ArrayList<AcpSession>(sessions.values());
            probesNow = new ArrayList<AcpLifecycle>(probeLives);
        }
        for (AcpSession session : all) syncReservation(session.lifecycle());
        for (AcpLifecycle probe : probesNow) syncReservation(probe);
    }

    private boolean allGoneReservationsReleased() {
        List<AcpSession> all;
        List<AcpLifecycle> probesNow;
        synchronized (this) {
            all = new ArrayList<AcpSession>(sessions.values());
            probesNow = new ArrayList<AcpLifecycle>(probeLives);
        }
        for (AcpSession session : all) {
            AcpLifecycle life = session.lifecycle();
            if (life.state() == AcpLifecycle.State.GONE && (life.gateHeld() || life.slotHeld())) return false;
        }
        for (AcpLifecycle probe : probesNow) {
            if (probe.state() == AcpLifecycle.State.GONE && (probe.gateHeld() || probe.slotHeld())) return false;
        }
        return true;
    }

    private boolean tryLatchRetired() {
        if (retired) return true;
        if (!logsClosed || !threadsAndLifecyclesSettled() || !allGoneReservationsReleased()) return false;
        synchronized (this) {
            if (retired) return true;
            if (activeRequests != 0) return false;
            retired = true;
            return true;
        }
    }

    /** Non-blocking check: true once stop() ran, every worker/request/takeover/helper/lifecycle settled, and confirmed-GONE reservations are released. Irreversible once true. */
    boolean isRetired() {
        return tryLatchRetired();
    }

    /**
     * Waits up to {@code timeoutMillis} after {@link #stop()} for every thread, admitted request handler, committed takeover,
     * and state writer of this broker to finish, closes deferred logs, reconciles confirmed-GONE reservations, and latches retirement irreversibly.
     */
    boolean awaitRetired(long timeoutMillis) throws InterruptedException {
        if (retired) return true;
        if (!stopped) return false;
        long until = System.nanoTime() + timeoutMillis * 1_000_000L;
        Thread tick = ticker;
        if (tick != null && tick.isAlive()) {
            long left = Math.max(1L, (until - System.nanoTime()) / 1_000_000L);
            tick.join(left);
            if (tick.isAlive()) return false;
        }
        while (true) {
            if (threadsAndLifecyclesSettled()) {
                closeDrainedLogs();
                reconcileRetiredReservations();
                if (tryLatchRetired()) return true;
            }
            long left = (until - System.nanoTime()) / 1_000_000L;
            if (left <= 0) return false;
            if (!executor.isTerminated()) executor.awaitTermination(Math.min(left, 200L), TimeUnit.MILLISECONDS);
            else Thread.sleep(Math.min(left, 50L));
        }
    }

    /** True once {@link #isRetired()} and every session and probe ended GONE with its gate and slot released. */
    boolean allGone() {
        if (!isRetired()) return false;
        synchronized (this) {
            for (AcpSession session : sessions.values()) {
                AcpLifecycle life = session.lifecycle();
                if (life.state() != AcpLifecycle.State.GONE || life.gateHeld() || life.slotHeld()) return false;
            }
            for (AcpLifecycle probe : probeLives) {
                if (probe.state() != AcpLifecycle.State.GONE || probe.gateHeld() || probe.slotHeld()) return false;
            }
        }
        return true;
    }

    /** Runs a task on the broker's threads; after stop() it is dropped (the sessions are being shut down anyway). */
    void background(Runnable task) {
        try {
            executor.execute(task);
        } catch (java.util.concurrent.RejectedExecutionException stopping) {
            if (!stopped) throw stopping;
        }
    }

    private void tickLoop() {
        long lastPrune = 0;
        while (!stopped) {
            synchronized (tickLock) {
                try { tickLock.wait(cfg.tickMillis); } catch (InterruptedException interrupted) { return; }
            }
            long now = nowMillis();
            List<AcpSession> all;
            synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
            for (AcpSession session : all) {
                try { session.tick(now); } catch (RuntimeException broken) { System.err.println("acp tick " + session.id + ": " + broken); }
            }
            sweepProbes(now);
            reconcileToNumber();
            maybeScan(now);
            if (now - lastPrune > 60_000) { lastPrune = now; pruneKeys(); }
        }
    }

    /** The tick's pass over the probe and recovery lifecycles: unconfirmed stops are retried, finished ones are dropped (a test runs it at a chosen moment). */
    void sweepProbes(long now) {
        List<AcpLifecycle> probesNow;
        synchronized (this) { probesNow = new ArrayList<AcpLifecycle>(probeLives); }
        for (AcpLifecycle probe : probesNow) {
            probe.retryDue(now); // a probe's unconfirmed stop is retried like a session's
            syncIfNeeded(probe);
            AcpLifecycle.View view = probe.view();
            if (view.state == AcpLifecycle.State.GONE && !view.admitting && !view.settling && probe.started()) { if (probe.id.startsWith("probe-")) probe.discardOwnership(); synchronized (this) { probeLives.remove(probe); } releaseRetained(probe); } // one that was registered and has not begun its admission is not finished
        }
    }

    /** The probe and recovery lifecycles the broker tracks. For the tests. */
    synchronized int probeCount() { return probeLives.size(); }

    void wakePump() { synchronized (tickLock) { tickLock.notifyAll(); } }

    // --- the device ------------------------------------------------------------------------------------------------------

    /** Test seam (tests/AcpCoreCheck.java): run by every admission and every ensureGate before the gate lock, to hold a dispatcher on its way to the gate. Null in the app. */
    volatile Runnable beforeEnsureGate;
    /** Test seam: run by createSession just before the session is registered (a create that is on its way when shutdown begins). */
    volatile Runnable beforeRegister;
    /** Test seams of the lifecycle (launch return, stop start and end, retry timer, delete wait). Empty in the app. */
    volatile AcpLifecycle.Hooks hooks = new AcpLifecycle.Hooks();
    volatile Containment containment = CONTAINED;

    /**
     * The admission of a lifecycle that is gone (docs/ACP.md 9.7, start): a free slot (an idle adapter of another session is parked to make room;
     * this one retries on the tick) and the device gate, and in app mode no session may be quarantined. What was taken is the lifecycle's reservation;
     * the caller launches or cancels the admission. Never called with a session's monitor held.
     */
    boolean admit(AcpLifecycle life) { return admit(life, true); }

    /** Why a session that asked to start is waiting, or null (then the old word applies): the return of its last admission. Guarded by this. */
    private final Map<String, String> waitReasons = new HashMap<String, String>();

    synchronized String waitReason(String sessionId) { return waitReasons.get(sessionId); }

    /** The number of tasks at once in force: the user's, else the suggestion for this device; cfg.maxLive where there are no limits (tests, Linux). */
    int effectiveMax() {
        if (cfg.limits == null) return cfg.maxLive;
        return cfg.limits.chosenMax() > 0 ? cfg.limits.chosenMax() : AcpLimits.suggested(cfg.limits.totalKb());
    }

    /**
     * The stop of a restored record (a quarantine from before the restart, no adapter of this app instance) runs the UID-wide stop. It needs no condition of its own: while
     * any restored row exists the table admits nothing (AcpTable rule 1), so no task of this instance runs and there is nothing of ours to kill; two such stops run one after
     * the other (sweepLock). The failure is counted by the lifecycle after the sweep returned, never before it started.
     */
    boolean retryContainmentAlone(AcpLifecycle life) {
        synchronized (sweepLock) { return containment.retry(); }
    }

    private final Object sweepLock = new Object();

    /**
     * preempt: a session's start parks another session's idle adapter to make room; a capability probe never does (it only runs while the device is free,
     * as before the lifecycle: reading the harness list must not park a user's idle session).
     */
    boolean admit(AcpLifecycle life, boolean preempt) {
        Runnable seam = beforeEnsureGate;
        if (seam != null) seam.run();
        List<AcpLifecycle> toPark = new ArrayList<AcpLifecycle>();
        boolean slotted = false, askScan = false;
        List<AcpLifecycle> backgroundRows = new ArrayList<AcpLifecycle>();
        // The Claude login's expiry is read here, outside the locks: a slow or odd file must not hold every admission. The memory reading is taken inside the decision, once.
        long loginAt = cfg.limits != null && "claude".equals(life.harness) ? cfg.limits.claudeLoginExpiresAt() : 0;
        int chosen = effectiveMax();
        synchronized (gateLock) {
            synchronized (this) {
                if (!stopped) {
                    List<AcpTable.Entry> rows = new ArrayList<AcpTable.Entry>(live.size());
                    for (Object entry : live) rows.add(((AcpLifecycle) entry).entry());
                    AcpLimits.Reading free = new AcpLimits.Reading() { @Override public long kb() { return cfg.limits == null ? 0 : cfg.limits.freeKb(); } };
                    AcpTable.Decision d = AcpTable.decide(rows, new AcpTable.Request(life.harness, !preempt), nowMillis() < jobWaitUntil, chosen, free, loginAt, nowMillis(), cfg.limits);
                    if (d.granted()) { live.add(life); life.setSlot(true); slotted = true; waitReasons.remove(life.id); } // committed here, before the lock is released
                    else {
                        if (sessions.containsKey(life.id)) waitReasons.put(life.id, d.reason); // only a session shows a reason: a probe's or a scan's attempt leaves nothing behind
                        waitReasons.keySet().retainAll(sessions.keySet());
                        askScan = d.stopBackground;
                        if (d.stopBackground) for (Object other : live) { AcpTable.Entry e = ((AcpLifecycle) other).entry(); if (other != life && e.background && (e.row == AcpTable.Row.STARTING || e.row == AcpTable.Row.LOADED)) backgroundRows.add((AcpLifecycle) other); } // only an active one: a quarantined probe is left to its own bounded retries // the row that blocks, whatever it is (scan, probe)
                        if (preempt && d.stopOneIdle) for (Object other : live) if (other instanceof AcpLifecycle && other != life && (d.reason.equals(AcpLimits.DEVICE_FULL) || ((AcpLifecycle) other).harness.equals(life.harness))) toPark.add((AcpLifecycle) other);
                    }
                }
            }
        }
        for (AcpLifecycle background : backgroundRows) background.stop(AcpLifecycle.Reason.PARK, true); // outside the lock; only if it is still active when the stop is elected
        if (askScan || (preempt && scanLife != null && scanLife != life)) yieldScan(); // a user task never shares the device with the idle scan: the scan is asked to stop at once; its row stays until its stop is confirmed
        for (AcpLifecycle other : toPark) if (other.session != null && other.session.parkIfIdle("preempted")) break; // one idle adapter is enough to make room for one task
        if (!slotted) return false; // the task waits on the tick
        synchronized (gateLock) {
            if (gate.tryAcquire(life.id, life.harness)) { life.setGate(true); return true; }
        }
        return false; // the caller cancels the admission, which gives the slot back
    }

    /**
     * Stops the idle scan's adapter, if one runs (docs/ACP.md 6.7): a session's start or revival and a job never wait behind it. The scan's ask ends with the adapter's
     * output, the scan counts as a busy try (retried later, the back-off rules unchanged), and its slot and gate are given back once the stop is confirmed.
     */
    private void yieldScan() {
        AcpLifecycle scan = scanLife;
        if (scan != null) scan.stop(AcpLifecycle.Reason.PARK, true);
    }

    /** The slots in use: adapters (and probes) the broker has reserved. For the tests of the lifecycle's invariants. */
    synchronized int liveSlots() {
        return live.size();
    }

    /** The recovery and probe lifecycles that are not gone (probes in flight or quarantined, placeholders of damaged sessions, the startup barrier): each holds a slot. For the tests. */
    int recoveryHeld() {
        List<AcpLifecycle> all;
        synchronized (this) { all = new ArrayList<AcpLifecycle>(probeLives); }
        int held = 0;
        for (AcpLifecycle life : all) if (life.state() != AcpLifecycle.State.GONE) held++;
        return held;
    }

    /** The lifecycle of a session, or null. For the tests of the lifecycle's invariants. */
    AcpLifecycle lifecycle(String sessionId) {
        AcpSession session;
        synchronized (this) { session = sessions.get(sessionId); }
        return session == null ? null : session.lifecycle();
    }

    /** A session, or null. For the tests of the fork lease and the delete claim, which race on the session's own monitor. */
    AcpSession session(String sessionId) {
        synchronized (this) { return sessions.get(sessionId); }
    }

    /** Takes the gate for a live adapter that is about to run a turn (the session has set busy). False if the device is busy. Never called with a session's monitor held. */
    /**
     * Only after the user lowered the number: with more rows than the number, a warm idle adapter that is not connected runs a turn only while fewer than the number are running
     * (the tick parks the idle excess; running and connected ones finish above it). Gate lock held.
     */
    private boolean overTheNumberHasRoom(AcpLifecycle life) {
        if (cfg.limits == null) return true;
        int max = effectiveMax(), rows = 0, running = 0;
        synchronized (this) {
            for (Object entry : live) {
                AcpLifecycle each = (AcpLifecycle) entry;
                if (each.entry().row != AcpTable.Row.NONE) rows++;
                if (each != life && each.gateHeld()) running++;
            }
        }
        return rows <= max || running < max;
    }

    /** The tick: with more rows than the number (the user lowered it), the idle adapters that are not connected to the Claude app and have the longest been idle are parked; running and connected ones finish. */
    private void reconcileToNumber() {
        if (cfg.limits == null) return;
        int max = effectiveMax(), rows = 0;
        List<AcpSession> idle = new ArrayList<AcpSession>();
        synchronized (this) {
            for (Object entry : live) {
                AcpLifecycle each = (AcpLifecycle) entry;
                AcpTable.Row row = each.entry().row;
                if (row != AcpTable.Row.NONE && row != AcpTable.Row.STOPPING) rows++; // a row that is already being stopped is leaving: it is not asked again
                if (row == AcpTable.Row.LOADED && each.session != null) idle.add(each.session);
            }
        }
        if (rows <= max) return;
        java.util.Collections.sort(idle, new java.util.Comparator<AcpSession>() { @Override public int compare(AcpSession a, AcpSession b) { return Long.compare(a.idleSince(), b.idleSince()); } });
        for (AcpSession session : idle) { if (rows <= max) break; if (session.parkIfIdleForNumber()) rows--; }
    }

    boolean ensureGate(AcpLifecycle life) {
        Runnable seam = beforeEnsureGate;
        if (seam != null) seam.run();
        synchronized (gateLock) {
            if (life.gateHeld()) return (life.session != null && life.session.connectedToClaude()) || overTheNumberHasRoom(life); // a grant kept from the last turn is no new grant: over the lowered number only a connected adapter goes on
            if (!life.slotHeld() || !overTheNumberHasRoom(life) || !gate.tryAcquire(life.id, life.harness)) return false; // the row is the place: a warm turn takes the device, not a second number
            life.setGate(true);
            return true;
        }
    }

    /** A transition changed what the lifecycle's reservation must hold: bring it in line, off the caller's thread (a caller may hold a session's monitor). */
    void reservationChanged(final AcpLifecycle life) {
        background(new Runnable() { @Override public void run() { syncReservation(life); wakePump(); } });
    }

    /**
     * Brings the reservation (slot, gate) in line with what the lifecycle wants (docs/ACP.md 9.7: held while it is not gone; the gate not for an idle
     * live adapter). The slot and the gate are given back only here and only when the lifecycle says so, which it does only when it is gone (or idle).
     * One lock serializes every change, so a give-back cannot race an admission. Never called with a session's monitor held.
     */
    void syncReservation(AcpLifecycle life) {
        synchronized (gateLock) {
            if (life.admitting()) return;
            boolean[] wants = life.wants();
            if (!life.slotHeld() && wants[0]) { synchronized (this) { live.add(life); } life.setSlot(true); } // a quarantine restored at startup
            if (life.gateHeld() && !wants[1]) { gate.release(life.id); life.setGate(false); }
            else if (!life.gateHeld() && wants[1] && life.slotHeld() && overTheNumberHasRoom(life) && gate.tryAcquire(life.id, life.harness)) life.setGate(true);
            if (life.slotHeld() && !wants[0]) {
                synchronized (this) { live.remove(life); notifyAll(); }
                life.setSlot(false);
            }
        }
    }

    /** The tick: a lifecycle that wants more or less than it holds (a gate that was busy when the stop ended) is brought in line. */
    void syncIfNeeded(AcpLifecycle life) {
        if (life.admitting()) return;
        boolean[] wants = life.wants();
        if (wants[0] != life.slotHeld() || wants[1] != life.gateHeld()) syncReservation(life);
    }

    /**
     * A session directory whose metadata (state.json) is missing or damaged is not served, and its data is left as it is for diagnosis, but it is not forgotten:
     * its ownership record decides. With a failed or unknown sweep it is always quarantined (a placeholder lifecycle that holds slot and gate and is retried);
     * with a confirmed sweep a record that says (or may say) it owns something is cleared durably, and a failed clearing keeps the placeholder quarantined.
     */
    private void restoreOrphan(File dir, boolean startupContained) {
        OneShotRun run = new OneShotRun();
        AcpLifecycle life = new AcpLifecycle(this, null, dir.getName(), "unknown", new File(dir, "work"), new File(dir, "ownership.json"), run);
        run.life = life;
        boolean mayOwn = life.loadOwnership(); // an unknown record counts as owning
        if (startupContained && !mayOwn) return;
        synchronized (this) { probeLives.add(life); }
        life.restoreQuarantine(life.epoch(), startupContained);
        syncReservation(life);
    }

    /**
     * A false or unknown start sweep names survivors (or failed) that no record may explain (an older host's probe, a scope nobody recorded): when nothing
     * else is quarantined, a placeholder holds slot and gate until a sweep confirms, so nothing is admitted beside processes that nobody owns.
     */
    private void startupBarrier(boolean startupContained) {
        if (startupContained) return;
        synchronized (this) {
            for (AcpSession session : sessions.values()) if (session.lifecycle().state() == AcpLifecycle.State.QUARANTINED) return;
            for (AcpLifecycle life : probeLives) if (life.state() == AcpLifecycle.State.QUARANTINED) return;
        }
        OneShotRun run = new OneShotRun();
        AcpLifecycle life = new AcpLifecycle(this, null, "startup-sweep", "unknown", new File(root, "probe"), null, run);
        run.life = life;
        synchronized (this) { probeLives.add(life); }
        life.restoreQuarantine(0, false);
        syncReservation(life);
    }


    boolean enterPoll() {
        while (true) {
            int now = polls.get();
            if (now >= cfg.longPolls) return false;
            if (polls.compareAndSet(now, now + 1)) return true;
        }
    }

    void leavePoll() { polls.decrementAndGet(); }

    /**
     * Called by a job or a sign-in before it takes the gate (JobSessions): idle adapters are parked, and while the caller
     * keeps asking no queued session starts one. Returns true when no adapter process tree is left (the device is the caller's
     * to take), false while a turn runs, a request is pending, an adapter is starting or an idle one is still being stopped.
     * waitMillis bounds how long to wait for a stop to finish (0: do not wait; the caller asks again, as a queued job does).
     * Never preempts a turn.
     */
    boolean yieldDevice(long waitMillis) {
        jobWaitUntil = nowMillis() + JOB_WAIT_MILLIS;
        yieldScan(); // a job or a sign-in never waits behind the idle scan
        List<AcpLifecycle> held = new ArrayList<AcpLifecycle>();
        synchronized (this) {
            for (Object entry : live) if (entry instanceof AcpLifecycle) held.add((AcpLifecycle) entry);
        }
        boolean busy = false;
        for (AcpLifecycle life : held) {
            if (life.session != null && life.session.parkIfIdle("preempted")) continue;
            String state = life.session == null ? "" : life.session.state(); // a probe has no session: it ends by itself
            if (state.equals("starting") || state.equals("running") || state.equals("requires_action") || state.equals("queued") || life.state() == AcpLifecycle.State.QUARANTINED) busy = true;
        }
        long deadline = nowMillis() + waitMillis;
        synchronized (this) {
            try {
                while (!live.isEmpty() && !busy && nowMillis() < deadline) wait(Math.max(1, Math.min(100, deadline - nowMillis())));
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
            return live.isEmpty();
        }
    }

    /** True while a conversation is a task the phone shows as working: starting, running, waiting for an answer or queued for the device. */
    private static boolean taskState(String state) {
        return state.equals("starting") || state.equals("running") || state.equals("requires_action") || state.equals("queued");
    }

    /** Tasks of this harness (and only this one) that run or wait for an answer or for the device; the sign-out of an agent asks (docs/PHONE_CLIENT.md 5.5). */
    int activeTasks(String harness) {
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        int count = 0;
        for (AcpSession session : all) if (session.harness.equals(harness) && taskState(session.state())) count++;
        return count;
    }

    /**
     * Stops the tasks of this harness the way the phone's Stop does (AcpSession.stopByHost: the running turn and everything queued behind it is cancelled,
     * a pending question is answered "cancelled", the adapter is asked to cancel and stopped after the grace), then waits up to waitMillis until none
     * is left. Other agents' sessions are never touched. True when no task of this harness is left.
     */
    boolean stopTasks(String harness, long waitMillis) {
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        for (AcpSession session : all) if (session.harness.equals(harness) && taskState(session.state())) session.stopByHost();
        long deadline = nowMillis() + waitMillis;
        while (activeTasks(harness) > 0 && nowMillis() < deadline) {
            try { Thread.sleep(100); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
        }
        return activeTasks(harness) == 0;
    }

    /** A job or sign-in released the device: queued sessions may start. */
    void deviceFreed() {
        jobWaitUntil = 0;
        wakePump();
    }

    // --- harnesses and probes -----------------------------------------------------------------------------------------

    void learned(String harness, Long protocol, Map<String, Object> capabilities, List<Object> authMethods, Map<String, Object> info) {
        synchronized (probes) {
            Probe probe = probes.get(harness);
            if (probe == null) { probe = new Probe(); probes.put(harness, probe); }
            probe.version = launcher.version(harness);
            probe.protocolVersion = protocol; probe.capabilities = capabilities; probe.authMethods = authMethods; probe.info = info;
        }
    }

    void learnedMode(String harness, String mode) {
        synchronized (probes) {
            Probe probe = probes.get(harness);
            if (probe == null) { probe = new Probe(); probe.version = launcher.version(harness); probes.put(harness, probe); }
            if (probe.defaultMode == null) probe.defaultMode = mode;
        }
    }

    private Map<String, Object> limits() {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("live_adapters", AcpJson.num(effectiveMax())); out.put("max_sessions", AcpJson.num(cfg.maxSessions));
        out.put("max_pending", AcpJson.num(cfg.maxPending)); out.put("long_polls", AcpJson.num(cfg.longPolls));
        out.put("log_bytes", AcpJson.num(cfg.logBytes)); out.put("max_frame_bytes", AcpJson.num(cfg.maxFrameBytes));
        out.put("body_bytes", AcpJson.num(JobServer.ACP_MAX_BODY)); out.put("page_bytes", AcpJson.num(PAGE_BYTES));
        out.put("wait_max", AcpJson.num(25));
        out.put("send_next_max", AcpJson.num(cfg.sendNextMax)); out.put("harness_op_wait", AcpJson.num(cfg.harnessOpWaitMillis / 1000.0)); out.put("revive_wait", AcpJson.num(cfg.reviveWaitMillis / 1000.0));
        out.put("idle_park", AcpJson.num(cfg.idleParkMillis / 1000.0)); out.put("pending_ttl", AcpJson.num(cfg.pendingTtlMillis / 1000.0));
        out.put("remote_idle_park", AcpJson.num(Math.max(cfg.idleParkMillis, cfg.remoteIdleParkMillis) / 1000.0)); out.put("native_quiet", AcpJson.num(cfg.nativeQuietMillis / 1000.0));
        out.put("cancel_grace", AcpJson.num(cfg.cancelGraceMillis / 1000.0)); out.put("stall", AcpJson.num(cfg.stallMillis / 1000.0));
        out.put("start_timeout", AcpJson.num(cfg.startTimeoutMillis / 1000.0)); out.put("term_grace", AcpJson.num(cfg.termGraceMillis / 1000.0));
        out.put("unstable", new ArrayList<Object>(cfg.unstable)); // the capability flags that are on (docs/ACP.md 4 and 6.8): always published, possibly empty
        return out;
    }

    /**
     * {@code probeNow} false ({@code ?probe=0}, issue #118 R2-22): the answer uses only the probes already cached and starts no adapter, so New task's
     * agent list comes at once; the capability fields of an agent never probed are absent (null), as while a session holds the device.
     */
    private Reply harnesses(boolean refresh, boolean probeNow, boolean testMode) {
        List<Object> list = new ArrayList<Object>();
        for (String name : AcpAdapters.names()) {
            if (AcpAdapters.isTest(name) && !testMode) continue;
            String reason = launcher.unavailable(name);
            boolean available = reason == null;
            Map<String, Object> item = new LinkedHashMap<String, Object>();
            item.put("name", name);
            item.put("available", available);
            if (!available) item.put("reason", reason);
            else if (launcher.unproven(name)) item.put("unproven", Boolean.TRUE); // test override only: wired, not yet proven on the tablet
            Probe probe = !available ? null : probeNow ? probe(name, refresh) : cachedProbe(name);
            AcpAdapters.Entry entry = AcpAdapters.entry(name);
            String version = probe != null && probe.info != null ? AcpJson.str(probe.info, "version") : null; // the adapter's own, from initialize
            if (version == null && available) version = launcher.version(name);
            Map<String, Object> adapterInfo = null;
            if (available) {
                adapterInfo = AcpJson.object("name", probe != null && AcpJson.str(probe.info, "name") != null ? AcpJson.str(probe.info, "name") : entry.adapter, "version", version);
                adapterInfo.put("deletes_harness_copy", probe != null && probe.protocolVersion != null ? AcpSession.deletesHarnessCopy(name, probe.capabilities) : null); // null while unprobed (docs/ACP.md 6.6)
                putCanFlags(adapterInfo, name, probe != null && probe.protocolVersion != null ? probe.capabilities : null); // docs/ACP.md 6.7
            }
            item.put("adapter", adapterInfo);
            Boolean signedIn = accounts == null ? null : accounts.signedIn(name);
            item.put("signed_in", signedIn);
            item.put("recommended_config", new LinkedHashMap<String, Object>(launcher.recommendedConfig(name))); // also for unavailable entries
            entry.putProtection(item); // asks_permission, enforces_modes, protection_note: also for unavailable entries
            if (probe != null && probe.protocolVersion != null) {
                item.put("protocol_version", AcpJson.num(probe.protocolVersion));
                item.put("agent_capabilities", probe.capabilities);
                item.put("auth_methods", probe.authMethods);
            }
            if (probe != null && probe.defaultMode != null) item.put("default_mode", probe.defaultMode);
            if (probe != null && probe.protocolVersion != null && cfg.unstable.contains("fork") && AcpSession.canFork(probe.capabilities)) item.put("fork", Boolean.TRUE); // docs/ACP.md 6.8
            if (AcpAdapters.continuesNative(name)) item.put("continue_native", Boolean.TRUE); // docs/ACP.md 6.10: this host can hand a task of this agent to the agent's own app
            list.add(item);
        }
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("harnesses", list); out.put("limits", limits()); out.put("backend", cfg.backend);
        return Reply.ok(out);
    }

    /** The cached answer of the adapter's initialize for the installed version, or null; never starts the adapter. */
    private Probe cachedProbe(String harness) {
        String version = launcher.version(harness);
        synchronized (probes) {
            Probe cached = probes.get(harness);
            return cached != null && cached.protocolVersion != null && (cached.version == null ? version == null : cached.version.equals(version)) ? cached : null;
        }
    }

    /** The cached answer of the adapter's initialize, or a new one (starts the adapter, sends initialize only: no model quota). */
    private Probe probe(String harness, boolean refresh) {
        String version = launcher.version(harness);
        synchronized (probes) {
            Probe cached = probes.get(harness);
            boolean fresh = cached != null && cached.protocolVersion != null && (cached.version == null ? version == null : cached.version.equals(version));
            if (fresh && !refresh) return cached;
        }
        Probe made = runProbe(harness, version);
        synchronized (probes) {
            if (made != null) {
                Probe old = probes.get(harness);
                if (old != null) made.defaultMode = old.defaultMode;
                probes.put(harness, made);
                return made;
            }
            return probes.get(harness); // the stale one, or none while a session or job has the device
        }
    }

    // --- the one-shot adapter operation ------------------------------------------------------------------------------------

    /** One request of a one-shot adapter operation: sent after initialize, and answered before the next goes out. */
    static final class Step {
        final String method;
        final Map<String, Object> params;

        Step(String method, Map<String, Object> params) { this.method = method; this.params = params; }
    }

    /**
     * The requests of a one-shot operation when they depend on what the adapter said: asked for the next one after initialize and after every answer, until it
     * returns null (a list of pages, a load after a lookup). Runs on the operation's own thread.
     */
    interface Plan {
        /** answers: the responses so far (null for one the adapter never answered). */
        Step next(Map<String, Object> initialize, List<Map<String, Object>> answers);
    }

    /** A plan that sends these requests in order, whatever the answers. */
    private static Plan fixed(final List<Step> steps) {
        return new Plan() {
            @Override public Step next(Map<String, Object> initialize, List<Map<String, Object>> answers) { return answers.size() < steps.size() ? steps.get(answers.size()) : null; }
        };
    }

    /** What a one-shot adapter operation got back. */
    static final class OneShot {
        /** initialize was answered with a result: initialize and answers are valid. */
        boolean ran;
        /** The replayed updates were more than cfg.importBytes of encoded frames: capture stopped, updates were dropped, the operation is refused (the adapter is stopped as always). */
        boolean tooLarge;
        /** The encoded size of the updates kept so far. */
        long updateBytes;
        /** Why it did not run, in plain words ("the device is busy", "the adapter did not answer in time" ...), else null. */
        String failure;
        /** Another one-shot operation was running and the wait for it ran out. */
        boolean busy;
        /** The adapter was never started: the device stayed busy for the whole wait (failure says so). */
        boolean deviceBusy;
        /** The adapter was started and its stop was not confirmed (still stopping, or quarantined): the directory it works in is retained, nothing may be published from or deleted under it. */
        boolean uncontained;
        /** The lifecycle the operation ran in (null if it never started). */
        AcpLifecycle life;
        /** The result object of initialize. */
        Map<String, Object> initialize;
        /** The JSON-RPC response of each step, in order ({result} or {error}); null for a step the adapter never answered. */
        final List<Map<String, Object>> answers = new ArrayList<Map<String, Object>>();
        /** Up to AcpFrames.REQUEST_RECORDS requests the adapter sent while it ran, in order: {method, redacted short message}. All were refused (-32601). */
        final List<String[]> requests = new ArrayList<String[]>();
        /** The session/update notifications the adapter sent during the steps, in order (only when the operation asked for them). */
        final List<Map<String, Object>> updates = new ArrayList<Map<String, Object>>();
    }

    /** The most session/update notifications one operation keeps (a misbehaving adapter must not fill the memory). */
    private static final int ONE_SHOT_UPDATES = 100_000;

    /**
     * A capability probe is a one-shot operation with no step: initialize and nothing else (no model quota). Null if none was made.
     */
    private Probe runProbe(String harness, String version) {
        OneShot got = oneShot(harness, null, new ArrayList<Step>(), false, false, -1);
        if (!got.ran) return null;
        Long protocol = AcpJson.integer(got.initialize.get("protocolVersion"));
        if (protocol == null) return null;
        Probe probe = new Probe();
        probe.version = version;
        probe.protocolVersion = protocol;
        Map<String, Object> caps = AcpJson.map(got.initialize, "agentCapabilities");
        probe.capabilities = AcpJson.map(AcpFrames.clean(caps == null ? new LinkedHashMap<String, Object>() : caps, "agentCapabilities", new boolean[1]));
        List<Object> methods = AcpJson.list(got.initialize.get("authMethods"));
        probe.authMethods = methods == null ? new ArrayList<Object>() : AcpJson.list(AcpFrames.clean(methods, "authMethods", new boolean[1]));
        Map<String, Object> info = AcpJson.map(got.initialize, "agentInfo");
        probe.info = info == null ? null : AcpJson.map(AcpFrames.clean(info, "agentInfo", new boolean[1]));
        return probe;
    }

    /**
     * The one-shot adapter operation (docs/ACP.md 6.6): starts the harness's adapter the way a capability probe does, sends initialize and then each step
     * (awaiting its response), optionally keeping the session/update notifications that arrive meanwhile, and stops the adapter. It is a lifecycle without a
     * session (docs/ACP.md 9.7): admitted like a start (slot and gate), launched and stopped by the lifecycle's worker, tracked for the retry timer and for
     * shutdown, with a write-ahead ownership record, and its reservation is given back only when its stop is confirmed (a stop that cannot be confirmed
     * leaves it quarantined: health lists it, nothing else is admitted). One operation runs at a time per backend.
     *
     * waitMillis &lt; 0 is the probe's rule: wait for the other operation, and run only while the device is free (a probe never parks anyone). Otherwise
     * waitMillis bounds everything: the wait for another operation, for the device (preempt: idle adapters of sessions are parked first, as for a job; a
     * running turn never is) and for the adapter's answers. work is the adapter's working directory (null: the probe directory of the harness).
     * Never null; OneShot.ran says whether initialize was answered.
     */
    OneShot oneShot(String harness, File work, List<Step> steps, boolean capture, boolean preempt, long waitMillis) {
        return oneShot(harness, work, fixed(steps), capture, preempt, waitMillis, waitMillis, 0, true);
    }

    /**
     * As above, with the requests chosen by a plan (they depend on the adapter's capabilities) and the wait for another operation apart from the rest: a list, an
     * import and a fork do not wait for another operation (lockWaitMillis 0: OneShot.busy, the route's 409 busy), a delete waits its turn.
     */
    OneShot oneShot(String harness, File work, Plan plan, boolean capture, boolean preempt, long lockWaitMillis, long waitMillis, long answerMillis) {
        return oneShot(harness, work, plan, capture, preempt, lockWaitMillis, waitMillis, answerMillis, false);
    }

    /**
     * answerMillis: how long the adapter has for its answers once it runs, when that is more than what is left of waitMillis (an import's load replays a whole conversation:
     * docs/ACP.md 9.3 measured 139 s for Vibe); 0: what is left of waitMillis. waiter: this operation waits its turn for another one (a delete); another operation that
     * does not wait gives way to it, within its own wait.
     */
    private OneShot oneShot(String harness, File work, Plan plan, boolean capture, boolean preempt, long lockWaitMillis, long waitMillis, long answerMillis, boolean waiter) {
        OneShot none = new OneShot();
        if (stopped) { none.failure = "the host is shutting down"; return none; }
        boolean probe = waitMillis < 0;
        long deadline = System.nanoTime() + (probe ? 0 : waitMillis) * 1_000_000L;
        boolean locked;
        boolean waited = false;
        try {
            if (probe) { oneShotLock.lock(); locked = true; }
            else {
                if (lockWaitMillis == 0 && waiterHolds && oneShotLock.isLocked()) { lockWaitMillis = waitMillis; waited = true; } // a delete holds it: its turn comes, as a delete's would
                locked = oneShotLock.tryLock(lockWaitMillis, TimeUnit.MILLISECONDS);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            none.failure = "interrupted";
            return none;
        }
        if (!locked) {
            if (waited) { none.deviceBusy = true; none.failure = "the device is busy"; } // a delete kept it for the whole wait: 503 busy, as for a busy device
            else { none.busy = true; none.failure = "another operation with a harness is running"; }
            return none;
        }
        waiterHolds = waiter;
        try {
            return oneShotLocked(harness, work, plan, capture, preempt, probe, deadline, answerMillis);
        } finally {
            waiterHolds = false;
            oneShotLock.unlock();
        }
    }

    private OneShot oneShotLocked(String harness, File work, Plan plan, boolean capture, boolean preempt, boolean probe, long deadlineNanos, long answerMillis) {
        OneShot none = new OneShot();
        File dir = work != null ? work : new File(new File(root, "probe"), harness);
        dir.mkdirs();
        OneShotRun run = new OneShotRun();
        run.answerMillis = answerMillis; run.plan = plan; run.capture = capture; run.probe = probe; run.deadlineNanos = deadlineNanos;
        String probeId = "probe-" + hex(8);
        probeOwners.mkdirs();
        AcpLifecycle life = new AcpLifecycle(this, null, probeId, harness, dir, new File(probeOwners, probeId + ".json"), run);
        run.life = life;
        life.setBackground(!preempt); // a probe or the idle scan; a user's import, fork and delete ask with preempt
        if (plan instanceof ScanPlan) scanLife = life;
        synchronized (this) { probeLives.add(life); }
        boolean launched = false;
        try {
            life.setBusy(true); // an operation holds the gate for as long as it lives
            while (!launched) {
                if (!life.beginAdmission()) break;
                boolean taken = false;
                try {
                    taken = admit(life, preempt) && life.launch();
                } finally {
                    if (!taken) life.cancelAdmission();
                }
                launched = taken;
                if (launched || probe || stopped || System.nanoTime() >= deadlineNanos) break;
                try { Thread.sleep(50); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
            }
        } finally {
            if (!launched) synchronized (this) { probeLives.remove(life); }
        }
        if (!launched) { none.failure = stopped ? "the host is shutting down" : "the device is busy"; none.deviceBusy = !stopped; return none; }
        try {
            long await = Math.max(cfg.startTimeoutMillis, probe ? 0 : Math.max(answerMillis, Math.max(0, deadlineNanos - System.nanoTime()) / 1_000_000L)) + 15_000;
            if (!run.done.await(await, TimeUnit.MILLISECONDS)) life.stop(AcpLifecycle.Reason.PARK);
            life.awaitGone(cfg.termGraceMillis + STOP_SLACK_MILLIS);
            syncReservation(life); // a confirmed operation gives its slot and gate back now, not on the worker's next turn: the next one asks at once
            if (life.state() == AcpLifecycle.State.GONE) life.discardOwnership(); // its record goes with a confirmed stop
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            life.stop(AcpLifecycle.Reason.PARK);
        }
        boolean uncontained = life.state() != AcpLifecycle.State.GONE;
        if (uncontained && work != null) retain(life, work.getParentFile());
        OneShot got = run.result;
        if (got == null) { none.failure = run.launchFailure != null ? run.launchFailure : "the adapter did not answer in time"; none.uncontained = uncontained; none.life = life; return none; }
        got.uncontained = uncontained;
        got.life = life;
        return got;
    }

    /** Holds a session directory for an unconfirmed one-shot: registered first and checked again, so a confirmation that lands in between still releases it. */
    private void retain(AcpLifecycle life, File dir) { retain(life, dir, null); }

    /** As above; lease: the session whose directory it is as a fork source, held (no delete, no new prompt) until the one-shot is confirmed gone. */
    private void retain(AcpLifecycle life, File dir, AcpSession lease) {
        if (lease != null) lease.beginFork();
        synchronized (this) { retained.add(new Retained(life, dir.getAbsoluteFile(), lease)); }
        if (life.state() == AcpLifecycle.State.GONE) releaseRetained(life);
    }

    /** Whether an unconfirmed one-shot may still work in this session directory. */
    boolean isRetained(File dir) {
        synchronized (this) { for (Retained held : retained) if (held.dir.equals(dir.getAbsoluteFile())) return true; }
        return false;
    }

    /** A failed or refused import or fork: true if the directory must stay for now (it is removed once containment is confirmed), false if the caller may delete it. */
    private boolean keepForLater(File dir) {
        boolean found = false;
        synchronized (this) { for (Retained held : retained) if (held.dir.equals(dir.getAbsoluteFile())) { held.discard = true; found = true; } }
        return found;
    }

    /** The one-shot's lifecycle is confirmed gone: its directories are free; a failed operation's goes now. */
    private void releaseRetained(AcpLifecycle life) {
        List<File> goes = new ArrayList<File>();
        List<AcpSession> leases = new ArrayList<AcpSession>();
        synchronized (this) {
            for (Iterator<Retained> it = retained.iterator(); it.hasNext(); ) {
                Retained held = it.next();
                if (held.life != life) continue;
                it.remove();
                if (held.discard) goes.add(held.dir);
                if (held.lease != null) leases.add(held.lease);
            }
        }
        for (AcpSession lease : leases) lease.endFork();
        for (File dir : goes) deleteTree(dir);
    }

    /** The owner of a one-shot operation's lifecycle: the handshake is the exchange itself, and the adapter is stopped when it is done. Also the do-nothing owner of the placeholders of recovery (no steps). */
    private final class OneShotRun implements AcpLifecycle.Owner {
        final java.util.concurrent.CountDownLatch done = new java.util.concurrent.CountDownLatch(1);
        volatile OneShot result;
        volatile String launchFailure;
        Plan plan = fixed(new ArrayList<Step>());
        boolean capture, probe;
        long deadlineNanos, answerMillis;
        AcpLifecycle life;

        @Override public void beforeLaunch() { }
        @Override public void adopted(AcpLifecycle.Conn conn) { }
        @Override public void answer(AcpLifecycle.Open open, AcpLifecycle.Reason reason) { }
        @Override public void retired(AcpLifecycle.Conn conn, AcpLifecycle.Reason reason) { }
        @Override public void launchFailed(AcpLifecycle.Op op, AcpLifecycle.StartFailure failure) { launchFailure = "the adapter could not be started: " + failure.getMessage(); done.countDown(); }
        // A stop that settles before the handshake ran (the idle scan preempted while its adapter was still starting, PR #132's fix check): the waiter in oneShotLocked
        // is released here, else it would hold the one-shot lock until its timeout. It still waits for gone and checks containment before anything is given back.
        @Override public void quarantined(AcpLifecycle.Op op) { done.countDown(); }
        @Override public void contained(AcpLifecycle.Op op) { done.countDown(); }

        /**
         * The adapter's stderr is its own pipe: read to its end and dropped (a one-shot operation has no log to keep it in, and what an adapter prints there is nobody's to
         * read), so a chatty adapter never blocks on a full pipe before it answers. Started before the first request; the connection owns the thread, so the stop
         * joins it (Conn.finish) and it ends with the process.
         */
        private Thread drainStderr(final AcpAdapters.Adapter adapter) {
            return runFallback("acp-oneshot-err-" + life.id, new Runnable() {
                @Override public void run() {
                    try (InputStream in = adapter.stderr()) {
                        byte[] sink = new byte[8192];
                        while (in.read(sink) >= 0) { }
                    } catch (IOException | RuntimeException ended) { // the pipe closed with the process
                    }
                }
            });
        }

        @Override public void handshake(AcpLifecycle.Conn conn) {
            conn.errors = drainStderr(conn.adapter);
            try {
                long bound = probe ? Math.max(2000, Math.min(cfg.startTimeoutMillis, 10_000)) : Math.max(500, Math.max(answerMillis, (deadlineNanos - System.nanoTime()) / 1_000_000L));
                OneShot asked = ask(conn.adapter, plan, capture, bound);
                if (life.accepts(conn)) result = asked; // through the fence like every other completion
            } catch (RuntimeException failed) {
                System.err.println("acp one-shot " + life.harness + ": " + failed);
            } finally {
                done.countDown();
                life.stop(AcpLifecycle.Reason.PARK);
            }
        }
    }

    /** initialize, then every step, each answered before the next; null if the adapter did not answer all in boundMillis. */
    private OneShot ask(final AcpAdapters.Adapter running, final Plan plan, final boolean capture, long boundMillis) {
        Future<OneShot> answer = executor.submit(new Callable<OneShot>() {
            @Override public OneShot call() throws IOException {
                OneShot got = new OneShot();
                InputStream in = running.stdout();
                ByteArrayOutputStream line = new ByteArrayOutputStream();
                Map<String, Object> reply = exchange(running, in, line, 1, "initialize", AcpSession.initializeParams(true, true, true), got, capture);
                if (reply == null) return got.tooLarge ? got : null;
                Map<String, Object> result = AcpJson.map(reply.get("result"));
                if (result == null) { got.failure = "the adapter refused initialize"; return got; }
                got.ran = true;
                got.initialize = result;
                long id = 2;
                Step step;
                while ((step = plan.next(result, got.answers)) != null) {
                    Map<String, Object> frame = exchange(running, in, line, id++, step.method, step.params, got, capture);
                    got.answers.add(frame);
                    if (frame == null) break; // the adapter's output ended
                }
                return got;
            }
        });
        try {
            return answer.get(boundMillis, TimeUnit.MILLISECONDS);
        } catch (TimeoutException | java.util.concurrent.ExecutionException | InterruptedException failed) {
            answer.cancel(true);
            if (failed instanceof InterruptedException) Thread.currentThread().interrupt();
            return null;
        }
    }

    /**
     * Sends one request and reads the adapter's output until its response (the frame with {result} or {error}); notifications are kept when capture is on, a
     * request of the adapter is refused (-32601: the broker has no client side in a one-shot operation). Null when the output ends first.
     */
    private Map<String, Object> exchange(AcpAdapters.Adapter running, InputStream in, ByteArrayOutputStream line, long id, String method, Map<String, Object> params,
                                         OneShot got, boolean capture) throws IOException {
        Map<String, Object> frame = new LinkedHashMap<String, Object>();
        frame.put("jsonrpc", "2.0"); frame.put("id", AcpJson.num(id)); frame.put("method", method); frame.put("params", params);
        running.stdin().write((AcpJson.write(frame) + "\n").getBytes(StandardCharsets.UTF_8));
        running.stdin().flush();
        int b;
        while ((b = in.read()) >= 0) {
            if (b != '\n') { if (line.size() < cfg.maxFrameBytes) line.write(b); continue; }
            Map<String, Object> parsed = null;
            int encoded = line.size();
            try {
                parsed = AcpJson.map(AcpJson.parse(new String(line.toByteArray(), StandardCharsets.UTF_8)));
            } catch (IllegalArgumentException notJson) { }
            line.reset();
            if (parsed == null) continue;
            Object name = parsed.get("method"), theirId = parsed.get("id");
            if (name != null && theirId != null) {
                if (got.requests.size() < AcpFrames.REQUEST_RECORDS) got.requests.add(AcpFrames.requestRecord(String.valueOf(name), parsed.get("params")));
                Map<String, Object> refusal = new LinkedHashMap<String, Object>();
                refusal.put("jsonrpc", "2.0"); refusal.put("id", theirId);
                refusal.put("error", AcpJson.object("code", AcpJson.num(-32601), "message", "method not found: " + name));
                running.stdin().write((AcpJson.write(refusal) + "\n").getBytes(StandardCharsets.UTF_8));
                running.stdin().flush();
            } else if (name != null) {
                if (capture && "session/update".equals(name) && got.updates.size() < ONE_SHOT_UPDATES) {
                    got.updateBytes += encoded;
                    if (got.updateBytes > cfg.importBytes) { // the history is more than the app may hold: stop here, the adapter is stopped by the caller, nothing is published
                        got.tooLarge = true;
                        got.updates.clear();
                        return null;
                    }
                    got.updates.add(parsed);
                }
            } else if (theirId != null && (parsed.containsKey("result") || parsed.containsKey("error"))) {
                Long number = AcpJson.integer(theirId);
                if (number != null && number == id) return parsed;
            }
        }
        return null;
    }

    // --- JobServer.Acp ---------------------------------------------------------------------------------------------------

    @Override public String health(boolean testMode) {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        List<Object> names = new ArrayList<Object>();
        for (String name : AcpAdapters.names()) if ((testMode || !AcpAdapters.isTest(name)) && launcher.unavailable(name) == null) names.add(name);
        out.put("enabled", Boolean.TRUE);
        out.put("harnesses", names);
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        Map<String, Object> holder = null;
        List<Object> holders = new ArrayList<Object>();
        synchronized (gateLock) { // one consistent look at the holders: a release and an acquire are never half seen
        for (AcpSession session : all) if (session.hasGate()) {
            Map<String, Object> one = AcpJson.object("session", session.id, "state", session.state());
            if (holder == null) holder = one; // "live": the first, as before; "live_tasks": all of them
            holders.add(one);
        }
        }
        out.put("live", holder);
        out.put("live_tasks", holders);
        if (cfg.limits != null) out.put("tasks", AcpLimits.describe(cfg.limits.chosenMax() > 0 ? cfg.limits.chosenMax() : AcpLimits.suggested(cfg.limits.totalKb()), cfg.limits.totalKb(), cfg.limits.freeKb()));
        out.put("sessions", AcpJson.num(all.size()));
        out.put("limits", limits());
        List<Object> uncontained = new ArrayList<Object>(); // derived from the lifecycles: a quarantined one is listed, nothing is kept in a second table
        for (AcpSession session : all) if (session.lifecycle().uncontained()) uncontained.add(session.id);
        List<AcpLifecycle> recovery;
        synchronized (this) { recovery = new ArrayList<AcpLifecycle>(probeLives); }
        for (AcpLifecycle life : recovery) if (life.uncontained()) uncontained.add(life.id);
        if (!uncontained.isEmpty()) out.put("uncontained_sessions", uncontained);
        return AcpJson.write(out);
    }

    @Override public JobServer.AcpReply handle(JobServer.AcpRequest request) {
        synchronized (this) {
            if (stopped) {
                return new JobServer.AcpReply(503, AcpJson.write(AcpJson.object("error", "the host is shutting down", "code", "shutting_down")), null, null);
            }
            activeRequests++;
        }
        try {
            Runnable seam = beforeRoute;
            if (seam != null) seam.run();
            Reply reply;
            try {
                reply = route(request);
            } catch (RuntimeException broken) {
                System.err.println("acp: " + request.method + " " + request.path + ": " + broken);
                broken.printStackTrace();
                reply = Reply.error(500, "internal", "internal error");
            }
            if (reply.tar != null) return new JobServer.AcpReply(200, null, reply.tar, null);
            if (reply.file != null) return new JobServer.AcpReply(200, null, null, null, reply.file);
            Map<String, Object> body = reply.body == null ? new LinkedHashMap<String, Object>() : new LinkedHashMap<String, Object>(reply.body);
            body.putAll(reply.extra);
            // The host's clock, read after the reply was built, so it is never below an updated or t in the same reply (the phone need not trust its own clock).
            if (reply.body != null && reply.status < 300 && withNow(request)) body.put("now", AcpJson.num(now()));
            return new JobServer.AcpReply(reply.status, AcpJson.write(body), null, reply.headers.isEmpty() ? null : reply.headers);
        } finally {
            synchronized (this) { activeRequests--; }
        }
    }

    /** The replies that carry "now": the session list, a snapshot (also the attach reply), the events page and the transcript. */
    private static boolean withNow(JobServer.AcpRequest request) {
        if (request.path.equals("/v1/acp/sessions")) return request.method.equals("GET");
        Matcher match = SESSION_PATH.matcher(request.path);
        if (!match.matches()) return false;
        String what = match.group(2);
        if (request.method.equals("GET")) return what == null || what.equals("events") || what.equals("transcript") || what.equals("ls");
        return what != null && what.equals("attach");
    }

    /** GET /sessions/&lt;id&gt;/ls (docs/ACP.md section 4): what AcpWorkFiles.list says of the work directory; "now" is added by {@link #handle}. */
    private Reply ls(AcpSession session, Map<String, String> query) {
        String since = query.get("changed_since"), generated = query.get("generated");
        if (since != null && !since.matches("[0-9]{1,12}(\\.[0-9]{1,9})?")) return Reply.error(400, "bad_request", "changed_since must be a number of seconds");
        if (generated != null && !generated.equals("0") && !generated.equals("1")) return Reply.error(400, "bad_request", "generated must be 0 or 1");
        Map<String, Object> listing = AcpWorkFiles.list(session.dir, since == null ? null : Double.valueOf(since), "1".equals(generated));
        return listing == null ? Reply.filesBusy() : Reply.ok(listing); // another listing still holds the scan: 503 busy, not a handler waiting for it
    }

    /**
     * GET /sessions/&lt;id&gt;/file?path=... or ?media=... (docs/ACP.md section 4): one regular file, opened by AcpWorkFiles and streamed by JobServer. Every refusal is
     * the same 404, so the route says nothing about what exists; a fourth concurrent stream, or a media blob while a store of the folder is under way, is 503 busy. The session itself missing is the 404 of {@link #route}.
     */
    private Reply file(AcpSession session, Map<String, String> query) {
        String path = query.get("path"), media = query.get("media");
        if ((path == null) == (media == null) || (path != null && AcpWorkFiles.segments(path) == null)) return notFound();
        if (fileStreams.incrementAndGet() > FILE_STREAMS) {
            fileStreams.decrementAndGet();
            return Reply.filesBusy();
        }
        Runnable release = new Runnable() { @Override public void run() { fileStreams.decrementAndGet(); } }; // runs once: when the stream is closed, or at once if the open is refused
        try {
            AcpWorkFiles.Opened opened = path != null ? AcpWorkFiles.open(session.dir, "work", path, release) : AcpOutputImages.tryOpenMedia(session.dir, media, release);
            if (opened == null) { release.run(); return Reply.filesBusy(); } // a store of the media folder is under way: busy at once, the slot is not held while waiting for it
            return Reply.file(opened);
        } catch (IOException refused) {
            return notFound();
        }
    }

    /**
     * GET /sessions/&lt;id&gt;/preview?path=... (docs/ACP.md section 4): an HTML page of the work folder drawn as pictures by the device's browser ({@link AcpPreview}). The file
     * is first opened exactly as GET .../file opens it ({@link AcpWorkFiles}: no link, no hidden name, a regular file of one link under the folder), then its size is checked;
     * every refusal of the path is the same 404. The pictures and the page's text are kept in the session's media folder (the same place, size and file cap as a stored
     * picture of the conversation) and the reply names them: the phone fetches each with GET .../file?media=, so a reply stays small and the file stream cap applies to the bytes.
     * 501 preview_unavailable (no browser here), 503 busy, 504 preview_timeout (the whole call is {@link Config#previewMillis}), 413 too_large (the page file), 422 preview_failed, 409 cancelled
     * (the phone closed the connection, {@code gone}: a page still waiting for the browser is dropped before anything is drawn).
     */
    private Reply preview(AcpSession session, Map<String, String> query, java.util.function.BooleanSupplier gone) {
        String path = query.get("path");
        if (path == null || query.size() != 1 || AcpWorkFiles.segments(path) == null || !AcpPreview.isPage(path)) return notFound();
        AcpPreview.Previewer previewer = cfg.previewer;
        if (previewer == null) return Reply.error(501, "preview_unavailable", "this device cannot draw pages");
        long deadline = System.nanoTime() + cfg.previewMillis * 1_000_000L;
        if (previews.incrementAndGet() > AcpPreview.CONCURRENT) {
            previews.decrementAndGet();
            return previewBusy();
        }
        AcpPreview.Source source = null;
        try {
            AcpPreview.Page page;
            try {
                // The one checked open of the page, read whole from its descriptor: the browser gets these bytes and files opened the same way, never a path to look up again.
                source = AcpPreviewFiles.pin(new File(session.dir, "work"), path);
                page = previewer.render(session.id, source, deadline, gone);
            } catch (IOException refused) {
                return notFound();
            } catch (AcpPreview.Failed failed) {
                switch (failed.why) {
                    case BUSY: return previewBusy();
                    case TIMEOUT: return Reply.error(504, "preview_timeout", "the page took too long to draw");
                    case CANCELLED: return Reply.error(409, "cancelled", "the phone stopped waiting for the page");
                    case UNAVAILABLE: return Reply.error(501, "preview_unavailable", failed.getMessage());
                    case TOO_LARGE: return Reply.error(413, "too_large", failed.getMessage());
                    default: return Reply.error(422, "preview_failed", failed.getMessage());
                }
            } catch (RuntimeException broken) {
                return Reply.error(422, "preview_failed", "the page could not be drawn");
            }
            if (gone.getAsBoolean()) return Reply.error(409, "cancelled", "the phone stopped waiting for the page"); // nobody is waiting for these pictures: none are stored
            if (!session.beginPublish()) return notFound(); // a delete has begun (or the session is gone): nothing is written into its folder
            if (AcpPreview.isSvg(path)) page.text = ""; // a picture has no text: whatever the drawer's page held is not sent
            try {
                return previewReply(session, page, AcpPreview.isSvg(path) ? source : null);
            } finally {
                session.endPublish();
            }
        } finally {
            if (source != null) source.close();
            previews.decrementAndGet();
        }
    }

    private static Reply previewBusy() {
        Reply reply = Reply.error(503, "busy", "the device is drawing another page; try again");
        reply.headers.put("Retry-After", "2");
        return reply;
    }

    /** The pictures and the text of a drawn page, kept as media of the session, and the reply that names them. */
    private static Reply previewReply(AcpSession session, AcpPreview.Page page, AcpPreview.Source svg) {
        java.nio.file.Path media = session.dir.toPath().resolve("media");
        List<Object> tiles = new ArrayList<Object>();
        Map<String, Object> text = null;
        List<byte[]> blobs = new ArrayList<byte[]>(); // every blob of the reply, stored as one step: no other writer can evict one of them before the reply is out
        int count = Math.min(page.tiles.size(), AcpPreview.MAX_TILES);
        for (int i = 0; i < count; i++) {
            if (page.tiles.get(i).length > AcpPreview.MAX_TILE_BYTES) return Reply.error(422, "preview_failed", "the page's picture is too large");
            blobs.add(page.tiles.get(i));
        }
        if (count == 0) return Reply.error(422, "preview_failed", "the page drew nothing");
        byte[] textBytes = page.text.isEmpty() ? null : page.text.getBytes(StandardCharsets.UTF_8);
        if (textBytes != null) blobs.add(textBytes);
        List<String> ids;
        try {
            ids = AcpOutputImages.storeAll(media, blobs);
        } catch (IOException unwritable) {
            return Reply.error(422, "preview_failed", "the pictures of the page could not be kept"); // no room for the whole reply
        }
        for (int i = 0; i < count; i++) tiles.add(AcpJson.object("media", ids.get(i), "bytes", AcpJson.num(page.tiles.get(i).length), "height", AcpJson.num(page.heights[i])));
        if (textBytes != null) text = AcpJson.object("media", ids.get(count), "bytes", AcpJson.num(textBytes.length), "cut", Boolean.valueOf(page.textCut));
        String title = page.title.length() > 200 ? page.title.substring(0, 200) : page.title;
        Map<String, Object> body = AcpJson.object("title", title, "width", AcpJson.num(page.width), "tiles", tiles, "page_cut", Boolean.valueOf(page.pageCut));
        if (text != null) body.put("text", text);
        if (svg != null) { // the identity and the secret hint of the bytes the picture was drawn from: the phone's original export and its question are bound to them
            body.put("source", AcpJson.object("sha256", AcpOutputImages.sha256(svg.page()), "secret_hint", Boolean.valueOf(AcpWorkFiles.secretHint(svg.relative().substring(svg.relative().lastIndexOf('/') + 1), svg.page()))));
        }
        return Reply.ok(body);
    }

    // --- the live view of the agent's browser page (docs/BROWSER.md "Live view and taking the page over") -------------------------------------

    /** The most base64 text one frame's picture may be in an answer: the phone reads at most 1 MiB of a reply (PhoneLink.MAX_REPLY), the rest of the answer is small. */
    static final int BROWSER_MAX_DATA = 900 * 1024;
    /** The most bytes in the body of POST .../browser/input: a tap or a key is a few dozen, a text is at most {@link AcpBrowserLive#MAX_TEXT} characters. */
    static final int BROWSER_MAX_INPUT = 4096;
    private static final java.util.List<String> BROWSER_KEYS = java.util.Arrays.asList("Enter", "Backspace", "Tab", "Escape", "Back", "Reload");

    /** The browser's state as the snapshot and the answers carry it: {state, version, url?, title?, holder{client, name, since}, lease_expires}. */
    static Map<String, Object> browserJson(AcpBrowserLive.State state) {
        Map<String, Object> out = AcpJson.object("state", state.state, "version", AcpJson.num(state.version));
        if (state.url != null && !state.url.isEmpty()) out.put("url", state.url);
        if (state.title != null && !state.title.isEmpty()) out.put("title", state.title);
        if (state.holderClient != null) {
            out.put("holder", holderJson(state));
            out.put("lease_expires", AcpJson.num(state.leaseExpires));
        }
        return out;
    }

    private static Map<String, Object> holderJson(AcpBrowserLive.State state) {
        return AcpJson.object("client", state.holderClient, "name", state.holderName, "since", AcpJson.num(state.holderSince));
    }

    private static Reply browserUnavailable() { return Reply.error(501, "browser_unavailable", "this device cannot show the page"); }

    private static Reply noPage() { return Reply.error(404, "no_page", "the agent has no page open"); }

    /** The host's refusal as an answer; a 409 held also names the holder, so the phone can say whose turn it is. */
    private Reply browserFailed(AcpSession session, AcpBrowserLive.Failed failed) {
        Reply reply = Reply.error(failed.status, failed.code, failed.getMessage());
        if (failed.status == 409 && "held".equals(failed.code)) {
            AcpBrowserLive.State now = cfg.browser.state(session.id);
            if (now != null && now.holderClient != null) reply.extra.put("holder", holderJson(now));
        }
        return reply;
    }

    /** True when {@code state} says {@code client} holds the page. */
    private static boolean holds(AcpBrowserLive.State state, String client) { return state != null && client.equals(state.holderClient); }

    private static boolean lockBrowserControl(AcpSession session, long nanos) {
        try {
            return session.browserControl.tryLock(Math.max(0, nanos), TimeUnit.NANOSECONDS);
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    private static Reply browserControlBusy() {
        return Reply.error(503, "busy", "another browser request is still running; try again");
    }

    /** A frame can always read. It can renew only if its client still controls the session and no handoff or mutation is waiting. */
    private AcpBrowserLive.Frame readBrowserFrame(AcpSession session, long since, String client) throws AcpBrowserLive.Failed {
        if (client != null && lockBrowserControl(session, 0)) {
            try {
                if (session.canRenewBrowser(client)) return cfg.browser.frame(session.id, since, client);
            } finally {
                session.browserControl.unlock();
            }
        }
        return cfg.browser.frame(session.id, since, null);
    }

    /**
     * GET /sessions/&lt;id&gt;/browser/frame?since=&lt;int&gt;[&amp;client=&lt;id&gt;]: the page as it is now, or "unchanged" when the phone's version is still the current one. The picture
     * travels as base64 in the JSON answer; one over {@link #BROWSER_MAX_DATA} is a 413 (the host draws 780 px wide at JPEG quality 70, far below it).
     */
    private Reply browserFrame(AcpSession session, Map<String, String> query) {
        AcpBrowserLive browser = cfg.browser;
        if (browser == null) return browserUnavailable();
        String since = query.get("since"), client = query.get("client");
        if (since == null || !since.matches("[0-9]{1,18}")) return Reply.error(400, "bad_request", "since must be a whole number, 0 for the first frame");
        if (client != null && !AcpSession.CLIENT.matcher(client).matches()) return Reply.error(400, "bad_request", "client must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -");
        AcpBrowserLive.Frame frame;
        try {
            frame = readBrowserFrame(session, Long.parseLong(since), client);
        } catch (AcpBrowserLive.Failed failed) {
            return browserFailed(session, failed);
        }
        if (frame == null) return noPage();
        Map<String, Object> body = AcpJson.object("version", AcpJson.num(frame.version));
        if (frame.unchanged) {
            body.put("unchanged", Boolean.TRUE);
        } else {
            if (frame.jpeg == null || frame.jpeg.length == 0) return noPage();
            String data = java.util.Base64.getEncoder().encodeToString(frame.jpeg);
            if (data.length() > BROWSER_MAX_DATA) return Reply.error(413, "too_large", "the page's picture is too large");
            body.put("mime", "image/jpeg"); body.put("data", data);
            body.put("width", AcpJson.num(frame.width)); body.put("height", AcpJson.num(frame.height));
            body.put("css_width", AcpJson.num(frame.cssWidth)); body.put("css_height", AcpJson.num(frame.cssHeight));
            body.put("url", frame.url); body.put("title", frame.title);
            body.put("editable", Boolean.valueOf(frame.editable)); body.put("password", Boolean.valueOf(frame.password));
        }
        if (frame.state != null) body.put("state", browserJson(frame.state));
        return Reply.ok(body);
    }

    /** A successful attach transfers control only once previously admitted browser writes have finished. */
    private Reply browserMutation(AcpSession session, String route, String client, JobServer.AcpRequest request) {
        if (cfg.browser == null) return browserUnavailable();
        long deadline = System.nanoTime() + cfg.browserMillis * 1_000_000L;
        if (!lockBrowserControl(session, deadline - System.nanoTime())) return browserControlBusy();
        try {
            if (System.nanoTime() - deadline >= 0) return browserControlBusy();
            Reply denied = session.controlCheck(client);
            if (denied != null) return denied;
            switch (route) {
                case "browser/hold": return browserHold(session, client, request, deadline);
                case "browser/release": return browserRelease(session, client);
                case "browser/input": return browserInput(session, client, request, deadline);
                default: throw new AssertionError(route);
            }
        } finally {
            session.browserControl.unlock();
        }
    }

    /** POST .../browser/hold?client=: the user takes the page. The body is {"name": the phone's name}. The event {@code browser_hold} is written only when the holder changed (a renewal writes nothing). */
    private Reply browserHold(AcpSession session, String client, JobServer.AcpRequest request, long deadline) {
        AcpBrowserLive browser = cfg.browser;
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        Object nameValue = body.get("name");
        if (nameValue != null && (!(nameValue instanceof String) || ((String) nameValue).length() > 80)) return Reply.error(400, "bad_request", "name must be text of at most 80 characters");
        String name = nameValue == null ? "" : (String) nameValue;
        AcpBrowserLive.State before = browser.state(session.id), after;
        try {
            after = browser.hold(session.id, client, name, deadline);
        } catch (AcpBrowserLive.Failed failed) {
            return browserFailed(session, failed);
        }
        if (after == null) return noPage();
        if (holds(after, client) && !holds(before, client)) session.browserHeld(client, after.holderName != null ? after.holderName : name);
        return Reply.ok(AcpJson.object("state", browserJson(after)));
    }

    /** POST .../browser/release?client=: the user gives the page back; idempotent. The {@code browser_release} event for it comes from the host's {@link AcpBrowserLive.Released} call (once per hold end, whoever ended it), not from here. */
    private Reply browserRelease(AcpSession session, String client) {
        try {
            AcpBrowserLive.State after = cfg.browser.release(session.id, client);
            return after == null ? noPage() : Reply.ok(AcpJson.object("state", browserJson(after)));
        } catch (AcpBrowserLive.Failed failed) {
            return browserFailed(session, failed);
        }
    }

    /**
     * POST .../browser/input?client=: one tap, scroll, text or key from the holder. The body is read strictly (docs/BROWSER.md): at most {@link #BROWSER_MAX_INPUT} bytes (413), one JSON object
     * with a known type and only the fields of that type, x and y inside 0..1, a text of 1 to {@link AcpBrowserLive#MAX_TEXT} characters, a known key (400 bad_input). Nothing of the body is
     * written anywhere: no log, no event, no error message (the refusals are fixed sentences).
     */
    private Reply browserInput(AcpSession session, String client, JobServer.AcpRequest request, long deadline) {
        AcpBrowserLive browser = cfg.browser;
        if (request.body.length > BROWSER_MAX_INPUT) return Reply.error(413, "too_large", "the input is over 4 KiB");
        AcpBrowserLive.Input input;
        try {
            input = parseBrowserInput(request.body);
        } catch (IllegalArgumentException refused) {
            return Reply.error(400, "bad_input", refused.getMessage());
        }
        try {
            return Reply.ok(AcpJson.object("version", AcpJson.num(browser.input(session.id, client, input, deadline))));
        } catch (AcpBrowserLive.Failed failed) {
            return browserFailed(session, failed);
        }
    }

    /** The input body as a value; IllegalArgumentException with a fixed sentence (never a piece of the body) when it is not one the contract allows. */
    static AcpBrowserLive.Input parseBrowserInput(byte[] raw) {
        Map<String, Object> body;
        try {
            body = AcpJson.map(AcpJson.parse(decodeUtf8(raw)));
        } catch (IllegalArgumentException notJson) {
            throw new IllegalArgumentException("the body must be one JSON object");
        }
        if (body == null) throw new IllegalArgumentException("the body must be one JSON object");
        AcpBrowserLive.Input input = new AcpBrowserLive.Input();
        input.type = AcpJson.str(body, "type");
        if (input.type == null) throw new IllegalArgumentException("type must be tap, scroll, text or key");
        java.util.List<String> fields;
        switch (input.type) {
            case "tap": fields = java.util.Arrays.asList("type", "x", "y", "version"); break;
            case "scroll": fields = java.util.Arrays.asList("type", "x", "y", "dx", "dy", "version"); break;
            case "text": fields = java.util.Arrays.asList("type", "text", "version"); break;
            case "key": fields = java.util.Arrays.asList("type", "key", "version"); break;
            default: throw new IllegalArgumentException("type must be tap, scroll, text or key");
        }
        for (String field : body.keySet()) if (!fields.contains(field)) throw new IllegalArgumentException("the input has a field its type does not take");
        if (input.type.equals("tap") || input.type.equals("scroll")) {
            input.x = browserNumber(body, "x", 0, 1);
            input.y = browserNumber(body, "y", 0, 1);
        }
        if (input.type.equals("scroll")) {
            input.dx = browserNumber(body, "dx", -10, 10);
            input.dy = browserNumber(body, "dy", -10, 10);
        }
        if (input.type.equals("text")) {
            input.text = AcpJson.str(body, "text");
            if (input.text == null || input.text.isEmpty() || input.text.length() > AcpBrowserLive.MAX_TEXT) throw new IllegalArgumentException("text must be 1 to 1000 characters");
        }
        if (input.type.equals("key")) {
            input.key = AcpJson.str(body, "key");
            if (input.key == null || !BROWSER_KEYS.contains(input.key)) throw new IllegalArgumentException("key must be Enter, Backspace, Tab, Escape, Back or Reload");
        }
        if ("tap".equals(input.type)) {
            // a tap lands where the user saw the picture of one version; without it (or with 0, which no picture has) it could land on a page that moved on
            Long version = AcpJson.integer(body.get("version"));
            if (version == null || version < 1) throw new IllegalArgumentException("a tap needs the version of the picture it was made on");
            input.version = version;
        } else if (body.containsKey("version")) {
            Long version = AcpJson.integer(body.get("version"));
            if (version == null || version < 0) throw new IllegalArgumentException("version must be a whole number of 0 or more");
            input.version = version;
        }
        return input;
    }

    private static double browserNumber(Map<String, Object> body, String key, double min, double max) {
        Object value = body.get(key);
        if (!(value instanceof Number)) throw new IllegalArgumentException(key + " must be a number");
        double number = ((Number) value).doubleValue();
        if (!(number >= min && number <= max)) throw new IllegalArgumentException(key + " must be from " + AcpJson.num(min) + " to " + AcpJson.num(max));
        return number;
    }

    /** Covers the gap between clearing the holder and delivering its callback, including a release deferred by the browser. */
    private Runnable prepareBrowserRelease(final String sessionId, final String why) {
        synchronized (logWriters) {
            // A committed takeover may still clear its hold during shutdown. When the last one exits, admission stays closed.
            if (logShutdown && activeTakeovers == 0) return null;
            pendingBrowserReleases++;
        }
        return new Runnable() {
            @Override public void run() {
                try {
                    browserReleased(sessionId, why);
                } finally {
                    synchronized (logWriters) {
                        pendingBrowserReleases--;
                        logWriters.notifyAll();
                    }
                }
            }
        };
    }

    /** Persists one event for the released hold once the delivery thread has left the browser's locks. */
    private void browserReleased(String sessionId, String why) {
        AcpSession session;
        synchronized (this) { session = sessions.get(sessionId); }
        if (session == null) return;
        try {
            Runnable seam = beforeBrowserRelease;
            if (seam != null) seam.run();
            session.browserReleased(why);
        } catch (RuntimeException unwritable) {
            System.err.println("acp: browser_release of " + sessionId + ": " + unwritable);
        }
    }

    private static Reply notFound() { return Reply.error(404, "not_found", "not found"); }

    private Reply route(JobServer.AcpRequest request) {
        boolean get = request.method.equals("GET"), post = request.method.equals("POST");
        String path = request.path;
        if (path.equals("/v1/acp/harnesses")) {
            if (!get) return notFound();
            return harnesses("1".equals(request.query.get("refresh")), !"0".equals(request.query.get("probe")), request.testMode);
        }
        if (path.equals("/v1/acp/harness-sessions")) return get ? harnessSessions(request) : notFound();
        if (path.equals("/v1/acp/importable")) return get && cfg.importableRoute ? importableAnswer() : notFound();
        if (path.equals("/v1/acp/sessions")) {
            if (get) return list(request.query);
            if (post) return create(request);
            return notFound();
        }
        if (path.equals("/v1/acp/sessions/import")) return post ? importSession(request) : notFound();
        Matcher match = SESSION_PATH.matcher(path);
        if (!match.matches()) return notFound();
        AcpSession session;
        synchronized (this) { session = sessions.get(match.group(1)); }
        if (session == null) return notFound();
        String what = match.group(2);
        if (what == null) return get ? Reply.ok(session.snapshot(false)) : notFound();
        if (get) {
            if (what.equals("events")) return events(session, request.query);
            if (what.equals("transcript")) return transcript(session, request.query);
            if (what.equals("files")) return Reply.tar(session.work);
            if (what.equals("ls")) return ls(session, request.query);
            if (what.equals("file")) return file(session, request.query);
            if (what.equals("preview")) return preview(session, request.query, request.peerGone);
            if (what.equals("browser/frame")) return browserFrame(session, request.query);
            return notFound();
        }
        if (!post) return notFound();
        if (!what.equals("attach") && !what.equals("rpc") && !what.equals("close") && !what.equals("delete") && !what.equals("files") && !what.equals("fork") && !(what.startsWith("browser/") && !what.equals("browser/frame"))) return notFound();
        if (what.equals("fork") && !cfg.unstable.contains("fork")) return notFound(); // docs/ACP.md 6.8: without the capability flag there is no such route
        if (what.equals("attach")) return attach(session, request);
        String client = request.query.get("client");
        if (client == null || !AcpSession.CLIENT.matcher(client).matches()) return Reply.error(400, "bad_request", "client must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -");
        switch (what) {
            case "rpc": return session.rpc(client, request.body);
            case "files": return session.uploadFiles(client, request.body);
            case "close": return session.close(client);
            case "delete": return delete(session, client, request);
            case "fork": return fork(session, client, request);
            case "browser/hold": case "browser/release": case "browser/input": return browserMutation(session, what, client, request);
            default: return notFound();
        }
    }

    // --- routes ------------------------------------------------------------------------------------------------------------

    private static Reply badNumber(String name) { return Reply.error(400, "bad_request", name + " must be a number"); }

    private Reply events(AcpSession session, Map<String, String> query) {
        long after = 0;
        int limit = 200;
        double wait = 0;
        try {
            if (query.containsKey("after")) after = Long.parseLong(query.get("after"));
        } catch (NumberFormatException bad) { return badNumber("after"); }
        if (after < 0) return Reply.error(400, "bad_cursor", "after must not be negative");
        try {
            if (query.containsKey("limit")) limit = Integer.parseInt(query.get("limit"));
        } catch (NumberFormatException bad) { return badNumber("limit"); }
        if (limit < 1) return Reply.error(400, "bad_request", "limit must be at least 1");
        limit = Math.min(limit, 1000);
        try {
            if (query.containsKey("wait")) wait = Double.parseDouble(query.get("wait"));
        } catch (NumberFormatException bad) { return badNumber("wait"); }
        if (Double.isNaN(wait) || wait < 0) return Reply.error(400, "bad_request", "wait must not be negative");
        return session.events(after, limit, Math.min(wait, 25));
    }

    private Reply transcript(AcpSession session, Map<String, String> query) {
        Long before = null;
        int limit = 200;
        try {
            if (query.containsKey("before")) before = Long.parseLong(query.get("before"));
        } catch (NumberFormatException bad) { return badNumber("before"); }
        try {
            if (query.containsKey("limit")) limit = Integer.parseInt(query.get("limit"));
        } catch (NumberFormatException bad) { return badNumber("limit"); }
        if (limit < 1) return Reply.error(400, "bad_request", "limit must be at least 1");
        return session.transcript(before, Math.min(limit, 1000));
    }

    /** The lite snapshot of every session the broker holds, for the spare device's own dashboard (counts only: the caller keeps no title). */
    List<Map<String, Object>> liteSnapshots() {
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        for (AcpSession session : all) out.add(session.snapshot(true));
        return out;
    }

    private Reply list(Map<String, String> query) {
        int limit = 100;
        Double before = null;
        try {
            if (query.containsKey("limit")) limit = Integer.parseInt(query.get("limit"));
            if (query.containsKey("before")) before = Double.parseDouble(query.get("before"));
        } catch (NumberFormatException bad) { return Reply.error(400, "bad_request", "limit and before must be numbers"); }
        if (limit < 1) return Reply.error(400, "bad_request", "limit must be at least 1");
        limit = Math.min(limit, 200);
        String harness = query.get("harness"), state = query.get("state");
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        List<Map<String, Object>> snapshots = new ArrayList<Map<String, Object>>();
        for (AcpSession session : all) {
            Map<String, Object> lite = session.snapshot(true);
            if (harness != null && !harness.equals(lite.get("harness"))) continue;
            if (state != null && !state.equals(lite.get("state"))) continue;
            if (before != null && ((Number) lite.get("updated")).doubleValue() >= before) continue;
            snapshots.add(lite);
        }
        Collections.sort(snapshots, new java.util.Comparator<Map<String, Object>>() {
            @Override public int compare(Map<String, Object> a, Map<String, Object> b) {
                return Double.compare(((Number) b.get("updated")).doubleValue(), ((Number) a.get("updated")).doubleValue());
            }
        });
        List<Object> page = new ArrayList<Object>(snapshots.subList(0, Math.min(limit, snapshots.size())));
        return Reply.ok(AcpJson.object("sessions", page));
    }

    private Reply attach(AcpSession session, JobServer.AcpRequest request) {
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        String client = AcpJson.str(body, "client"), name = AcpJson.str(body, "name");
        if (client == null || !AcpSession.CLIENT.matcher(client).matches()) return Reply.error(400, "bad_request", "client must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -");
        if (body.get("name") != null && (name == null || name.length() > 80)) return Reply.error(400, "bad_request", "name must be text of at most 80 characters");
        boolean locked = false;
        if (cfg.browser != null) {
            long deadline = System.nanoTime() + cfg.browserMillis * 1_000_000L;
            if (!lockBrowserControl(session, deadline - System.nanoTime())) return browserControlBusy();
            locked = true;
            if (System.nanoTime() - deadline >= 0) {
                session.browserControl.unlock();
                return browserControlBusy();
            }
        }
        try {
            synchronized (this) {
                if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
                synchronized (logWriters) { activeTakeovers++; }
            }
            try {
                if (cfg.browser != null && !session.isDeleted()) {
                    AcpBrowserLive.State before = cfg.browser.state(session.id);
                    if (before != null && before.holderClient != null && !client.equals(before.holderClient)) {
                        // Taking control from another phone also gives its page back (the host reports it as a "user" release). A page that closed while we waited has nothing to release.
                        try {
                            cfg.browser.release(session.id, before.holderClient);
                        } catch (AcpBrowserLive.Failed failed) {
                            if (!"no_page".equals(failed.code)) return browserFailed(session, failed);
                        }
                    }
                }
                return session.attach(client, name);
            } finally {
                synchronized (logWriters) {
                    activeTakeovers--;
                    logWriters.notifyAll();
                }
            }
        } finally {
            if (locked) session.browserControl.unlock();
        }
    }

    /**
     * Delete (docs/ACP.md 4 and 6.6): first the harness is asked to delete its own copy of the conversation (unless the body says keep), then the session's
     * adapter is stopped and its files go. The session leaves the table only once its adapter is confirmed stopped and its files are gone; survivors are a
     * 409 not_stopped and the session stays. The harness copy never fails the delete.
     */
    private Reply delete(AcpSession session, String client, JobServer.AcpRequest request) {
        Reply denied = session.controlCheck(client);
        if (denied != null) return denied;
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        Object copyValue = body.get("harness_copy");
        if (copyValue != null && !"delete".equals(copyValue) && !"keep".equals(copyValue)) return Reply.error(400, "bad_request", "harness_copy must be \"delete\" or \"keep\"");
        if (isRetained(session.dir)) return Reply.error(409, "not_stopped", "an adapter operation in this session's directory could not be confirmed stopped; try again later"); // a surviving import, fork or harness delete is not given its files' removal
        Reply claimed = session.claimDelete("1".equals(request.query.get("if_empty"))); // if_empty=1: only while the session is still empty, decided atomically with a prompt's acceptance (409 not_empty) // refuses while a fork holds the session (its adapter reads the directory and the harness's copy), or another delete has it
        if (claimed != null) return claimed;
        AcpSession.HarnessCopy copy;
        try {
            copy = session.deleteHarnessCopy("keep".equals(copyValue));
            if ("deleted".equals(copy.copy) && session.adapterSessionId() != null) importable.remove(session.harness, session.adapterSessionId()); // gone from the agent's own list too
        } catch (RuntimeException broken) {
            System.err.println("acp: harness copy of " + session.id + ": " + broken);
            copy = new AcpSession.HarnessCopy("kept", "the broker could not ask the harness");
        }
        if (isRetained(session.dir)) { session.releaseDelete(); return Reply.error(409, "not_stopped", "the harness's delete could not be confirmed stopped; the session and its files stay, try again later"); } // the harness delete itself may have survived
        Reply refused = session.destroy();
        if (refused != null) { session.releaseDelete(); return refused; }
        synchronized (this) {
            if (sessions.get(session.id) == session) sessions.remove(session.id);
            for (Iterator<Idem> it = keys.values().iterator(); it.hasNext(); ) if (session.id.equals(it.next().id)) it.remove();
        }
        if (cfg.browser != null) cfg.browser.ended(session.id); // any hold goes, a waiting agent call is answered
        Map<String, Object> out = AcpJson.object("id", session.id, "deleted", Boolean.TRUE, "harness_copy", copy.copy);
        if (copy.reason != null) out.put("harness_copy_reason", copy.reason);
        return Reply.ok(out);
    }

    static Map<String, Object> body(JobServer.AcpRequest request) {
        try {
            return AcpJson.map(AcpJson.parse(request.body.length == 0 ? "{}" : decodeUtf8(request.body)));
        } catch (IllegalArgumentException bad) {
            return null;
        }
    }

    // --- create ------------------------------------------------------------------------------------------------------------

    private Reply create(JobServer.AcpRequest request) {
        String keyHeader = request.headers.get("idempotency-key");
        String key = keyHeader == null ? null : JobServer.idempotencyKey(keyHeader);
        if (request.headers.containsKey("idempotency-key") && key == null)
            return Reply.error(400, "bad_request", "Idempotency-Key must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -");
        String hash = sha256(request.body);
        boolean claimed = false;
        if (key != null) {
            Idem known = claim(key);
            if (known != null) {
                if (known.pending) return Reply.error(409, "idempotency_pending", "the first request with this key is still being handled; ask again");
                if (!known.sha256.equals(hash)) return Reply.error(422, "key_reused", "that Idempotency-Key was used for a different request");
                return Reply.of(200, AcpJson.object("id", known.id, "replayed", Boolean.TRUE));
            }
            claimed = true;
        }
        boolean recorded = false;
        try {
            Reply made = createSession(request, key, hash);
            recorded = made.status == 201;
            return made;
        } finally {
            if (claimed && !recorded) release(key);
        }
    }

    private Reply createSession(JobServer.AcpRequest request, String key, String hash) {
        if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        Object harnessValue = body.get("harness");
        if (harnessValue instanceof String && HarnessModules.paused((String) harnessValue)) return Reply.error(400, "unknown_harness", HarnessModules.pausedMessage((String) harnessValue));
        if (!(harnessValue instanceof String) || AcpAdapters.entry((String) harnessValue) == null || (AcpAdapters.isTest((String) harnessValue) && !request.testMode))
            return Reply.error(400, "unknown_harness", "unknown harness");
        String harness = (String) harnessValue;
        String reason = launcher.unavailable(harness);
        if (reason != null) return Reply.error(400, "unknown_harness", harness + " is not available: " + reason);
        Object titleValue = body.get("title");
        if (titleValue != null && (!(titleValue instanceof String) || ((String) titleValue).length() > 120)) return Reply.error(400, "bad_request", "title must be text of at most 120 characters");
        Map<String, Object> config = new LinkedHashMap<String, Object>();
        Object configValue = body.get("config");
        if (configValue != null) {
            Map<String, Object> given = AcpJson.map(configValue);
            if (given == null) return Reply.error(400, "bad_request", "config must map option ids to a string or a boolean");
            for (Map.Entry<String, Object> entry : given.entrySet()) {
                if (!(entry.getValue() instanceof String) && !(entry.getValue() instanceof Boolean)) return Reply.error(400, "bad_request", "config values must be strings or booleans");
                config.put(entry.getKey(), entry.getValue());
            }
        }
        // The recommended config is the default (docs/ACP.md section 4): every key the body leaves out is filled in, so a client that sends no
        // config never lands on an adapter's own default (D11). An explicit body value wins. An explicit empty {} is "nothing chosen", not "no
        // defaults": it gets them too. They go through the same create-time apply path as config (config_failed if the adapter does not offer one).
        // A recommendation that is an ordered list (agy's model: docs/ACP.md section 4) goes to the session whole, which applies the first value its own option
        // list offers. The phone sends the listed (first) value as an explicit config (AcpNewActivity.begin), so a body value equal to the first of a list is
        // the recommendation too, not a deliberate pick of that one model.
        Map<String, List<Object>> choices = launcher.recommendedChoices(harness);
        for (Map.Entry<String, Object> entry : launcher.recommendedConfig(harness).entrySet()) {
            List<Object> list = choices.get(entry.getKey());
            Object given = config.get(entry.getKey());
            if (!config.containsKey(entry.getKey())) config.put(entry.getKey(), list != null ? new ArrayList<Object>(list) : entry.getValue());
            else if (list != null) {
                List<Object> ordered = new ArrayList<Object>();
                ordered.add(given);
                for (Object choice : list) if (!ordered.contains(choice)) ordered.add(choice);
                config.put(entry.getKey(), ordered);
            } else if ("model".equals(entry.getKey())) {
                List<Object> ordered = new ArrayList<Object>();
                ordered.add(given);
                if (!ordered.contains(entry.getValue())) ordered.add(entry.getValue());
                config.put(entry.getKey(), ordered);
            }
        }
        boolean form = true, url = true, bool = true, continueNative = false;
        Object featuresValue = body.get("features");
        if (featuresValue != null) {
            Map<String, Object> features = AcpJson.map(featuresValue);
            if (features == null) return Reply.error(400, "bad_request", "features must be an object");
            for (Map.Entry<String, Object> entry : features.entrySet()) {
                if (!(entry.getValue() instanceof Boolean)) return Reply.error(400, "bad_request", "feature " + entry.getKey() + " must be true or false");
                if (entry.getKey().equals("elicitation_form")) form = (Boolean) entry.getValue();
                else if (entry.getKey().equals("elicitation_url")) url = (Boolean) entry.getValue();
                else if (entry.getKey().equals("boolean_options")) bool = (Boolean) entry.getValue();
                else if (entry.getKey().equals("continue_native")) continueNative = (Boolean) entry.getValue() && AcpAdapters.continuesNative(harness); // docs/ACP.md 6.10: ignored for an agent that has none
            }
        }
        Object files = body.get("files");
        if (files != null && AcpJson.map(files) == null) return Reply.error(400, "bad_request", "files must map names to base64");
        String id;
        synchronized (this) {
            if (sessions.size() + creating >= cfg.maxSessions) return Reply.error(409, "too_many_sessions", "this device keeps at most " + cfg.maxSessions + " sessions; delete one first");
            do id = hex(8); while (sessions.containsKey(id) || new File(sessionsDir, id).exists());
            creating++;
        }
        File dir = new File(sessionsDir, id), work = new File(dir, "work");
        try {
            try {
                Files.createDirectories(work.toPath());
                if (files != null) for (Map.Entry<String, Object> entry : AcpJson.map(files).entrySet()) {
                    String name = JobServer.relative(entry.getKey());
                    if (name == null) throw new IllegalArgumentException("bad file name " + entry.getKey());
                    if (!(entry.getValue() instanceof String)) throw new IllegalArgumentException("file data must be base64");
                    String data = (String) entry.getValue();
                    if (data.length() % 4 != 0) throw new IllegalArgumentException("bad base64 for " + name);
                    byte[] bytes = Base64.getDecoder().decode(data);
                    if (name.equals(PAD_FILE) && padHarnesses.contains(harness)) { writePad(new File(dir, "pad"), bytes); continue; } // not into the task folder (docs/ACP.md 6.9)
                    File target = new File(work, name);
                    Files.createDirectories(target.getParentFile().toPath());
                    Files.write(target.toPath(), bytes, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
                }
            } catch (IllegalArgumentException | IOException bad) {
                deleteTree(dir);
                return bad instanceof IOException ? Reply.error(500, "internal", "cannot write the input files") : Reply.error(400, "bad_request", bad.getMessage());
            }
            AcpSession session;
            try {
                session = AcpSession.create(this, id, harness, (String) titleValue, config, form, url, bool, continueNative, dir);
                if (key != null) writeKeyRecord(dir, key, hash, nowMillis());
            } catch (IOException | RuntimeException failed) {
                deleteTree(dir);
                return Reply.error(500, "internal", "cannot create the session");
            }
            Runnable seam = beforeRegister;
            if (seam != null) seam.run();
            boolean refused;
            synchronized (this) {
                refused = stopped;
                if (!refused) sessions.put(id, session);
            }
            if (refused) { // shutdown closed registration: this session never existed
                session.shutdownBegin();
                session.shutdownEnd(0);
                deleteTree(dir);
                return Reply.error(503, "shutting_down", "the host is shutting down");
            }
            synchronized (this) {
                if (key != null) {
                    Idem entry = keys.get(key);
                    if (entry != null) { entry.sha256 = hash; entry.id = id; entry.created = nowMillis(); entry.pending = false; }
                }
            }
            session.pump();
            return Reply.of(201, AcpJson.object("id", id, "state", session.state()));
        } finally {
            synchronized (this) { creating--; }
        }
    }

    // --- the harness's own sessions: list, import, fork (docs/ACP.md 6.7 and 6.8) ---------------------------------------------------------------

    /** At most this many entries of the adapter's list are answered (docs/ACP.md 6.7); more is truncated:true. */
    private static final int LIST_MAX = 200;
    /** An import looks for the harness session's own cwd and title in the adapter's list, at most this many pages (best effort: not found is a null cwd). */
    private static final int LOOKUP_PAGES = 10;

    /** The harness named by a request: null if it is a known, available one, else the 400 to answer (bad_request when none is named, unknown_harness otherwise). */
    private Reply harnessError(Object value, boolean testMode) {
        if (!(value instanceof String) || ((String) value).isEmpty()) return Reply.error(400, "bad_request", "harness is required");
        String name = (String) value;
        if (HarnessModules.paused(name)) return Reply.error(400, "unknown_harness", HarnessModules.pausedMessage(name));
        if (AcpAdapters.entry(name) == null || (AcpAdapters.isTest(name) && !testMode)) return Reply.error(400, "unknown_harness", "unknown harness");
        String reason = launcher.unavailable(name);
        if (reason != null) return Reply.error(400, "unknown_harness", name + " is not available: " + reason);
        return null;
    }

    /**
     * The answer for a one-shot operation that did not run, or null if it did (initialize was answered): another operation running is 409 busy; no device within
     * harness_op_wait is 503 busy; an adapter that could not be started or did not answer is failedCode (422 import_failed or fork_failed) with the reason, or, for
     * the list (no such code), 502 adapter_failed.
     */
    private Reply notRun(OneShot got, String failedCode) {
        if (got.busy) return Reply.error(409, "busy", "another operation with a harness is running; try again");
        if (got.deviceBusy) return Reply.deviceBusy();
        if (got.ran) return null;
        if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
        String why = got.failure == null ? "the adapter did not answer in time" : AcpFrames.cleanText(got.failure, new boolean[1]);
        why = AcpFrames.withRefusedRequest(why, got.requests);
        return failedCode == null ? Reply.error(502, "adapter_failed", why) : Reply.error(422, failedCode, why);
    }

    /** The adapter's error message and data, redacted and cut: the reason of a 422 (AcpFrames.errorReason). */
    private static String reasonOf(Map<String, Object> error) {
        return AcpFrames.errorReason("", error, "the adapter refused");
    }

    private static Map<String, Object> capabilitiesOf(Map<String, Object> initialize) { return AcpJson.map(initialize, "agentCapabilities"); }

    /** The broker session that imported this harness session, or null. */
    private String importedBy(List<AcpSession> all, String harness, String harnessSessionId) {
        for (AcpSession session : all) if (session.importedFrom(harness, harnessSessionId)) return session.id;
        return null;
    }

    /** GET harness-sessions (docs/ACP.md 6.7): initialize, session/list {cwd?, cursor?} if advertised; the adapter's sessions, with the broker session that imported each. */
    private Reply harnessSessions(JobServer.AcpRequest request) {
        if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
        String harness = request.query.get("harness"), cwd = request.query.get("cwd"), cursor = request.query.get("cursor");
        Reply bad = harnessError(harness, request.testMode);
        if (bad != null) return bad;
        if (cwd != null && (!cwd.startsWith("/") || cwd.length() > 1024)) return Reply.error(400, "bad_request", "cwd must be an absolute path of at most 1024 characters");
        if (cursor != null && (cursor.isEmpty() || cursor.length() > 1024)) return Reply.error(400, "bad_request", "cursor must be the token of an earlier answer");
        final Map<String, Object> params = new LinkedHashMap<String, Object>();
        if (cwd != null) params.put("cwd", cwd);
        if (cursor != null) params.put("cursor", cursor);
        OneShot got = oneShot(harness, null, new Plan() {
            @Override public Step next(Map<String, Object> initialize, List<Map<String, Object>> answers) {
                return answers.isEmpty() && AcpSession.canList(capabilitiesOf(initialize)) ? new Step("session/list", params) : null;
            }
        }, false, true, 0, cfg.harnessOpWaitMillis, 0);
        Reply failed = notRun(got, null);
        if (failed != null) return failed;
        if (!AcpSession.canList(capabilitiesOf(got.initialize))) return Reply.error(400, "unsupported", "this harness cannot list its sessions");
        Map<String, Object> answer = got.answers.isEmpty() ? null : got.answers.get(0);
        Map<String, Object> result = answer == null ? null : AcpJson.map(answer.get("result"));
        if (answer == null) return Reply.error(502, "adapter_failed", AcpFrames.withRefusedRequest("the adapter did not answer in time", got.requests));
        if (AcpJson.map(answer.get("error")) != null) return Reply.error(502, "adapter_failed", AcpFrames.withRefusedRequest(reasonOf(AcpJson.map(answer.get("error"))), got.requests));
        if (result == null) return Reply.error(502, "adapter_failed", AcpFrames.withRefusedRequest("the adapter answered the list without sessions", got.requests));
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        List<Object> out = new ArrayList<Object>();
        boolean truncated = false;
        List<Object> listed = AcpJson.list(result.get("sessions"));
        if (listed != null) for (Object item : listed) {
            Map<String, Object> entry = AcpJson.map(item);
            String sessionId = entry == null ? null : AcpJson.str(entry, "sessionId");
            if (sessionId == null || sessionId.isEmpty()) continue;
            if (out.size() >= LIST_MAX) { truncated = true; break; }
            Object updated = entry.get("updatedAt");
            out.add(AcpJson.object("session_id", sessionId, "cwd", cleanOrNull(entry.get("cwd")), "title", cleanOrNull(entry.get("title")),
                "updated_at", updated instanceof Number ? updated : cleanOrNull(updated), "imported", importedBy(all, harness, sessionId)));
        }
        if (cwd == null) { // a listing of everything feeds the importable count (docs/ACP.md 6.7); one narrowed to a directory does not
            List<String> ids = new ArrayList<String>();
            if (listed != null) for (Object item : listed) {
                Map<String, Object> entry = AcpJson.map(item);
                String sessionId = entry == null ? null : AcpJson.str(entry, "sessionId");
                if (sessionId != null && !sessionId.isEmpty()) ids.add(sessionId);
            }
            String more = AcpJson.str(result, "nextCursor");
            boolean hasMore = truncated || (more != null && !more.isEmpty());
            if (cursor == null) importable.replace(harness, ids, hasMore, nowMillis());
            else importable.add(harness, ids, hasMore, nowMillis());
        }
        Map<String, Object> reply = AcpJson.object("harness", harness, "sessions", out);
        String next = AcpJson.str(result, "nextCursor");
        if (next != null && !next.isEmpty()) reply.put("next_cursor", next);
        if (truncated) reply.put("truncated", Boolean.TRUE);
        return Reply.ok(reply);
    }

    private static Object cleanOrNull(Object value) { return value instanceof String ? AcpFrames.cleanText((String) value, new boolean[1]) : null; }

    /**
     * The requests of an import after initialize: session/list pages until the harness session is found (its cwd and title; best effort, only when the adapter lists),
     * then session/load {sessionId, cwd: the new work directory, mcpServers: []}, or session/resume when load is not advertised.
     */
    private static final class ImportPlan implements Plan {
        final String sessionId, workPath;
        volatile String loadMethod;
        volatile boolean loadSent;
        volatile Map<String, Object> found;
        private boolean started, listing;
        private String cursor;
        private int pages;

        ImportPlan(String sessionId, String workPath) { this.sessionId = sessionId; this.workPath = workPath; }

        @Override public Step next(Map<String, Object> initialize, List<Map<String, Object>> answers) {
            if (!started) {
                started = true;
                Map<String, Object> caps = capabilitiesOf(initialize), sessionCaps = AcpJson.map(caps, "sessionCapabilities");
                loadMethod = caps != null && AcpJson.isTrue(caps.get("loadSession")) ? "session/load" : sessionCaps != null && sessionCaps.get("resume") != null ? "session/resume" : null;
                if (loadMethod == null) return null;
                listing = AcpSession.canList(caps);
            } else if (listing) { // the answer to the page asked last
                Map<String, Object> answer = answers.get(answers.size() - 1), result = answer == null ? null : AcpJson.map(answer.get("result"));
                List<Object> listed = result == null ? null : AcpJson.list(result.get("sessions"));
                if (listed != null) for (Object item : listed) {
                    Map<String, Object> entry = AcpJson.map(item);
                    if (entry != null && sessionId.equals(entry.get("sessionId"))) { found = entry; break; }
                }
                String next = result == null ? null : AcpJson.str(result, "nextCursor");
                if (found != null || next == null || next.isEmpty() || next.equals(cursor) || pages >= LOOKUP_PAGES) listing = false;
                else cursor = next;
            }
            if (listing) {
                pages++;
                Map<String, Object> params = new LinkedHashMap<String, Object>();
                if (cursor != null) params.put("cursor", cursor);
                return new Step("session/list", params);
            }
            if (loadSent) return null;
            loadSent = true;
            return new Step(loadMethod, AcpJson.object("sessionId", sessionId, "cwd", workPath, "mcpServers", new ArrayList<Object>()));
        }
    }

    static final String OMP_CWD_NOTE = "OMP loads a session only under the directory it was recorded with, so it cannot import or branch a session into a new work directory.";

    /** Pi 1.5.2 refuses a stored session whose recorded working directory is gone ("Stored session working directory does not exist"), and pi-acp 0.0.34 turns that into "Cannot call write after a stream was destroyed" (docs/ACP.md 6.7). */
    static final String PI_CWD_NOTE = "Pi opens a stored session only while the directory it was recorded with still exists, and a deleted session's directory is gone, so it cannot import one.";

    static java.util.Map<String, String> defaultCwdBound() {
        java.util.Map<String, String> out = new java.util.LinkedHashMap<String, String>();
        out.put("omp", OMP_CWD_NOTE);
        out.put("pi", PI_CWD_NOTE);
        return out;
    }

    /** Whether an adapter's capabilities allow an import: it lists, and loads or resumes (docs/ACP.md 6.7). */
    private static boolean canImportCapabilities(Map<String, Object> capabilities) {
        Map<String, Object> sessionCaps = AcpJson.map(capabilities, "sessionCapabilities");
        return AcpSession.canList(capabilities) && (AcpJson.isTrue(capabilities.get("loadSession")) || (sessionCaps != null && sessionCaps.get("resume") != null));
    }

    // --- the importable count (docs/ACP.md 6.7) ----------------------------------------------------------------------------------------------------

    /**
     * GET importable: how many of the agents' own conversations are not on the board yet, from the cache. Answers at once and never starts an adapter or takes the
     * one-shot slot: {count: null while nothing is known, more, harnesses: {name: n}, scanned_at}.
     */
    private Reply importableAnswer() {
        Set<String> countable = new HashSet<String>();
        for (String name : AcpAdapters.names()) {
            if (launcher.unavailable(name) != null || cfg.cwdBound.get(name) != null) continue;
            Probe probe = cachedProbe(name);
            if (probe != null && probe.capabilities != null && !canImportCapabilities(probe.capabilities)) continue; // known not to import
            countable.add(name);
        }
        List<AcpSession> all;
        synchronized (this) { all = new ArrayList<AcpSession>(sessions.values()); }
        Map<String, Set<String>> onBoard = new HashMap<String, Set<String>>();
        for (String name : countable) {
            Set<String> ids = new HashSet<String>();
            for (AcpSession session : all) {
                String id = session.boardIdOf(name);
                if (id != null) ids.add(id);
            }
            onBoard.put(name, ids);
        }
        return Reply.ok(importable.answer(countable, onBoard));
    }

    /** Test knob (the test-mode intent extra acp_scan_now, docs/ACP.md 6.7): that agent's idle scan is due now, so a tablet run can start a user's task while one runs. */
    void scanSoon(String harness) {
        importable.dueNow(harness, nowMillis());
        wakePump();
    }

    /**
     * The idle scan (docs/ACP.md 6.7), called by the tick: when an agent is due, one scan runs on a worker thread, never two at once. It lists the agent's sessions
     * the way a capability probe runs: only while the device is entirely free, parking nobody, and not while another one-shot operation holds the slot.
     */
    private void maybeScan(long now) {
        if (cfg.importScanMillis <= 0 || stopped || !scanning.compareAndSet(false, true)) return;
        String name = null;
        try {
            List<String> candidates = new ArrayList<String>();
            for (String candidate : AcpAdapters.names()) {
                if (launcher.unavailable(candidate) != null || cfg.cwdBound.get(candidate) != null) continue;
                if (accounts != null && Boolean.FALSE.equals(accounts.signedIn(candidate))) continue; // nothing to list before the sign-in
                candidates.add(candidate);
            }
            name = importable.due(candidates, now, startedMillis + cfg.importScanFirstMillis);
        } finally {
            if (name == null) scanning.set(false);
        }
        if (name == null) return;
        final String harness = name;
        background(new Runnable() {
            @Override public void run() {
                try { scan(harness); }
                catch (RuntimeException broken) { System.err.println("acp: scan of " + harness + ": " + broken); importable.retryLater(harness, nowMillis()); }
                finally { scanning.set(false); }
            }
        });
    }

    /** The pages of one scan: session/list without a cursor, then each next cursor, at most {@link AcpImportable#SCAN_PAGES}; nothing at all when the adapter cannot import. */
    private static final class ScanPlan implements Plan {
        @Override public Step next(Map<String, Object> initialize, List<Map<String, Object>> answers) {
            if (answers.isEmpty()) return canImportCapabilities(AcpJson.map(initialize, "agentCapabilities")) ? new Step("session/list", new LinkedHashMap<String, Object>()) : null;
            Map<String, Object> last = answers.get(answers.size() - 1);
            Map<String, Object> result = last == null ? null : AcpJson.map(last.get("result"));
            String cursor = result == null ? null : AcpJson.str(result, "nextCursor");
            if (cursor == null || cursor.isEmpty() || answers.size() >= AcpImportable.SCAN_PAGES) return null;
            return new Step("session/list", AcpJson.object("cursor", cursor));
        }
    }

    private void scan(String harness) {
        long now = nowMillis();
        if (oneShotLock.isLocked()) { importable.retryLater(harness, now); return; } // another operation holds the slot: this one never waits for it
        OneShot got;
        try {
            got = oneShot(harness, null, new ScanPlan(), false, false, 0, -1, 0);
        } finally {
            scanLife = null;
        }
        if (!got.ran) { importable.retryLater(harness, now); return; } // the device was busy, or the adapter did not start
        if (got.answers.isEmpty()) { importable.scanned(harness, now, cfg.importScanMillis); return; } // it cannot import: nothing to list, not asked again for a period
        List<String> ids = new ArrayList<String>();
        boolean more = false;
        for (Map<String, Object> answer : got.answers) {
            Map<String, Object> result = answer == null ? null : AcpJson.map(answer.get("result"));
            if (result == null) { importable.retryLater(harness, now); return; } // an error or no answer: the cache keeps what it had
            List<Object> listed = AcpJson.list(result.get("sessions"));
            if (listed != null) for (Object item : listed) {
                Map<String, Object> entry = AcpJson.map(item);
                String id = entry == null ? null : AcpJson.str(entry, "sessionId");
                if (id != null && !id.isEmpty()) ids.add(id);
            }
            String next = AcpJson.str(result, "nextCursor");
            more = next != null && !next.isEmpty();
        }
        importable.replace(harness, ids, more, nowMillis());
        importable.scanned(harness, nowMillis(), cfg.importScanMillis);
    }

    /** can_import, can_fork, limit_note of an adapter object (docs/ACP.md 6.7); the two flags are null while the capabilities are unknown, false for a harness on the cwd-bound table. */
    void putCanFlags(Map<String, Object> adapter, String harness, Map<String, Object> capabilities) {
        String note = cfg.cwdBound.get(harness);
        Boolean canImport = null, canFork = null;
        if (note != null) { canImport = Boolean.FALSE; canFork = Boolean.FALSE; }
        else if (capabilities != null) {
            canImport = canImportCapabilities(capabilities);
            canFork = cfg.unstable.contains("fork") && AcpSession.canFork(capabilities);
        }
        adapter.put("can_import", canImport); adapter.put("can_fork", canFork); adapter.put("limit_note", note);
    }

    /**
     * POST import (docs/ACP.md 6.7): one one-shot operation makes the harness session live in a new work directory of this host (the harness session's own cwd is never
     * used) and captures the replay; the parked session is written from it. Any failure removes everything that was made.
     */
    private Reply importSession(JobServer.AcpRequest request) {
        if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        Reply bad = harnessError(body.get("harness"), request.testMode);
        if (bad != null) return bad;
        String harness = (String) body.get("harness");
        if (cfg.cwdBound.containsKey(harness)) return Reply.error(400, "unsupported", cfg.cwdBound.get(harness));
        Object sessionValue = body.get("session_id"), titleValue = body.get("title");
        if (!(sessionValue instanceof String) || ((String) sessionValue).isEmpty() || ((String) sessionValue).length() > 1024) return Reply.error(400, "bad_request", "session_id must be a non-empty string");
        if (titleValue != null && !(titleValue instanceof String)) return Reply.error(400, "bad_request", "title must be text");
        String sessionId = (String) sessionValue;
        Map<String, Object> config = new LinkedHashMap<String, Object>();
        Object configValue = body.get("config");
        if (configValue != null) {
            Map<String, Object> given = AcpJson.map(configValue);
            if (given == null || given.size() > 32) return Reply.error(400, "bad_request", "config must map at most 32 option ids to a string or a boolean");
            for (Map.Entry<String, Object> entry : given.entrySet()) {
                if (!(entry.getValue() instanceof String) && !(entry.getValue() instanceof Boolean)) return Reply.error(400, "bad_request", "config values must be strings or booleans");
                config.put(entry.getKey(), entry.getValue());
            }
        }
        List<AcpSession> all;
        synchronized (this) {
            if (importing) return Reply.error(409, "busy", "another import is running; try again");
            importing = true;
            all = new ArrayList<AcpSession>(sessions.values());
        }
        boolean reserved = false;
        try {
            String known = importedBy(all, harness, sessionId);
            if (known != null) {
                Reply reply = Reply.error(409, "already_imported", "this session was imported already");
                reply.extra.put("id", known);
                return reply;
            }
            String id;
            synchronized (this) {
                if (sessions.size() + creating >= cfg.maxSessions) return Reply.error(409, "too_many_sessions", "this device keeps at most " + cfg.maxSessions + " sessions; delete one first");
                do id = hex(8); while (sessions.containsKey(id) || new File(sessionsDir, id).exists());
                creating++;
                reserved = true;
            }
            File dir = new File(sessionsDir, id), work = new File(dir, "work");
            try {
                Files.createDirectories(work.toPath());
            } catch (IOException failed) {
                deleteTree(dir);
                return Reply.error(500, "internal", "cannot create the session");
            }
            Reply refused = importInto(harness, sessionId, (String) titleValue, id, dir, work, config);
            if (refused != null) { if (!keepForLater(dir)) deleteTree(dir); return refused; } // an unconfirmed one-shot may still work in it: it goes once containment is confirmed
            return Reply.of(201, AcpJson.object("id", id, "state", "parked", "imported", Boolean.TRUE));
        } finally {
            synchronized (this) { if (reserved) creating--; importing = false; }
        }
    }

    /** The one-shot operation of an import and the session written from it: null when it is registered, else the reply (the caller removes the directory). */
    private Reply importInto(String harness, String sessionId, String title, String id, File dir, File work, Map<String, Object> config) {
        ImportPlan plan = new ImportPlan(sessionId, work.getAbsolutePath());
        OneShot got = oneShot(harness, work, plan, true, true, 0, cfg.harnessOpWaitMillis, loadAnswerMillis(cfg));
        if (got.tooLarge && !got.uncontained) return Reply.error(422, "import_failed", "the history is too large to import");
        Reply failed = notRun(got, "import_failed");
        if (failed != null) return failed;
        if (got.uncontained) return Reply.error(409, "not_stopped", "the adapter of the import could not be confirmed stopped; no session was created");
        Long protocol = AcpJson.integer(got.initialize.get("protocolVersion"));
        if (protocol == null || protocol != 1) return Reply.error(422, "import_failed", "the adapter speaks protocol version " + protocol + ", not 1");
        if (plan.loadMethod == null) return Reply.error(400, "unsupported", "this harness can neither load nor resume a session");
        Map<String, Object> answer = plan.loadSent && !got.answers.isEmpty() ? got.answers.get(got.answers.size() - 1) : null;
        if (answer == null) return Reply.error(422, "import_failed", AcpFrames.withRefusedRequest("the adapter did not answer in time", got.requests));
        Map<String, Object> error = AcpJson.map(answer.get("error"));
        if (error != null) return Reply.error(422, "import_failed", AcpFrames.withRefusedRequest(reasonOf(error), got.requests));
        AcpSession.Adopted adopted = new AcpSession.Adopted(got.initialize, AcpJson.map(answer.get("result")), sessionId);
        Map<String, Object> entry = plan.found;
        AcpSession session;
        try {
            session = AcpSession.createImported(this, id, harness, title, entry == null ? null : AcpJson.str(entry, "title"), entry == null ? null : AcpJson.str(entry, "cwd"), adopted, got.updates, dir, config);
        } catch (IOException | RuntimeException broken) {
            System.err.println("acp: import " + sessionId + ": " + broken);
            return Reply.error(500, "internal", "cannot create the session");
        }
        learned(harness, adopted.protocolVersion, adopted.capabilities, adopted.authMethods, adopted.agentInfo);
        return register(session, dir);
    }

    /** Registers a session made from a one-shot operation; null when it is in the table, else the reply (shutdown closed registration: the session never existed). */
    private Reply register(AcpSession session, File dir) {
        boolean refused;
        synchronized (this) {
            refused = stopped;
            if (!refused) sessions.put(session.id, session);
        }
        if (!refused) return null;
        session.shutdownBegin();
        session.shutdownEnd(0);
        return Reply.error(503, "shutting_down", "the host is shutting down");
    }

    /**
     * The requests of a fork after initialize: the source made live (session/resume, else session/load with the replay discarded, in the source's own work directory),
     * then session/fork {sessionId, cwd: the new work directory, mcpServers: []}. The fork is asked whatever the first call answered: an adapter that forks a stored
     * session needs no live one, and its own error is the reason when it cannot.
     */
    private static final class ForkPlan implements Plan {
        final String sessionId, sourceWork, newWork;
        volatile boolean unsupported, forkSent;
        private boolean started;

        final List<Object> sourceExtra, newExtra; // additionalDirectories (a pad directory) of the source and of the fork, or null

        ForkPlan(String sessionId, String sourceWork, String newWork, List<Object> sourceExtra, List<Object> newExtra) { this.sessionId = sessionId; this.sourceWork = sourceWork; this.newWork = newWork; this.sourceExtra = sourceExtra; this.newExtra = newExtra; }

        @Override public Step next(Map<String, Object> initialize, List<Map<String, Object>> answers) {
            if (!started) {
                started = true;
                Map<String, Object> caps = capabilitiesOf(initialize), sessionCaps = AcpJson.map(caps, "sessionCapabilities");
                if (!AcpSession.canFork(caps)) { unsupported = true; return null; }
                String live = sessionCaps != null && sessionCaps.get("resume") != null ? "session/resume" : caps != null && AcpJson.isTrue(caps.get("loadSession")) ? "session/load" : null;
                if (live != null) {
                    Map<String, Object> params = AcpJson.object("sessionId", sessionId, "cwd", sourceWork, "mcpServers", new ArrayList<Object>());
                    if (sourceExtra != null) params.put("additionalDirectories", sourceExtra);
                    return new Step(live, params);
                }
            }
            if (forkSent) return null;
            forkSent = true;
            Map<String, Object> forkParams = AcpJson.object("sessionId", sessionId, "cwd", newWork, "mcpServers", new ArrayList<Object>());
            if (newExtra != null) forkParams.put("additionalDirectories", newExtra);
            return new Step("session/fork", forkParams);
        }
    }

    /**
     * POST fork (docs/ACP.md 6.8; the route exists only with the capability flag, which the caller checked): needs control and no running turn; one one-shot operation
     * forks the adapter's session into a new work directory, and the parked session gets the source's settings and a copy of its transcript.
     */
    private Reply fork(AcpSession source, String client, JobServer.AcpRequest request) {
        Reply denied = source.controlCheck(client);
        if (denied != null) return denied;
        if (cfg.cwdBound.containsKey(source.harness)) return Reply.error(400, "unsupported", cfg.cwdBound.get(source.harness));
        if (stopped) return Reply.error(503, "shutting_down", "the host is shutting down");
        Map<String, Object> body = body(request);
        if (body == null) return Reply.error(400, "bad_request", "the body must be a JSON object");
        Object titleValue = body.get("title");
        if (titleValue != null && !(titleValue instanceof String)) return Reply.error(400, "bad_request", "title must be text");
        AcpSession.ForkSource from = source.forkSource();
        if (from.refused != null) return from.refused;
        try { // forkSource took the lease on the source: it ends when the fork has settled (an unconfirmed adapter keeps its own, see forkInto)
            String id;
            synchronized (this) {
                if (sessions.size() + creating >= cfg.maxSessions) return Reply.error(409, "too_many_sessions", "this device keeps at most " + cfg.maxSessions + " sessions; delete one first");
                do id = hex(8); while (sessions.containsKey(id) || new File(sessionsDir, id).exists());
                creating++;
            }
            File dir = new File(sessionsDir, id), work = new File(dir, "work");
            try {
                try {
                    Files.createDirectories(work.toPath());
                    if (source.additionalDirectories() != null) writePad(new File(dir, "pad"), Files.readAllBytes(new File(source.pad, PAD_FILE).toPath())); // the fork keeps the preferences: its own copy, so every later revival sends it too
                } catch (IOException failed) {
                    deleteTree(dir);
                    return Reply.error(500, "internal", "cannot create the session");
                }
                Reply refused = forkInto(source, from, (String) titleValue, id, dir, work);
                if (refused != null) { if (!keepForLater(dir)) deleteTree(dir); return refused; }
                return Reply.of(201, AcpJson.object("id", id, "state", "parked", "forked_from", source.id));
            } finally {
                synchronized (this) { creating--; }
            }
        } finally {
            source.endFork();
        }
    }

    private Reply forkInto(AcpSession source, AcpSession.ForkSource from, String title, String id, File dir, File work) {
        List<Object> newExtra = new File(dir, "pad").isDirectory() ? new ArrayList<Object>(Collections.<Object>singletonList(new File(dir, "pad").getAbsolutePath())) : null;
        ForkPlan plan = new ForkPlan(from.acpSessionId, from.work.getAbsolutePath(), work.getAbsolutePath(), source.additionalDirectories(), newExtra);
        OneShot got = oneShot(source.harness, work, plan, false, true, 0, cfg.harnessOpWaitMillis, loadAnswerMillis(cfg));
        if (got.uncontained && got.life != null) retain(got.life, from.work.getParentFile(), source); // it also read the source's directory: that stays too, and the source keeps its lease until the adapter is confirmed stopped
        Reply failed = notRun(got, "fork_failed");
        if (failed != null) return failed;
        if (got.uncontained) return Reply.error(409, "not_stopped", "the adapter of the fork could not be confirmed stopped; no session was created");
        Long protocol = AcpJson.integer(got.initialize.get("protocolVersion"));
        if (protocol == null || protocol != 1) return Reply.error(422, "fork_failed", "the adapter speaks protocol version " + protocol + ", not 1");
        if (plan.unsupported) return Reply.error(400, "unsupported", "this agent cannot fork a session");
        Map<String, Object> answer = plan.forkSent && !got.answers.isEmpty() ? got.answers.get(got.answers.size() - 1) : null;
        if (answer == null) return Reply.error(422, "fork_failed", AcpFrames.withRefusedRequest("the adapter did not answer in time", got.requests));
        Map<String, Object> error = AcpJson.map(answer.get("error"));
        if (error != null) return Reply.error(422, "fork_failed", AcpFrames.withRefusedRequest(reasonOf(error), got.requests));
        String forked = AcpJson.str(AcpJson.map(answer.get("result")), "sessionId");
        if (forked == null || forked.isEmpty()) return Reply.error(422, "fork_failed", "the adapter answered without a session id");
        AcpSession session;
        try {
            session = AcpSession.createForked(this, id, source.harness, title, new AcpSession.Adopted(got.initialize, null, forked), from, dir);
        } catch (IOException | RuntimeException broken) {
            System.err.println("acp: fork of " + source.id + ": " + broken);
            return Reply.error(500, "internal", "cannot create the session");
        }
        return register(session, dir);
    }

    // --- idempotency keys (the job rules, docs/JOB_API.md) --------------------------------------------------------------------

    private synchronized Idem claim(String key) {
        long now = nowMillis();
        for (Iterator<Idem> it = keys.values().iterator(); it.hasNext(); ) {
            Idem entry = it.next();
            if (!entry.pending && now - entry.created >= KEY_MILLIS) it.remove();
        }
        Idem found = keys.get(key);
        if (found != null) return new Idem(found.sha256, found.id, found.created, found.pending);
        keys.put(key, new Idem(null, null, now, true));
        return null;
    }

    private synchronized void release(String key) {
        Idem found = keys.get(key);
        if (found != null && found.pending) keys.remove(key);
    }

    private synchronized void pruneKeys() {
        long now = nowMillis();
        for (Iterator<Idem> it = keys.values().iterator(); it.hasNext(); ) {
            Idem entry = it.next();
            if (!entry.pending && now - entry.created >= KEY_MILLIS) it.remove();
        }
    }

    private static void writeKeyRecord(File dir, String key, String hash, long created) throws IOException {
        Map<String, Object> record = AcpJson.object("key", key, "sha256", hash, "created", AcpJson.num(created / 1000.0));
        File temp = new File(dir, "idempotency.tmp");
        try (java.io.FileOutputStream out = new java.io.FileOutputStream(temp)) {
            out.write(AcpJson.bytes(AcpJson.write(record)));
            out.getFD().sync();
        }
        Files.move(temp.toPath(), new File(dir, "idempotency").toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    }

    private void loadKey(File dir) {
        File record = new File(dir, "idempotency");
        try {
            if (!record.isFile() || record.length() > 4096) return;
            Map<String, Object> parsed = AcpJson.map(AcpJson.parse(new String(Files.readAllBytes(record.toPath()), StandardCharsets.UTF_8)));
            if (parsed == null) return;
            String key = AcpJson.str(parsed, "key"), sha = AcpJson.str(parsed, "sha256");
            Object created = parsed.get("created");
            if (key == null || sha == null || !(created instanceof Number)) return;
            long millis = (long) (((Number) created).doubleValue() * 1000);
            if (!key.matches("[A-Za-z0-9_-]{16,64}") || nowMillis() - millis >= KEY_MILLIS) return;
            synchronized (this) {
                Idem old = keys.get(key);
                if (old == null || old.created < millis) keys.put(key, new Idem(sha, dir.getName(), millis, false));
            }
        } catch (IOException | IllegalArgumentException unreadable) {
        }
    }

    // --- helpers ------------------------------------------------------------------------------------------------------------------

    static String decodeUtf8(byte[] body) {
        try {
            return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(body)).toString();
        } catch (CharacterCodingException error) {
            throw new IllegalArgumentException("the body is not UTF-8");
        }
    }

    static String sha256(byte[] bytes) {
        try {
            StringBuilder out = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(bytes)) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
            return out.toString();
        } catch (java.security.NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    static String sha256(String text) { return sha256(text.getBytes(StandardCharsets.UTF_8)); }

    private String hex(int bytes) {
        byte[] value = new byte[bytes];
        random.nextBytes(value);
        StringBuilder out = new StringBuilder();
        for (byte b : value) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return out.toString();
    }

    /**
     * The preferences file of a harness in {@link #padHarnesses} (Vibe): a directory of its own that holds only that file, read-only (0555 / 0444), handed to the
     * adapter as an additional directory. Vibe loads a project AGENTS.md only from a trusted folder, and trusting the task folder lets the model write its own
     * .vibe/config.toml or hooks there (docs/ACP.md 6.9); an additional directory is loaded without trust, and read-only keeps the model's edit tool from adding
     * a .vibe/ to it. On the phone the model has the app's UID: this is permission bits plus Vibe's own shell ask, not isolation.
     */
    private static void writePad(File pad, byte[] bytes) throws IOException {
        Files.createDirectories(pad.toPath());
        File file = new File(pad, PAD_FILE);
        Files.write(file.toPath(), bytes, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
        file.setWritable(false, false);
        pad.setWritable(false, false);
    }

    /** The harnesses whose preferences file goes to a pad directory instead of the task folder. Package-private and not final: the tests add their stand-in. */
    static volatile java.util.Set<String> padHarnesses = java.util.Collections.singleton("vibe");
    static final String PAD_FILE = "AGENTS.md";

    private static void deleteTree(File file) {
        if (file.isDirectory() && !Files.isSymbolicLink(file.toPath())) file.setWritable(true); // a pad directory is read-only: its file could not be removed
        File[] children = file.isDirectory() && !Files.isSymbolicLink(file.toPath()) ? file.listFiles() : null;
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }

    /** Anonymous classes, not lambdas: android.jar has no LambdaMetafactory to compile them against. */
    static ThreadFactory daemon(final String name) {
        return new ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, name);
                thread.setDaemon(true);
                return thread;
            }
        };
    }
}
