package com.vokativ.phoneagent.authlab;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.math.BigDecimal;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitOption;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.PosixFilePermission;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collection;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The job API of docs/JOB_API.md for the regular app, on 127.0.0.1 only (8765 is the Terminal app's forwarder to
 * agentd). Plain Java, no Android classes, so the workstation can run it with a stub Runner
 * (tests/StubJobRunner.java); in the app, JobSessions runs each job as a SessionRunner session.
 *
 * root/token     the bearer token (missing or blank: every request gets 503)
 * root/jobs/<id>/work  the job's work directory, holding exactly its input files when it starts
 *
 * The app has no LAN guard yet (HARDENING_BACKLOG.md §6), so LAN protection is off (D18): jobs run, lan_guard.state
 * is "none", and a request to turn it on gets 501. A settings.json from an older build is ignored.
 *
 * One job runs at a time, first in first out. Job records live in memory; after a restart earlier ids are 404.
 */
final class JobServer {
    static final int PORT = 8766;
    /**
     * The test-only fixture copy (build.py --fixture, package {@link #FIXTURE_PACKAGE}) listens here instead, so it never collides with the real app's
     * server on the same device, and a test aimed at the fixture can never reach the real app's server (the owner's sign-ins) by mistake.
     */
    static final int FIXTURE_PORT = 8786;
    static final String FIXTURE_PACKAGE = "com.vokativ.phoneagent.authlab.fixture";

    /** The loopback port of this install's job server. */
    static int port(String packageName) { return FIXTURE_PACKAGE.equals(packageName) ? FIXTURE_PORT : PORT; }
    static final String TEST_HARNESS = "test-shell";
    private static final int LOG_TAIL = 4000, MAX_BODY = 64 << 20, MAX_HEAD = 16384, HANDLERS = 16;
    private static final long FILES_SECONDS = 3600;
    /**
     * How long a connection lives before the watchdog closes it: REQUEST_SECONDS for every route, LONG_OPERATION_SECONDS for POST .../import and POST .../fork alone
     * (docs/ACP.md 6.7 and 6.8: the broker's worst case is the wait for the device, the adapter's answers up to 4 x harness_op_wait and the stop, 170 s by default,
     * AcpBroker.loadWorstCaseMillis; the deadline stays above it, AcpCoreCheck asserts that). The same 180 s
     * is what PhoneListener and the client's read timeout allow those two routes. Instance fields, so the workstation tests can shorten them.
     */
    static final long REQUEST_SECONDS = 60, LONG_OPERATION_SECONDS = 180;
    private static final Pattern LONG_ACP_PATH = Pattern.compile("/v1/acp/sessions/(import|[^/]+/fork)");
    /** GET /v1/acp/sessions/&lt;id&gt;/file and .../preview: a name that is not valid UTF-8 percent-encoding is refused like any other bad path (docs/ACP.md section 4). */
    private static final Pattern FILE_ACP_PATH = Pattern.compile("/v1/acp/sessions/[^/]+/(file|preview)");
    /** A file stream (GET .../file) is closed after this long without a byte written to the phone (a frozen phone keeps its connection open with a zero window). */
    static final long FILE_STALL_SECONDS = 60;
    volatile long requestSeconds = REQUEST_SECONDS, longOperationSeconds = LONG_OPERATION_SECONDS, fileStallSeconds = FILE_STALL_SECONDS;
    private static final Pattern JOB_PATH = Pattern.compile("/v1/jobs/([0-9a-f]{16})(/files|/cancel)?");
    private static final Pattern LOGOUT_PATH = Pattern.compile("/v1/accounts/([a-z0-9-]{1,32})/logout");
    private static final Pattern LOGIN_PATH = Pattern.compile("/v1/logins/([0-9a-f]{16})(/input|/cancel)?");
    private static final String NO_LAN_GUARD = "LAN protection is not available yet on this backend";
    private static final long KEY_SECONDS = 24 * 3600;
    private static final Pattern KEY_TEXT = Pattern.compile("[A-Za-z0-9_-]{16,64}");
    private static final byte[] ZEROS = new byte[65536];

    /** Runs jobs: the app's SessionRunner (JobSessions), or the workstation test's stub. */
    interface Runner {
        /** Every harness a job may name (TEST_HARNESS aside), with its version or null. */
        Map<String, String> versions();
        /**
         * Claims the device for one job and prepares it without starting anything, or returns null while the device
         * is busy with something else (the job then stays queued). Called with the server's lock held: must not block.
         */
        Run prepare(String jobId, String harness, String prompt, File work, int timeoutSeconds) throws Exception;
    }

    interface Run {
        /** The job's combined output; may not exist yet. */
        File log();
        /** Asks the run to stop everything it started; must not block. */
        void cancel();
        /** Runs the job to its end, stopping every process it started, and never throws. */
        Result run();
    }

    /**
     * The sign-in API of docs/PHONE_CLIENT.md section 5 (LoginFlows, over SessionRunner in the app and over a fake
     * harness in the workstation test). Without one (agentd's way) every /v1/accounts and /v1/logins route is 404. A
     * method sets status[0] when the answer is not 200 (a reply with an "error" and status 200 becomes 400). No reply,
     * error or log line of the server or of an implementation may hold the text given to input().
     */
    interface Logins {
        /** GET /v1/accounts: the cached sign-in state per harness; starts nothing. */
        Object accounts();
        /** POST /v1/logins: 201 {"id"}, 400 for a bad request, 409 {"busy": "login|job"} while the device is taken. */
        Object start(Map<?, ?> request, int[] status);
        /** GET /v1/logins/&lt;id&gt;: 404 for an unknown id. */
        Object get(String id, int[] status);
        /** POST /v1/logins/&lt;id&gt;/input {"text"}: only while the sign-in is waiting for it. */
        Object input(String id, Map<?, ?> request, int[] status);
        /** POST /v1/logins/&lt;id&gt;/cancel: a finished sign-in keeps its final state. */
        Object cancel(String id, int[] status);
        /**
         * POST /v1/accounts/&lt;harness&gt;/logout {"confirm", "stop_tasks"}: removes the agent's sign-in from this device (docs/PHONE_CLIENT.md section 5.5): 200, 400,
         * 409 {"busy": "job|login|tasks"}, 500, 503.
         */
        Object logout(String harness, Map<?, ?> request, int[] status);
    }

    /**
     * The ACP routes of docs/ACP.md section 4 (AcpBroker): everything under /v1/acp, answered after the bearer token has
     * been checked. Without one every /v1/acp route is 503 acp_disabled. The broker serializes its replies itself (ACP frames
     * keep their integers, which Json would turn into doubles).
     */
    interface Acp {
        /** Answers one request; never null, never throws. May block (the events long-poll holds a handler thread up to 25 s). */
        AcpReply handle(AcpRequest request);
        /** The JSON text of health's "acp" object, or null. testMode: the server's test mode (the test harnesses are listed only then). */
        String health(boolean testMode);
    }

    /** One request under /v1/acp: the body is the raw bytes (at most ACP_MAX_BODY), the query decoded. */
    static final class AcpRequest {
        final String method, path;
        final Map<String, String> query, headers;
        final byte[] body;
        final boolean testMode;
        /** True once the client has closed its side of this request's connection (a Cancel on the phone): for a route that may run long. Never true for a request built without a connection. */
        final java.util.function.BooleanSupplier peerGone;

        AcpRequest(String method, String path, Map<String, String> query, Map<String, String> headers, byte[] body, boolean testMode) {
            this(method, path, query, headers, body, testMode, NEVER);
        }

        AcpRequest(String method, String path, Map<String, String> query, Map<String, String> headers, byte[] body, boolean testMode, java.util.function.BooleanSupplier peerGone) {
            this.method = method; this.path = path; this.query = query; this.headers = headers; this.body = body; this.testMode = testMode; this.peerGone = peerGone;
        }

        private static final java.util.function.BooleanSupplier NEVER = new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return false; } };
    }

    /** The answer: a status and JSON text, the work directory of a session to stream as tar, or one regular file (status and json unused then). */
    static final class AcpReply {
        final int status;
        final String json;
        final File tarRoot;
        final Map<String, String> headers;
        final FileStream file;

        AcpReply(int status, String json, File tarRoot, Map<String, String> headers) {
            this(status, json, tarRoot, headers, null);
        }

        AcpReply(int status, String json, File tarRoot, Map<String, String> headers, FileStream file) {
            this.status = status; this.json = json; this.tarRoot = tarRoot; this.headers = headers; this.file = file;
        }
    }

    /**
     * One already opened regular file that is the whole reply (docs/ACP.md section 4, GET .../file): 200 with an exact Content-Length, octet-stream, nosniff.
     * {@link #close} is called exactly once, whether or not the copy ran.
     */
    interface FileStream {
        /** The size the file had when it was opened. */
        long length();

        /** Writes exactly {@link #length} bytes; an IOException if the file gives fewer (the connection then ends short, which the phone reads as a failure). */
        void copyTo(OutputStream out) throws IOException;

        void close();
    }

    static final class Result {
        Integer exit, stray;
        boolean timedOut, cancelled;
        String error;
        /** Processes still alive after the last SIGKILL: the job ends failed and is listed as uncontained. */
        final List<Integer> survivors = new ArrayList<>();
    }

    private static final class Job {
        final String id, harness, prompt;
        final int timeout;
        final double created;
        final File work;
        String state = "queued", error;
        Double started, seconds;
        Integer exit, stray;
        boolean timedOut, over, cancelRequested;
        Run run;
        File log;

        Job(String id, String harness, String prompt, int timeout, File work) {
            this.id = id; this.harness = harness; this.prompt = prompt; this.timeout = timeout; this.work = work;
            created = now();
        }

        /** Every field but log_tail; the caller holds the server's lock, so a final state comes with all its fields. */
        Map<String, Object> json() {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("id", id); out.put("harness", harness); out.put("state", state); out.put("timeout", timeout);
            out.put("created", created);
            if (started != null) out.put("started", started);
            if (over) {
                out.put("exit", exit); out.put("timed_out", timedOut); out.put("seconds", seconds);
                out.put("stray_processes_killed", stray);
            } else if (seconds != null) out.put("seconds", seconds);
            if (error != null) out.put("error", error);
            return out;
        }
    }

    private final File tokenFile, jobsDir;
    private final Runner runner;
    private final Map<String, Job> jobs = new HashMap<>();
    private final ArrayDeque<Job> queue = new ArrayDeque<>();
    private final Map<String, List<Integer>> uncontained = new TreeMap<>();
    private final SecureRandom random = new SecureRandom();
    private final Map<String, Idem> keys = new HashMap<>(); // Idempotency-Keys, guarded by this
    private final ThreadPoolExecutor handlers = new ThreadPoolExecutor(HANDLERS, HANDLERS, 60, TimeUnit.SECONDS,
        new ArrayBlockingQueue<Runnable>(HANDLERS), daemon("job-api"));
    private final ScheduledExecutorService watchdog = Executors.newSingleThreadScheduledExecutor(daemon("job-api-watchdog"));
    private volatile boolean testMode;
    private volatile Supplier<String> serviceSupplier;
    private volatile Logins logins;
    private volatile Acp acp;
    private ServerSocket socket;
    private Thread acceptThread;
    private Thread workerThread;
    private volatile boolean stopped;
    private final java.util.Set<Socket> openSockets = new java.util.HashSet<Socket>();

    JobServer(File root, Runner runner) throws IOException {
        tokenFile = new File(root, "token");
        jobsDir = new File(root, "jobs");
        if (!jobsDir.isDirectory() && !jobsDir.mkdirs()) throw new IOException("Cannot create " + jobsDir);
        this.runner = runner;
        loadKeys();
    }

    /** Test mode adds TEST_HARNESS; only the device owner can turn it on (the app: an adb intent), and it is not saved. */
    void setTestMode(boolean on) { testMode = on; }

    boolean isTestMode() { return testMode; }

    /**
     * Adds a "service" object to /v1/health: the supplier returns a JSON object as text (JobServer has no JSON library
     * of its own to share with Android's). A supplier that throws or returns anything else leaves "service" out.
     */
    void setServiceStatus(Supplier<String> supplier) { serviceSupplier = supplier; }

    /** Adds the sign-in routes (setServiceStatus's way); without it they are 404. */
    void setLogins(Logins value) { logins = value; }

    /** Adds the ACP routes under /v1/acp and health's "acp" object; without it the routes are 503 acp_disabled and health has no "acp". */
    void setAcp(Acp value) { acp = value; }

    /** Binds 127.0.0.1:port (0 picks one) and starts serving; returns the port. */
    synchronized int start(int port) throws IOException {
        if (stopped) throw new IllegalStateException("job server is stopped");
        if (socket != null) return socket.getLocalPort();
        final ServerSocket bound = new ServerSocket();
        bound.setReuseAddress(true);
        bound.bind(new InetSocketAddress(InetAddress.getByAddress(new byte[] {127, 0, 0, 1}), port), 50);
        socket = bound;
        acceptThread = daemon("job-api-accept").newThread(new Runnable() { @Override public void run() { accept(bound); } });
        acceptThread.start();
        workerThread = daemon("job-api-worker").newThread(new Runnable() { @Override public void run() { work(); } });
        workerThread.start();
        return bound.getLocalPort();
    }

    /** Number of currently tracked accepted sockets (for shutdown tests). */
    synchronized int openSocketCount() { return openSockets.size(); }

    /** True while the accept thread has not yet returned (for shutdown tests). */
    synchronized boolean acceptAlive() { return acceptThread != null && acceptThread.isAlive(); }

    /** Stops accepting requests, closes the listening socket and every accepted connection immediately, and shuts down the worker and pools. */
    void stop() {
        List<Socket> toClose;
        synchronized (this) {
            if (stopped) return;
            stopped = true;
            ServerSocket bound = socket;
            socket = null;
            if (bound != null) try { bound.close(); } catch (IOException ignored) { }
            toClose = new ArrayList<Socket>(openSockets);
            openSockets.clear();
            notifyAll();
            if (workerThread != null) workerThread.interrupt();
            handlers.shutdownNow();
            watchdog.shutdownNow();
        }
        for (Socket open : toClose) close(open);
    }

    // --- jobs ---------------------------------------------------------------------------------------------------

    private void work() {
        while (!stopped) {
            Job job = null;
            try {
                Run run;
                synchronized (this) {
                    while (queue.isEmpty() && !stopped) wait();
                    if (stopped) return;
                    job = queue.peekFirst(); // stays counted in health's queue while it waits for the device
                    if (!"queued".equals(job.state)) { queue.removeFirst(); continue; }
                    try {
                        run = runner.prepare(job.id, job.harness, job.prompt, job.work, job.timeout);
                    } catch (Exception error) {
                        refuse(job, "could not start: " + error);
                        continue;
                    }
                    if (run != null) {
                        queue.removeFirst();
                        job.run = run; job.log = run.log(); job.started = now(); job.state = "running";
                    }
                }
                if (run == null) { Thread.sleep(1000); continue; } // an auth-lab session has the device
                long start = System.nanoTime();
                Result result = run.run();
                double seconds = Math.round((System.nanoTime() - start) / 1e8) / 10.0;
                synchronized (this) { finish(job, result, seconds); }
            } catch (InterruptedException ignored) {
                if (stopped) return;
            } catch (Throwable error) { // a broken job, even an Error, must not stop the queue
                System.err.println("job server worker: " + error);
                if (job != null) synchronized (this) { crash(job, error); }
            }
        }
    }

    /** A job refused at the front of the queue: failed, with only seconds 0. Caller holds the lock. */
    private void refuse(Job job, String error) {
        queue.remove(job);
        job.seconds = 0.0; job.error = error; job.state = "failed";
    }

    /** A job whose runner threw: failed, off the queue, with a plain message. Caller holds the lock. */
    private void crash(Job job, Throwable error) {
        if (!"queued".equals(job.state) && !"running".equals(job.state)) return;
        queue.remove(job);
        job.run = null;
        job.error = "the job server stopped this job because of an internal error: " + error;
        if (job.started == null) job.seconds = 0.0;
        else {
            job.seconds = Math.round((now() - job.started) * 10) / 10.0;
            job.over = true; // exit, stray_processes_killed stay null: nothing is known about them
        }
        job.state = "failed";
    }

    /** Caller holds the lock. The state goes last. */
    private void finish(Job job, Result result, double seconds) {
        job.run = null;
        job.exit = result.exit; job.timedOut = result.timedOut; job.stray = result.stray; job.seconds = seconds;
        job.over = true;
        if (!result.survivors.isEmpty()) {
            uncontained.put(job.id, new ArrayList<>(result.survivors));
            job.error = "could not confirm that the job's processes stopped (still alive: " + result.survivors + ")";
            job.state = "failed";
        } else if (result.error != null) {
            job.error = result.error;
            job.state = "failed";
        } else if (!result.timedOut && (result.cancelled || job.cancelRequested)) job.state = "cancelled";
        else job.state = "exited";
    }

    private Object submit(Map<?, ?> request, int[] status, String key, String hash) throws IOException {
        Object harness = request.get("harness"), prompt = request.get("prompt"), timeout = request.get("timeout");
        Object files = request.get("files");
        if (!(harness instanceof String) || !(TEST_HARNESS.equals(harness) ? testMode : runner.versions().containsKey(harness)))
            return bad(harness instanceof String && HarnessModules.paused((String) harness) ? HarnessModules.pausedMessage((String) harness) : "unknown harness");
        if (!(prompt instanceof String) || ((String) prompt).isEmpty()) return bad("prompt must be a non-empty string");
        int seconds = 600;
        if (timeout != null) {
            if (!(timeout instanceof Double)) return bad("timeout must be a number of seconds");
            seconds = (int) Math.max(10, Math.min((Double) timeout, 3600));
        }
        if (files != null && !(files instanceof Map)) return bad("files must map names to base64");
        String id;
        synchronized (this) {
            do id = hex(8); while (jobs.containsKey(id) || new File(jobsDir, id).exists());
        }
        File dir = new File(jobsDir, id), work = new File(dir, "work");
        try {
            Files.createDirectories(work.toPath());
            if (files != null) for (Map.Entry<?, ?> entry : ((Map<?, ?>) files).entrySet()) {
                String name = relative((String) entry.getKey());
                if (name == null) throw new IllegalArgumentException("bad file name " + entry.getKey());
                if (!(entry.getValue() instanceof String)) throw new IllegalArgumentException("file data must be base64");
                String data = (String) entry.getValue();
                if (data.length() % 4 != 0) throw new IllegalArgumentException("bad base64 for " + name);
                byte[] bytes = Base64.getDecoder().decode(data); // RFC 4648 alphabet only
                File target = new File(work, name);
                Files.createDirectories(target.getParentFile().toPath());
                Files.write(target.toPath(), bytes, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
            }
        } catch (IllegalArgumentException | IOException error) {
            deleteTree(dir.toPath());
            return bad(error instanceof IOException ? "cannot write the input files: " + error.getMessage() : error.getMessage());
        }
        synchronized (this) {
            Job job = new Job(id, (String) harness, (String) prompt, seconds, work);
            if (key != null) { // the record goes in with the job, before the 201
                try {
                    writeKeyRecord(dir, key, hash, job.created);
                } catch (IOException error) {
                    deleteTree(dir.toPath());
                    status[0] = 500;
                    return error("cannot record the Idempotency-Key: " + error.getMessage());
                }
                Idem entry = keys.get(key); // ours: claimed and still pending
                entry.sha256 = hash; entry.id = id; entry.created = job.created; entry.pending = false;
            }
            jobs.put(id, job);
            queue.addLast(job);
            notifyAll();
        }
        status[0] = 201;
        Map<String, Object> reply = new LinkedHashMap<>();
        reply.put("id", id);
        return reply;
    }

    // --- Idempotency-Key (docs/JOB_API.md) ----------------------------------------------------------------------

    /** What the server knows of one key: pending while its first request is handled, then the job that request made. */
    private static final class Idem {
        String sha256, id;
        double created;
        boolean pending;

        Idem(String sha256, String id, double created, boolean pending) {
            this.sha256 = sha256; this.id = id; this.created = created; this.pending = pending;
        }
    }

    /** The key in an Idempotency-Key value (the quotes are optional), or null if it is not 16 to 64 of [A-Za-z0-9_-]. */
    static String idempotencyKey(String value) {
        if (value == null) return null;
        if (value.length() >= 2 && value.startsWith("\"") && value.endsWith("\"")) value = value.substring(1, value.length() - 1);
        return KEY_TEXT.matcher(value).matches() ? value : null;
    }

    /**
     * Looks a key up before the request's body is read. Null: the key was free and is now reserved for the caller,
     * who must release() it unless a job records it. Otherwise a copy of what is known: pending (the first request is
     * still being handled) or the job it made. A record older than 24 hours is forgotten.
     */
    private synchronized Idem claim(String key) {
        double now = now();
        for (Iterator<Idem> each = keys.values().iterator(); each.hasNext(); ) {
            Idem entry = each.next();
            if (!entry.pending && now - entry.created >= KEY_SECONDS) each.remove();
        }
        Idem found = keys.get(key);
        if (found != null) return new Idem(found.sha256, found.id, found.created, found.pending);
        keys.put(key, new Idem(null, null, now, true));
        return null;
    }

    /** Drops the reservation of a request that made no job; a key a job recorded stays. */
    private synchronized void release(String key) {
        Idem found = keys.get(key);
        if (found != null && found.pending) keys.remove(key);
    }

    /** jobs/ID/idempotency: the key, the SHA-256 of the request body bytes and the job's creation time, written whole or not at all. */
    private static void writeKeyRecord(File dir, String key, String hash, double created) throws IOException {
        Map<String, Object> record = new LinkedHashMap<>();
        record.put("key", key); record.put("sha256", hash); record.put("created", created);
        byte[] bytes = Json.write(record).getBytes(StandardCharsets.UTF_8);
        File temp = new File(dir, "idempotency.tmp");
        try (java.io.FileOutputStream out = new java.io.FileOutputStream(temp)) {
            out.write(bytes);
            out.getFD().sync();
        }
        Files.move(temp.toPath(), new File(dir, "idempotency").toPath(), StandardCopyOption.ATOMIC_MOVE);
        try (java.nio.channels.FileChannel channel = java.nio.channels.FileChannel.open(dir.toPath())) {
            channel.force(true);
        } catch (IOException | UnsupportedOperationException ignored) { }
    }

    /** At start: the records under 24 hours old in the job directories, so that a replay after a restart finds its job id. */
    private void loadKeys() {
        File[] dirs = jobsDir.listFiles();
        if (dirs == null) return;
        for (File dir : dirs) {
            File record = new File(dir, "idempotency");
            try {
                if (!dir.getName().matches("[0-9a-f]{16}") || !record.isFile() || record.length() > 4096) continue;
                Object parsed = Json.parse(new String(Files.readAllBytes(record.toPath()), StandardCharsets.UTF_8));
                if (!(parsed instanceof Map)) continue;
                Object key = ((Map<?, ?>) parsed).get("key"), sha = ((Map<?, ?>) parsed).get("sha256"), created = ((Map<?, ?>) parsed).get("created");
                if (!(key instanceof String) || !KEY_TEXT.matcher((String) key).matches() || !(sha instanceof String)
                    || !(created instanceof Double) || now() - (Double) created >= KEY_SECONDS) continue;
                Idem old = keys.get(key);
                if (old == null || old.created < (Double) created)
                    keys.put((String) key, new Idem((String) sha, dir.getName(), (Double) created, false));
            } catch (IOException | IllegalArgumentException unreadable) { // not a record; the job's directory is not ours to judge
            }
        }
    }

    private static String sha256(byte[] bytes) {
        try {
            StringBuilder out = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(bytes)) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
            return out.toString();
        } catch (java.security.NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** The answer to a request whose key is already known (a copy from claim()). */
    private static void replyKnown(OutputStream out, Idem known, String hash) throws IOException {
        if (known.pending) reply(out, 409, error("the first request with this key is still being handled; ask again"));
        else if (!known.sha256.equals(hash)) reply(out, 422, error("that Idempotency-Key was used for a different request"));
        else {
            Map<String, Object> replay = new LinkedHashMap<>();
            replay.put("id", known.id); replay.put("replayed", true);
            reply(out, 200, replay);
        }
    }

    /** A relative POSIX name that stays inside the work directory, normalised; null otherwise. */
    static String relative(String name) {
        if (name.isEmpty() || name.startsWith("/") || name.indexOf('\0') >= 0) return null;
        ArrayDeque<String> parts = new ArrayDeque<>();
        for (String part : name.split("/")) {
            if (part.isEmpty() || part.equals(".")) continue;
            if (!part.equals("..")) parts.addLast(part);
            else if (parts.pollLast() == null) return null;
        }
        if (parts.isEmpty()) return null;
        StringBuilder out = new StringBuilder();
        for (String part : parts) out.append(out.length() > 0 ? "/" : "").append(part);
        return out.toString();
    }

    private Object cancel(Job job) {
        Map<String, Object> reply = new LinkedHashMap<>();
        synchronized (this) {
            if ("queued".equals(job.state)) job.state = "cancelled"; // the worker drops it; it never starts
            else if ("running".equals(job.state)) {
                job.cancelRequested = true;
                if (job.run != null) job.run.cancel();
            }
            reply.put("id", job.id);
            reply.put("state", "running".equals(job.state) ? "cancelling" : job.state);
        }
        return reply;
    }

    private Object jobStatus(Job job) throws IOException {
        Map<String, Object> out;
        File log;
        synchronized (this) { out = job.json(); log = job.log; }
        out.put("log_tail", log == null ? "" : tail(log));
        return out;
    }

    private static String tail(File log) {
        try (RandomAccessFile file = new RandomAccessFile(log, "r")) {
            long length = file.length();
            byte[] bytes = new byte[(int) Math.min(length, LOG_TAIL)];
            file.seek(length - bytes.length);
            file.readFully(bytes);
            return new String(bytes, StandardCharsets.UTF_8); // malformed bytes become U+FFFD
        } catch (IOException missing) {
            return "";
        }
    }

    // --- health and settings ------------------------------------------------------------------------------------

    private Object health() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true);
        out.put("harnesses", new LinkedHashMap<>(runner.versions()));
        out.put("browser_cdp", null); // the app has no shared CDP browser
        out.put("settings", settingsJson());
        Map<String, Object> guard = new LinkedHashMap<>();
        guard.put("state", "none");
        guard.put("error", null);
        out.put("lan_guard", guard);
        synchronized (this) {
            int queued = 0;
            for (Job job : queue) if ("queued".equals(job.state)) queued++;
            out.put("queue", queued);
            // An id leaves the list once none of its survivors is alive (a reused pid keeps it listed: the safe side).
            for (Iterator<List<Integer>> it = uncontained.values().iterator(); it.hasNext(); ) {
                boolean alive = false;
                for (int pid : it.next()) alive |= new File("/proc/" + pid).exists();
                if (!alive) it.remove();
            }
            out.put("uncontained_jobs", new ArrayList<>(uncontained.keySet()));
        }
        Object service = service(); // outside the lock: the supplier is not ours
        if (service != null) out.put("service", service);
        Acp backend = acp;
        if (backend != null) {
            try {
                String text = backend.health(testMode);
                if (text != null) out.put("acp", new Json.Raw(text));
            } catch (RuntimeException failed) { // health must answer even if the broker cannot
            }
        }
        return out;
    }

    /** The supplier's object as raw JSON, or null when there is none or it failed or returned something else. */
    private Object service() {
        Supplier<String> supplier = serviceSupplier;
        if (supplier == null) return null;
        try {
            String text = supplier.get();
            if (text == null || text.trim().isEmpty() || !(Json.parse(text) instanceof Map)) return null;
            return new Json.Raw(text.trim());
        } catch (Throwable failed) {
            return null;
        }
    }

    private static Map<String, Object> settingsJson() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("block_lan", false);
        return out;
    }

    /** block_lan false (the only state there is) changes nothing; true is 501 until the app has a LAN guard. */
    private Object postSettings(Map<?, ?> request, int[] status) {
        Object wanted = request.get("block_lan");
        if (request.containsKey("block_lan") && !(wanted instanceof Boolean)) return bad("block_lan must be true or false");
        if (Boolean.TRUE.equals(wanted)) {
            status[0] = 501;
            return error(NO_LAN_GUARD);
        }
        return settingsJson();
    }

    // --- HTTP ---------------------------------------------------------------------------------------------------

    private void accept(ServerSocket bound) {
        while (!stopped) {
            final Socket client;
            try {
                client = bound.accept();
            } catch (IOException error) {
                if (stopped || bound.isClosed()) return;
                continue;
            }
            synchronized (this) {
                if (stopped) { close(client); return; }
                openSockets.add(client);
            }
            try {
                handlers.execute(new Runnable() {
                    @Override public void run() {
                        try {
                            serve(client);
                        } finally {
                            synchronized (JobServer.this) { openSockets.remove(client); }
                            close(client);
                        }
                    }
                });
            } catch (RejectedExecutionException busy) {
                synchronized (this) { openSockets.remove(client); }
                close(client);
            }
        }
    }

    /**
     * The owner's live review (docs/OWNER_REVIEW.md section 2): one logcat line per request under the tag PbaDebug, written when the
     * answer has gone out, so the capture can set what the device answered (a 409, the sign-in's state) beside what the phone asked.
     * Off unless the system property debug.pba.debuglog is 1 (scripts/review-capture sets it for the run and clears it after); on the
     * workstation the Java property pba.debuglog or the environment variable PBA_DEBUGLOG=1 does the same (the line then goes to standard error). A line holds the method, the route with every 16-hex id cut to four
     * characters and no query, the status, the time and, from a reply that is a JSON object, its "state", "busy" and "code" when they are
     * short words ("code" is printed as err): never a body, an error sentence, a link, a code or the text a user pasted. PhoneLink carries the same helper for the phone's side.
     */
    private static final class Debug {
        private static volatile long checkedAt = Long.MIN_VALUE;
        private static volatile boolean enabled;
        private static final Pattern ID = Pattern.compile("[0-9a-f]{16}");
        private static final Pattern WORD = Pattern.compile("[a-z_]{1,24}");
        private static final ThreadLocal<String[]> CURRENT = new ThreadLocal<>(); // method, route, status, note, start (nanos)

        static boolean on() {
            long now = System.nanoTime();
            if (checkedAt != Long.MIN_VALUE && now - checkedAt < 1_000_000_000L) return enabled;
            boolean value = "1".equals(System.getProperty("pba.debuglog")) || "1".equals(System.getenv("PBA_DEBUGLOG"));
            if (!value) {
                try { // android.os.SystemProperties is not public API: reflection, and false wherever it is missing (the workstation, a refusal)
                    Object text = Class.forName("android.os.SystemProperties").getMethod("get", String.class, String.class).invoke(null, "debug.pba.debuglog", "");
                    value = "1".equals(text);
                } catch (ReflectiveOperationException | RuntimeException | LinkageError unavailable) {
                    value = false;
                }
            }
            enabled = value;
            checkedAt = now;
            return value;
        }

        static void line(String text) {
            try {
                Class.forName("android.util.Log").getMethod("i", String.class, String.class).invoke(null, "PbaDebug", text);
            } catch (ReflectiveOperationException | RuntimeException | LinkageError none) {
                System.err.println("PbaDebug " + String.format(java.util.Locale.ROOT, "%.3f", System.currentTimeMillis() / 1000.0) + " " + text); // stamped: standard error has no clock of its own
            }
        }

        static void begin() {
            if (on()) CURRENT.set(new String[] {null, null, null, "", Long.toString(System.nanoTime())});
        }

        static void request(String method, String path) {
            String[] now = CURRENT.get();
            if (now == null) return;
            Matcher match = ID.matcher(path.replaceAll("[^\\x21-\\x7e]", "?"));
            StringBuffer route = new StringBuffer();
            while (match.find()) match.appendReplacement(route, match.group().substring(0, 4) + "..");
            match.appendTail(route);
            now[0] = method;
            now[1] = route.length() > 80 ? route.substring(0, 80) : route.toString();
        }

        static void answer(int status, Object body) {
            String[] now = CURRENT.get();
            if (now == null) return;
            now[2] = Integer.toString(status);
            if (body instanceof Map) for (String key : new String[] {"state", "busy", "code"}) {
                Object value = ((Map<?, ?>) body).get(key);
                if (value instanceof String && WORD.matcher((String) value).matches()) now[3] += " " + (key.equals("code") ? "err" : key) + "=" + value; // "err": the review's redaction masks a bare code=
            }
        }

        static void end() {
            String[] now = CURRENT.get();
            CURRENT.remove();
            if (now == null) return;
            long millis = (System.nanoTime() - Long.parseLong(now[4])) / 1_000_000L;
            line("host " + (now[0] == null ? "?" : now[0]) + " " + (now[1] == null ? "?" : now[1]) + " -> " + (now[2] == null ? "no answer" : now[2]) + " " + millis + "ms" + now[3]);
        }
    }

    private void serve(Socket client) {
        // Every connection ends by a deadline, whatever the other side does; /files gets longer.
        ScheduledFuture<?>[] deadline;
        try {
            if (stopped) { close(client); return; }
            deadline = new ScheduledFuture<?>[] {watchdog.schedule(closer(client), requestSeconds, TimeUnit.SECONDS)};
        } catch (RejectedExecutionException shuttingDown) {
            close(client);
            return;
        }
        Debug.begin();
        try {
            client.setSoTimeout(30_000);
            InputStream in = new BufferedInputStream(client.getInputStream());
            OutputStream out = new BufferedOutputStream(client.getOutputStream(), 65536);
            handle(in, out, client, deadline);
            out.flush();
        } catch (Throwable ignored) { // the connection is closed below; nothing to tell the client
        } finally {
            Debug.end();
            deadline[0].cancel(false);
            close(client);
        }
    }

    private void handle(InputStream in, OutputStream out, Socket client, ScheduledFuture<?>[] deadline) throws IOException {
        String[] claimed = {null};
        try {
            handleRequest(in, out, client, deadline, claimed);
        } finally {
            if (claimed[0] != null) release(claimed[0]); // a request that made no job leaves no record of its key
        }
    }

    private void handleRequest(InputStream in, OutputStream out, Socket client, ScheduledFuture<?>[] deadline, String[] claimed) throws IOException {
        String head = readHead(in);
        if (head == null) { reply(out, 400, error("malformed request")); return; }
        String[] lines = head.split("\r\n");
        String[] requestLine = lines[0].split(" ");
        if (requestLine.length != 3 || !requestLine[2].startsWith("HTTP/1.")) { reply(out, 400, error("malformed request")); return; }
        String method = requestLine[0], path = requestLine[1].split("\\?", 2)[0];
        Debug.request(method, path);
        String rawQuery = requestLine[1].indexOf('?') < 0 ? "" : requestLine[1].substring(requestLine[1].indexOf('?') + 1);
        Map<String, String> headers = new HashMap<>();
        for (int i = 1; i < lines.length; i++) {
            int colon = lines[i].indexOf(':');
            if (colon <= 0) { reply(out, 400, error("malformed header")); return; }
            String name = lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT), value = lines[i].substring(colon + 1).trim();
            // A repeated header is ambiguous; for Authorization that makes the request unauthorized.
            headers.put(name, headers.containsKey(name) ? null : value);
        }
        if (!method.equals("GET") && !method.equals("POST")) { plain(out, 501, "not implemented\n"); return; }
        byte[] expected = token();
        if (expected == null) { reply(out, 503, error("the job server has no valid token")); return; }
        String authorization = headers.get("authorization");
        byte[] given = authorization != null && authorization.startsWith("Bearer ")
            ? authorization.substring(7).trim().getBytes(StandardCharsets.UTF_8) : new byte[0];
        if (!MessageDigest.isEqual(given, expected)) { reply(out, 401, error("unauthorized")); return; }
        if (path.equals("/v1/acp") || path.startsWith("/v1/acp/")) { handleAcp(in, out, client, deadline, method, path, rawQuery, headers); return; }

        // A job's key is reserved before its body is read, so a second request with it meanwhile is 409.
        boolean keyed = method.equals("POST") && path.equals("/v1/jobs") && headers.containsKey("idempotency-key");
        String key = keyed ? idempotencyKey(headers.get("idempotency-key")) : null;
        Idem known = key == null ? null : claim(key);
        if (key != null && known == null) claimed[0] = key;
        Map<?, ?> request = null;
        String hash = null;
        if (method.equals("POST")) {
            Object body;
            try {
                byte[] raw = readBody(in, headers);
                if (keyed) hash = sha256(raw);
                body = Json.parse(decode(raw));
            } catch (IllegalArgumentException error) {
                reply(out, 400, error(error.getMessage()));
                return;
            }
            request = body instanceof Map ? (Map<?, ?>) body : null;
        }
        if (keyed && key == null) {
            reply(out, 400, error("Idempotency-Key must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -"));
            return;
        }
        if (known != null) { replyKnown(out, known, hash); return; }
        int[] status = {200};
        Matcher match = JOB_PATH.matcher(path);
        Job job = null;
        if (match.matches()) synchronized (this) { job = jobs.get(match.group(1)); }
        Object reply;
        if (method.equals("GET") && path.equals("/v1/health")) reply = health();
        else if (method.equals("GET") && path.equals("/v1/settings")) reply = settingsJson();
        else if (method.equals("POST") && (path.equals("/v1/jobs") || path.equals("/v1/settings"))) {
            if (request == null) reply = bad("the body must be a JSON object");
            else reply = path.equals("/v1/jobs") ? submit(request, status, claimed[0], hash) : postSettings(request, status);
            if (reply instanceof Map && ((Map<?, ?>) reply).containsKey("error") && status[0] == 200) status[0] = 400;
        } else if (job != null && method.equals("GET") && match.group(2) == null) reply = jobStatus(job);
        else if (job != null && method.equals("POST") && "/cancel".equals(match.group(2))) reply = cancel(job);
        else if (job != null && method.equals("GET") && "/files".equals(match.group(2))) {
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(closer(client), FILES_SECONDS, TimeUnit.SECONDS);
            Debug.answer(200, null);
            out.write("HTTP/1.0 200 OK\r\nContent-Type: application/x-tar\r\nConnection: close\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            writeTar(job.work.toPath(), out);
            return;
        } else if (method.equals("POST") && LOGOUT_PATH.matcher(path).matches() && extend(deadline, client)
            && (reply = loginRoute(method, path, request, status)) != null) {
            if (reply instanceof Map && ((Map<?, ?>) reply).containsKey("error") && status[0] == 200) status[0] = 400;
        } else if ((reply = loginRoute(method, path, request, status)) != null) {
            if (reply instanceof Map && ((Map<?, ?>) reply).containsKey("error") && status[0] == 200) status[0] = 400;
        } else { status[0] = 404; reply = error("not found"); }
        reply(out, status[0], reply);
    }

    /** A sign-out may stop a task and seal the vault: its connection lives LONG_OPERATION_SECONDS, as the phone's and the listener's deadlines for it. Always true. */
    private boolean extend(java.util.concurrent.ScheduledFuture<?>[] deadline, java.net.Socket client) {
        deadline[0].cancel(false);
        deadline[0] = watchdog.schedule(closer(client), longOperationSeconds, TimeUnit.SECONDS);
        return true;
    }

    /** The sign-in routes of section 5.1; null when the path is none of them or this server has no Logins. */
    private Object loginRoute(String method, String path, Map<?, ?> request, int[] status) {
        Logins sign = logins;
        if (sign == null) return null;
        boolean get = method.equals("GET");
        if (path.equals("/v1/accounts")) return get ? sign.accounts() : null;
        Matcher out = LOGOUT_PATH.matcher(path);
        if (out.matches()) return get ? null : request == null ? bad("the body must be a JSON object") : sign.logout(out.group(1), request, status);
        if (path.equals("/v1/logins")) return get ? null : request == null ? bad("the body must be a JSON object") : sign.start(request, status);
        Matcher match = LOGIN_PATH.matcher(path);
        if (!match.matches()) return null;
        String id = match.group(1), what = match.group(2);
        if (what == null) return get ? sign.get(id, status) : null;
        if (get) return null;
        if (what.equals("/cancel")) return sign.cancel(id, status);
        return request == null ? bad("the body must be a JSON object") : sign.input(id, request, status);
    }

    /** The token, or null if it is missing, unreadable or blank. Never logged. */
    private byte[] token() {
        try {
            if (tokenFile.length() > 4096) return null;
            String token = new String(Files.readAllBytes(tokenFile.toPath()), StandardCharsets.UTF_8).trim();
            return token.isEmpty() ? null : token.getBytes(StandardCharsets.UTF_8);
        } catch (IOException unreadable) {
            return null;
        }
    }

    /** The request line and headers, without the blank line; null if malformed or over MAX_HEAD. */
    private static String readHead(InputStream in) throws IOException {
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        int matched = 0, b;
        while (matched < 4 && (b = in.read()) >= 0) {
            if (head.size() >= MAX_HEAD) return null;
            head.write(b);
            matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0;
        }
        if (matched < 4) return null;
        byte[] bytes = head.toByteArray();
        return new String(bytes, 0, bytes.length - 4, StandardCharsets.ISO_8859_1);
    }

    /** The raw body ("" when empty); IllegalArgumentException for anything this server refuses. */
    private static byte[] readBody(InputStream in, Map<String, String> headers) throws IOException {
        if (headers.containsKey("transfer-encoding")) throw new IllegalArgumentException("send the body with Content-Length");
        String declared = headers.containsKey("content-length") ? headers.get("content-length") : "0";
        if (declared == null || !declared.matches("[0-9]{1,10}") || Long.parseLong(declared) > MAX_BODY)
            throw new IllegalArgumentException("missing, repeated or too large Content-Length (limit 64 MiB)");
        byte[] body = new byte[Integer.parseInt(declared)];
        int read = 0, n;
        while (read < body.length && (n = in.read(body, read, body.length - read)) > 0) read += n;
        if (read < body.length) throw new IOException("body cut short");
        return body;
    }

    // --- ACP (docs/ACP.md) --------------------------------------------------------------------------------------

    static final int ACP_MAX_BODY = 8 << 20;

    private void handleAcp(InputStream in, OutputStream out, Socket client, ScheduledFuture<?>[] deadline, String method, String path,
                           String rawQuery, Map<String, String> headers) throws IOException {
        Acp backend = acp;
        if (backend == null) { reply(out, 503, acpError("ACP is not available on this backend", "acp_disabled")); return; }
        byte[] body = new byte[0];
        if (method.equals("POST")) {
            if (headers.containsKey("transfer-encoding")) { reply(out, 400, acpError("send the body with Content-Length", "bad_request")); return; }
            String declared = headers.containsKey("content-length") ? headers.get("content-length") : "0";
            if (declared == null || !declared.matches("[0-9]{1,10}")) { reply(out, 400, acpError("missing or repeated Content-Length", "bad_request")); return; }
            long length = Long.parseLong(declared);
            if (length > ACP_MAX_BODY) {
                // Read and drop what the client is sending (up to the server's own limit) so it can read this answer.
                if (length <= MAX_BODY) {
                    byte[] sink = new byte[65536];
                    for (long left = length; left > 0; ) { int n = in.read(sink, 0, (int) Math.min(left, sink.length)); if (n <= 0) break; left -= n; }
                }
                reply(out, 413, acpError("the body is over 8 MiB", "too_large"));
                return;
            }
            body = new byte[(int) length];
            int read = 0, n;
            while (read < body.length && (n = in.read(body, read, body.length - read)) > 0) read += n;
            if (read < body.length) throw new IOException("body cut short");
        }
        Map<String, String> query = new LinkedHashMap<>();
        try {
            if (!rawQuery.isEmpty()) for (String pair : rawQuery.split("&")) {
                if (pair.isEmpty()) continue;
                int equals = pair.indexOf('=');
                String name = decodeQuery(equals < 0 ? pair : pair.substring(0, equals));
                String value = equals < 0 ? "" : decodeQuery(pair.substring(equals + 1));
                query.put(name, value);
            }
        } catch (IllegalArgumentException badEscape) {
            if (FILE_ACP_PATH.matcher(path).matches()) reply(out, 404, acpError("not found", "not_found")); // the file route has one answer for every refusal
            else reply(out, 400, acpError("the query string is not valid", "bad_request"));
            return;
        }
        if (method.equals("POST") && LONG_ACP_PATH.matcher(path).matches()) { // an import or a fork may legitimately run for minutes: the connection outlives the usual deadline
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(closer(client), longOperationSeconds, TimeUnit.SECONDS);
        }
        AcpReply answer;
        try {
            answer = backend.handle(new AcpRequest(method, path, query, headers, body, testMode, peerGone(in, client)));
        } catch (RuntimeException broken) {
            System.err.println("acp: " + broken);
            reply(out, 500, acpError("internal error", "internal"));
            return;
        }
        if (answer.file != null) {
            try {
                final ScheduledFuture<?>[] timer = deadline;
                final Socket peer = client;
                timer[0].cancel(false);
                timer[0] = watchdog.schedule(closer(peer), fileStallSeconds, TimeUnit.SECONDS);
                OutputStream moving = new FilterOutputStream(out) { // a write that completes pushes the stall deadline out again (at most once a second)
                    private long armed = System.nanoTime();

                    @Override public void write(int b) throws IOException { out.write(b); rearm(); }

                    @Override public void write(byte[] buffer, int offset, int length) throws IOException { out.write(buffer, offset, length); rearm(); }

                    private void rearm() {
                        long now = System.nanoTime();
                        if (now - armed < 1_000_000_000L) return;
                        armed = now;
                        timer[0].cancel(false);
                        timer[0] = watchdog.schedule(closer(peer), fileStallSeconds, TimeUnit.SECONDS);
                    }
                };
                Debug.answer(200, null);
                out.write(("HTTP/1.0 200 OK\r\nContent-Type: application/octet-stream\r\nX-Content-Type-Options: nosniff\r\nContent-Length: " + answer.file.length()
                    + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                answer.file.copyTo(moving);
            } finally {
                answer.file.close();
            }
            return;
        }
        if (answer.tarRoot != null) {
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(closer(client), FILES_SECONDS, TimeUnit.SECONDS);
            Debug.answer(200, null);
            out.write("HTTP/1.0 200 OK\r\nContent-Type: application/x-tar\r\nConnection: close\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            writeTar(answer.tarRoot.toPath(), out);
            return;
        }
        Debug.answer(answer.status, null);
        byte[] data = answer.json.getBytes(StandardCharsets.UTF_8);
        StringBuilder head = new StringBuilder("HTTP/1.0 " + answer.status + " " + reason(answer.status) + "\r\nContent-Type: application/json\r\nContent-Length: " + data.length);
        if (answer.headers != null) for (Map.Entry<String, String> header : answer.headers.entrySet()) head.append("\r\n").append(header.getKey()).append(": ").append(header.getValue());
        out.write(head.append("\r\nConnection: close\r\n\r\n").toString().getBytes(StandardCharsets.US_ASCII));
        out.write(data);
    }

    /**
     * Whether the client has closed its side: the request has been read in full and the client sends nothing after it (HTTP/1.0, one request per connection), so a read that ends or
     * fails means it is gone, and one that times out means it is waiting for the answer (the phone door's {@code phoneGone}, one hop on: it closes this connection when the phone leaves).
     */
    private static java.util.function.BooleanSupplier peerGone(final InputStream in, final Socket client) {
        return new java.util.function.BooleanSupplier() {
            @Override public boolean getAsBoolean() {
                synchronized (client) {
                    try {
                        int before = client.getSoTimeout();
                        client.setSoTimeout(1);
                        try {
                            return in.read() < 0;
                        } finally {
                            client.setSoTimeout(before);
                        }
                    } catch (java.net.SocketTimeoutException waiting) {
                        return false;
                    } catch (IOException gone) {
                        return true;
                    }
                }
            }
        };
    }

    private static Map<String, Object> acpError(String text, String code) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("error", text);
        out.put("code", code);
        return out;
    }

    /** Strict UTF-8 text; IllegalArgumentException if the bytes are not UTF-8. */
    private static String decode(byte[] body) {
        try {
            return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(body)).toString();
        } catch (CharacterCodingException error) {
            throw new IllegalArgumentException("the body is not UTF-8");
        }
    }

    /**
     * One query name or value: "%XX" escapes and "+" as a space, read as strict UTF-8 (a name such as "报告 é.pdf" comes back as AcpUri.query wrote it).
     * IllegalArgumentException for a bad escape, bytes that are not UTF-8, or a lone surrogate.
     */
    static String decodeQuery(String text) {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream(text.length());
        for (int i = 0; i < text.length(); ) {
            char c = text.charAt(i);
            if (c == '%') {
                int high = i + 2 < text.length() ? hex(text.charAt(i + 1)) : -1, low = high < 0 ? -1 : hex(text.charAt(i + 2));
                if (high < 0 || low < 0) throw new IllegalArgumentException("bad escape");
                bytes.write(high * 16 + low);
                i += 3;
            } else if (c == '+') {
                bytes.write(' ');
                i++;
            } else {
                int point = text.codePointAt(i);
                if (point >= 0xD800 && point <= 0xDFFF) throw new IllegalArgumentException("lone surrogate");
                byte[] one = new String(Character.toChars(point)).getBytes(StandardCharsets.UTF_8);
                bytes.write(one, 0, one.length);
                i += Character.charCount(point);
            }
        }
        return decode(bytes.toByteArray());
    }

    private static int hex(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1; }

    private static void reply(OutputStream out, int status, Object body) throws IOException {
        Debug.answer(status, body);
        byte[] data = Json.write(body).getBytes(StandardCharsets.UTF_8);
        out.write(("HTTP/1.0 " + status + " " + reason(status) + "\r\nContent-Type: application/json\r\nContent-Length: "
            + data.length + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
        out.write(data);
    }

    private static void plain(OutputStream out, int status, String text) throws IOException {
        Debug.answer(status, null);
        byte[] data = text.getBytes(StandardCharsets.UTF_8);
        out.write(("HTTP/1.0 " + status + " " + reason(status) + "\r\nContent-Type: text/plain\r\nContent-Length: "
            + data.length + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
        out.write(data);
    }

    private static String reason(int status) {
        switch (status) {
            case 200: return "OK";
            case 201: return "Created";
            case 202: return "Accepted";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 404: return "Not Found";
            case 409: return "Conflict";
            case 413: return "Content Too Large";
            case 429: return "Too Many Requests";
            case 422: return "Unprocessable Content";
            case 500: return "Internal Server Error";
            case 501: return "Not Implemented";
            case 504: return "Gateway Timeout";
            default: return "Service Unavailable";
        }
    }

    private static Map<String, Object> error(String text) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("error", text);
        return out;
    }

    private static Map<String, Object> bad(String text) { return error(text); } // the caller's status stays 200 → 400

    // --- the work directory as tar ------------------------------------------------------------------------------

    /**
     * POSIX ustar, with a PAX record for names, link targets or sizes that do not fit. Links are stored as links and
     * never followed; files are opened without following links and copied at the size they had when opened (a file
     * that shrinks meanwhile is padded with zeros), so the archive stays well formed while the job writes. An entry
     * that disappears during the walk (a running job) is left out, as are sockets, devices and FIFOs. Any other entry
     * that cannot be read (a mode-000 file or directory) ends the stream without the two zero blocks, so the client
     * rejects the archive instead of taking an incomplete one (PR #16 review R1-1).
     */
    static void writeTar(final Path root, final OutputStream out) throws IOException {
        Files.walkFileTree(root, EnumSet.noneOf(FileVisitOption.class), Integer.MAX_VALUE, new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) throws IOException {
                String rel = relativeName(root, dir);
                tarHeader(out, rel.isEmpty() ? "./" : "./" + rel + "/", '5', mode(dir, 0755), 0, attrs, null);
                return FileVisitResult.CONTINUE;
            }

            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException {
                String name = "./" + relativeName(root, file);
                if (attrs.isSymbolicLink()) {
                    String target;
                    try { target = Files.readSymbolicLink(file).toString(); } catch (NoSuchFileException gone) { return FileVisitResult.CONTINUE; }
                    tarHeader(out, name, '2', 0777, 0, attrs, target);
                } else if (attrs.isRegularFile()) {
                    FileChannel opened;
                    try { opened = FileChannel.open(file, StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS); } catch (NoSuchFileException gone) { return FileVisitResult.CONTINUE; }
                    try (FileChannel channel = opened) {
                        long size = channel.size(), left = size;
                        tarHeader(out, name, '0', mode(file, 0644), size, attrs, null);
                        ByteBuffer buffer = ByteBuffer.allocate(65536);
                        while (left > 0) {
                            buffer.clear();
                            buffer.limit((int) Math.min(left, buffer.capacity()));
                            int n = channel.read(buffer);
                            if (n < 0) break;
                            out.write(buffer.array(), 0, n);
                            left -= n;
                        }
                        for (; left > 0; left -= Math.min(left, ZEROS.length)) out.write(ZEROS, 0, (int) Math.min(left, ZEROS.length));
                        pad(out, size);
                    }
                }
                return FileVisitResult.CONTINUE;
            }

            @Override public FileVisitResult visitFileFailed(Path file, IOException error) throws IOException {
                if (error instanceof NoSuchFileException) return FileVisitResult.CONTINUE;
                throw error;
            }
        });
        out.write(ZEROS, 0, 1024);
    }

    private static String relativeName(Path root, Path path) { return root.relativize(path).toString().replace(File.separatorChar, '/'); }

    private static int mode(Path path, int fallback) {
        try {
            int mode = 0;
            for (PosixFilePermission permission : Files.getPosixFilePermissions(path, LinkOption.NOFOLLOW_LINKS))
                mode |= 0400 >> permission.ordinal(); // OWNER_READ … OTHERS_EXECUTE, in that order
            return mode;
        } catch (IOException | UnsupportedOperationException unknown) {
            return fallback;
        }
    }

    private static void tarHeader(OutputStream out, String name, char type, int mode, long size, BasicFileAttributes attrs, String link) throws IOException {
        byte[] nameBytes = name.getBytes(StandardCharsets.UTF_8), linkBytes = link == null ? new byte[0] : link.getBytes(StandardCharsets.UTF_8);
        long mtime = Math.max(0, attrs.lastModifiedTime().to(TimeUnit.SECONDS));
        boolean large = size > 077777777777L;
        if (nameBytes.length > 100 || linkBytes.length > 100 || large) {
            ByteArrayOutputStream records = new ByteArrayOutputStream();
            if (nameBytes.length > 100) paxRecord(records, "path", nameBytes);
            if (linkBytes.length > 100) paxRecord(records, "linkpath", linkBytes);
            if (large) paxRecord(records, "size", Long.toString(size).getBytes(StandardCharsets.US_ASCII));
            out.write(ustar("././@PaxHeader".getBytes(StandardCharsets.US_ASCII), 'x', 0644, records.size(), mtime, new byte[0]));
            records.writeTo(out);
            pad(out, records.size());
        }
        out.write(ustar(nameBytes, type, mode, large ? 0 : size, mtime, linkBytes));
    }

    /** "<length> key=value\n", where length counts the whole record, its own digits included. */
    private static void paxRecord(ByteArrayOutputStream out, String key, byte[] value) {
        int body = key.length() + value.length + 3, length = body + 1;
        while (Integer.toString(length).length() + body != length) length = Integer.toString(length).length() + body;
        byte[] start = (length + " " + key + "=").getBytes(StandardCharsets.US_ASCII);
        out.write(start, 0, start.length);
        out.write(value, 0, value.length);
        out.write('\n');
    }

    private static byte[] ustar(byte[] name, char type, int mode, long size, long mtime, byte[] link) {
        byte[] header = new byte[512];
        System.arraycopy(name, 0, header, 0, Math.min(name.length, 100));
        octal(header, 100, 8, mode); octal(header, 108, 8, 0); octal(header, 116, 8, 0);
        octal(header, 124, 12, size); octal(header, 136, 12, mtime);
        header[156] = (byte) type;
        System.arraycopy(link, 0, header, 157, Math.min(link.length, 100));
        System.arraycopy("ustar\00000".getBytes(StandardCharsets.US_ASCII), 0, header, 257, 8);
        for (int i = 148; i < 156; i++) header[i] = ' ';
        int sum = 0;
        for (byte b : header) sum += b & 0xff;
        byte[] checksum = String.format(Locale.ROOT, "%06o\0 ", sum).getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(checksum, 0, header, 148, 8);
        return header;
    }

    private static void octal(byte[] header, int offset, int length, long value) {
        byte[] digits = String.format(Locale.ROOT, "%0" + (length - 1) + "o", value).getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(digits, 0, header, offset, length - 1);
    }

    private static void pad(OutputStream out, long size) throws IOException {
        int rest = (int) (size % 512);
        if (rest != 0) out.write(ZEROS, 0, 512 - rest);
    }

    // --- helpers ------------------------------------------------------------------------------------------------

    private static double now() { return System.currentTimeMillis() / 1000.0; }

    private String hex(int bytes) {
        byte[] value = new byte[bytes];
        random.nextBytes(value);
        StringBuilder out = new StringBuilder();
        for (byte b : value) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return out.toString();
    }

    /** Anonymous classes, not lambdas: android.jar has no LambdaMetafactory to compile them against. */
    private static Runnable closer(final Socket socket) {
        return new Runnable() { @Override public void run() { close(socket); } };
    }

    private static void close(Socket socket) {
        try { socket.close(); } catch (IOException ignored) { }
    }

    private static void deleteTree(Path path) {
        try {
            Files.walkFileTree(path, new SimpleFileVisitor<Path>() {
                @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws IOException { Files.delete(file); return FileVisitResult.CONTINUE; }
                @Override public FileVisitResult postVisitDirectory(Path dir, IOException error) throws IOException { Files.delete(dir); return FileVisitResult.CONTINUE; }
            });
        } catch (IOException ignored) { }
    }

    private static java.util.concurrent.ThreadFactory daemon(final String name) {
        return new java.util.concurrent.ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, name);
                thread.setDaemon(true);
                return thread;
            }
        };
    }
}
