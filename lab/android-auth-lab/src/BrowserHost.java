package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Rect;
import android.graphics.pdf.PdfDocument;
import android.net.Credentials;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import android.system.Os;
import android.util.Log;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebViewDatabase;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The agents' browser (D77, docs/BROWSER.md): one Android WebView that is never on screen, driven by the `pba-browser` command over a
 * Unix socket in the app's private files. The command is a small Python client (assets/pba-browser.py) that every harness reaches through
 * its ordinary shell; addTo() puts it on the PATH of a session's processes.
 *
 * Who may call: a process of this app's UID (the socket's peer credentials) that carries a session marker (ProcessSupervisor.MARKER in
 * /proc/&lt;pid&gt;/environ), so a call always belongs to one live agent session. A call from another session than the last one starts
 * with a fresh browser (cookies, storage, cache, HTTP auth and history cleared), and so does the first call after ten idle minutes.
 *
 * What a page may reach (BrowserRules): the session's own folder through a virtual https origin (`s<id>.pba.invalid`, served by our
 * interception; file access stays off), and public https. Loopback, private, link-local and carrier-grade-NAT addresses are refused
 * for the page, every subresource, redirect and service-worker fetch, after DNS resolution. http, file, content, intent and other
 * schemes are refused; downloads, pop-ups and permission requests are denied; there is no JavaScript bridge, and WebView debugging is
 * never switched on (a debuggable lab build has the debug socket anyway: measured, docs/BROWSER.md).
 *
 * One call at a time (four may wait); a load waits at most 30 s. Pictures are drawn into bitmaps of at most BrowserRules.MAX_BITMAP_PIXELS.
 * If the WebView's renderer dies, the browser is rebuilt; a read-only call (shot, text, pdf) with a target is tried once more, a click or
 * fill never is.
 *
 * A phone may also look at the page an agent has open and take it over (the live view, {@link #live}, docs/BROWSER.md "Live view and taking the page over"): while a phone holds the page,
 * every agent call waits at a gate (BrowserHold) before it takes the browser, and the phone's frames and inputs run on the main thread beside the worker, never through it.
 */
final class BrowserHost {
    static final String TAG = "PhoneAgentBrowser";
    static final String ENV_SOCKET = "PBA_BROWSER_SOCKET";
    static final String ENV_WAIT_SECONDS = "PBA_BROWSER_WAIT_SECONDS";
    static final String SOCKET = "browser.sock";
    static final String BIN = "pba-bin";
    static final String ASSET = "pba-browser.py";
    private static final int MAX_PDF_PAGES = 12;
    private static final long LOAD_MILLIS = 30_000, MAIN_MILLIS = 20_000, IDLE_MILLIS = 10 * 60_000L, SETTLE_MILLIS = 600;

    private static BrowserHost instance;

    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final File files;
    private final File socketFile;
    // Kept for the life of the process: the server socket only wraps bound's descriptor, and a collected LocalSocket closes it (seen:
    // the second accept failed with EBADF).
    private LocalSocket bound;
    private LocalServerSocket server;
    private final ThreadPoolExecutor worker = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<Runnable>(4));
    /** Every accepted agent connection from accept until its answer starts (guarded by itself): the keep-alive spaces go to all of them (see {@link Pending}). */
    private final Set<Pending> waiting = new LinkedHashSet<Pending>();
    /** Whether {@link #pingTick} is scheduled; guarded by {@link #waiting}. */
    private boolean pingScheduled;
    /** The keep-alive timer, a thread of its own: the WebView's worker can be busy (or wait at the gate) for as long as a phone holds the page. The thread goes when no connection waits. */
    private final ScheduledThreadPoolExecutor pinger = newPinger();

    // Main thread only.
    private WebView web;
    private int devW, devH;
    // Worker thread: the size of the last page load (a new size makes the next load run twice), and whether this WebView loaded before.
    private int loadW, loadH;
    private boolean loadedOnce;
    // Set on the worker, read by the interception threads.
    private volatile String session, previewHost;
    private volatile File previewRoot;
    /** The phone's page being drawn and the files it may read (only while a page for the phone is drawn, under {@link #busy}). */
    private volatile AcpPreview.Source viewSource;
    private volatile CountDownLatch finished;
    private volatile boolean navigated, rendererGone;
    private volatile String lastBlocked, loadError, deferred;
    /** For the wipe's log line only: whether the wipe page of the origin being wiped started and finished loading (set on the main thread, reset before each wipe load). */
    private volatile boolean wipeStarted, wipeFinished;
    /** SHA-256 of the task file last opened as the page (null for a web address). */
    private volatile String pageSha;
    private int snapshotEpoch;
    /** The live view's shared state (see "the phone's live view" below). */
    private static final AtomicLong version = new AtomicLong(System.currentTimeMillis());
    /** The gate a phone's hold puts before every agent call. */
    private final BrowserHold hold = new BrowserHold(BrowserHold.REAL, AcpBrowserLive.LEASE_MILLIS, AcpBrowserLive.HOLD_MAX_MILLIS, new BrowserHold.Listener() {
        @Override public void released(String sessionId, String client, String name, String why) { onReleased(sessionId, client, why); }
    });
    /** Releases the gate reported while the reporting thread held {@link #busy}, for {@link #liveInput} to tell the broker once it has let go: the broker's listener takes the session's monitor, and nothing that holds the browser's lock may wait for that. Only touched under busy. */
    private final List<String[]> deferredReleases = new ArrayList<String[]>();
    /** A page has started in the current web view (set on the main thread; cleared when the view goes). */
    private volatile boolean pageOpen;
    /** The page's address and title for the state without drawing the WebView, as one immutable value tagged with the session that owns the page (BrowserRules.PageMeta: only the owner is ever told it). Written on the main thread only. */
    private volatile BrowserRules.PageMeta page = BrowserRules.PageMeta.NONE;

    /** Main thread: the address and title of the page the current session has open. */
    private void setPage(String url, String title) { page = new BrowserRules.PageMeta(session, url, title); }

    /** Main thread: the page's title changed; its address and owner stay. */
    private void setPageTitle(String title) { page = page.withTitle(title); }

    /** Main thread: no page is open. */
    private void clearPage() { page = BrowserRules.PageMeta.NONE; }
    /** The session whose agent call is running (under {@link #busy}), for the state line. */
    private volatile String runningCaller;
    /** How the last live input was delivered, e.g. "tap native": never the text. */
    private volatile String lastInputPath = "";
    // Main thread only: the live picture's buffers (let go after a while without a frame) and the start of the last touch.
    private Bitmap liveSmall;
    private int[] liveRow;
    private long touchDown;
    /** One frame at a time: the buffers above are shared, and the picture is compressed outside the main thread. */
    private final java.util.concurrent.locks.ReentrantLock liveLock = new java.util.concurrent.locks.ReentrantLock();
    // Under liveLock: the last frame's details and the pixels of the last JPEG.
    private long lastSignature, jpegPixels;
    private volatile byte[] lastJpeg;
    private final Map<String, Boolean> hostVerdicts = new ConcurrentHashMap<String, Boolean>();
    /** Counts the clears of {@link #hostVerdicts} (each new session, each reset); guarded by hostVerdicts. A lookup publishes its verdict only into the generation that asked, so a late one never lands in the next session's. */
    private long verdictEpoch;
    private final Runnable idleReset = new Runnable() {
        @Override public void run() {
            final Runnable self = this;
            try {
                worker.execute(new Runnable() {
                    @Override public void run() {
                        if (System.currentTimeMillis() - lastActivity < IDLE_MILLIS - 1000) return; // a newer call came after this timer
                        // A page a phone holds is not idle: the gate says so, and the hold's end starts the idle time again (onReleased).
                        BrowserHold.Waiter turn = hold.enter(IDLE_CALLER);
                        try {
                            if (hold.poll(turn) != BrowserHold.Turn.FREE) { main.postDelayed(self, IDLE_MILLIS); return; }
                            busy.lock();
                            try { resetFully(); session = null; } finally { busy.unlock(); }
                        } finally {
                            hold.leave(turn);
                        }
                    }
                });
            } catch (RejectedExecutionException busy) { main.postDelayed(this, 60_000); }
        }
    };
    // The origins to wipe are in `inventory` (below).
    private volatile boolean wiping;
    /** Held for the whole of a call and of a reset: endSession waits on it, so a session's page is gone before the session is reported over. */
    private final java.util.concurrent.locks.ReentrantLock busy = new java.util.concurrent.locks.ReentrantLock();
    /**
     * Why the browser is closed (fail closed: nothing is served from a browser whose last cleanup is unconfirmed). NONE: open. CLEANUP: a cleanup ran out of time or failed; the next agent call tries it again
     * ({@link #retryCleanup}), a phone's call never does. INVENTORY: the list of origins to wipe cannot be trusted (unreadable, or an origin could not be recorded): closed until the app restarts.
     */
    private enum Taint { NONE, CLEANUP, INVENTORY }
    private volatile Taint taint = Taint.NONE;
    private final Object taintLock = new Object();

    private boolean tainted() { return taint != Taint.NONE; }

    /** A reason never weakens a stronger one: INVENTORY stays over CLEANUP. */
    private void taint(Taint reason) {
        synchronized (taintLock) { if (reason.ordinal() > taint.ordinal()) taint = reason; }
    }

    private void untaintCleanup() {
        synchronized (taintLock) { if (taint == Taint.CLEANUP) taint = Taint.NONE; }
    }

    private String closedMessage() {
        return taint == Taint.CLEANUP ? "The browser could not be cleared after an earlier task and is closed until the next agent call clears it."
            : "The browser could not be cleared after an earlier task and is closed until the app restarts.";
    }

    /** The time an agent's call has to try a failed cleanup again, before it serves anything. */
    private static final long RETRY_CLEANUP_MILLIS = 30_000;
    /** {@link System#nanoTime} by which the phone's call being drawn must end (0: no limit, an agent's call): a page load never waits past it. Set and cleared under {@link #busy}. */
    private volatile long deadline;
    /** Whether the phone that asked for the page being drawn has gone (its Cancel closed the connection): checked before each step of the draw. Set after the reset that comes before the draw, cleared with {@link #deadline}; under {@link #busy}. */
    private volatile java.util.function.BooleanSupplier wanted;
    /** The wipe before a draw starts only with at least this much of the draw's time left: {@link #CLEANUP_MILLIS} when there are origins to wipe, this when there are none (one main-thread job). */
    private static final long PRE_RESET_MIN_MILLIS = 1_500;
    private volatile long lastActivity;
    static final String WIPE_PATH = "/__pba_wipe__";
    private static final String WIPE_HTML = "<!doctype html><script>Promise.all([(self.caches ? caches.keys().then(function (k) {"
        + " return Promise.all(k.map(function (n) { return caches.delete(n); })); }) : 0), (navigator.serviceWorker ? navigator.serviceWorker"
        + ".getRegistrations().then(function (r) { return Promise.all(r.map(function (x) { return x.unregister(); })); }) : 0)])"
        + ".then(function () { return self.caches ? caches.keys() : []; }).then(function (k) { document.title = k.length ? 'failed' : 'wiped'; },"
        + " function () { document.title = 'failed'; });</script>";

    private BrowserHost(Context context) {
        this.context = context.getApplicationContext();
        files = this.context.getFilesDir();
        socketFile = new File(files, SOCKET);
        // Origins an earlier process showed and did not wipe (it was killed): wiped before the first call (handle resets first). Every origin
        // in the file is kept, even past the cap; a file that cannot be read as origins closes the browser (tainted), never a partial list.
        inventory = new OriginInventory(new File(files, "browser-origins.txt"), new OriginInventory.Writer() {
            @Override public void write(File file, byte[] bytes) throws Exception { writeWhole(file, bytes, 0600); }
        });
        if (inventory.unreadable()) {
            Log.w(TAG, "origin inventory: unreadable; the browser stays closed");
            taint = Taint.INVENTORY;
        }
    }

    /** Origins this browser's pages touched since the last confirmed wipe (for wiping their Cache Storage), on disk: it must survive the process, a killed app wipes them at the next start. */
    private final OriginInventory inventory;

    /** Starts the host once per process; returns the socket's path. */
    static synchronized File start(Context context) throws IOException {
        if (instance == null) {
            BrowserHost host = new BrowserHost(context);
            host.listen();
            instance = host;
        }
        return instance.socketFile;
    }

    /**
     * Puts `pba-browser` first on a session's PATH and names the socket. Writes files/pba-bin/pba-browser (a shell script that runs the
     * toolset's Python on files/pba-bin/pba_browser.py) every time, so an agent cannot leave a changed copy for the next session. A
     * failure only logs: a session without the browser still runs.
     */
    /** Live sessions (ProcessSupervisor.MARKER value) and the canonical work folder each may preview; registered by addTo, ended by endSession. */
    private static final Map<String, File> LIVE = new ConcurrentHashMap<String, File>();

    /** The session has ended: its calls are refused from now on, and if its page is open the browser is closed and wiped (D77 review). */
    static void endSession(String sessionId) {
        if (sessionId == null) return;
        synchronized (LIVE) { if (LIVE.remove(sessionId) == null) return; }
        BrowserHost host;
        synchronized (BrowserHost.class) { host = instance; }
        // A phone's hold on this session goes now and this session's calls waiting at the gate are answered, before anything waits for the browser's lock below.
        if (host != null) host.hold.ended(sessionId);
        if (host != null && sessionId.equals(host.session)) {
            // Waits for a call of this session still running (it writes nothing now: stillLive), then closes and wipes the page, before
            // the caller reports the session over. Not on the main thread (the wipe needs it).
            try {
                if (host.busy.tryLock(120, TimeUnit.SECONDS)) {
                    try { if (sessionId.equals(host.session)) { host.resetFully(); host.session = null; } } finally { host.busy.unlock(); }
                } else {
                    Log.w(TAG, "endSession: a call did not finish in 120 s; the page is destroyed and the browser closed for every session");
                    host.taint(Taint.CLEANUP);
                    host.destroyNow();
                }
            } catch (InterruptedException stop) {
                host.taint(Taint.CLEANUP);
                host.destroyNow();
                Thread.currentThread().interrupt();
            }
        }
    }

    /** {@code harness} is the session's harness name (null when none): the one that needs a shorter wait limit gets it in its environment. */
    static void addTo(Context context, Map<String, String> env, File work, String harness) {
        try {
            String marker = env.get(com.vokativ.phoneagent.lab.ProcessSupervisor.MARKER);
            if (marker == null || work == null) throw new IOException("no session marker or work folder");
            LIVE.put(marker, work.getCanonicalFile());
            File socket = start(context);
            File files = context.getFilesDir();
            File bin = new File(files, BIN);
            if (!bin.isDirectory() && !bin.mkdirs()) throw new IOException("cannot make " + bin);
            Os.chmod(bin.getPath(), 0700);
            File script = new File(bin, "pba_browser.py");
            writeWhole(script, readAsset(context, ASSET), 0600);
            File python = new File(files, "usr/bin/python3");
            String launcher = "#!/system/bin/sh\n# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\n"
                + "exec " + python.getAbsolutePath() + " -I " + script.getAbsolutePath() + " \"$@\"\n";
            writeWhole(new File(bin, "pba-browser"), launcher.getBytes(StandardCharsets.UTF_8), 0700);
            String path = env.get("PATH");
            env.put("PATH", bin.getAbsolutePath() + (path == null || path.isEmpty() ? "" : ":" + path));
            env.put(ENV_SOCKET, socket.getAbsolutePath());
            // Codex's shell tool hands control back to the model after about 10 s while a command keeps running in the background; the model then
            // ended its turn with pba-browser still waiting for a held page (tablet, 8 December 2026). With an 8 s limit the call finishes (exit 75,
            // "run the same command again") inside that yield. The other harnesses keep the client's 100 s default.
            if ("codex".equals(harness)) env.put(ENV_WAIT_SECONDS, "8");
        } catch (Exception error) {
            Log.w(TAG, "browser not offered to this session: " + error);
        }
    }

    private static byte[] readAsset(Context context, String name) throws IOException {
        InputStream in = context.getAssets().open(name);
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int n;
            while ((n = in.read(buffer)) > 0) out.write(buffer, 0, n);
            return out.toByteArray();
        } finally {
            in.close();
        }
    }

    private static void writeWhole(File file, byte[] bytes, int mode) throws Exception {
        File temp = new File(file.getPath() + ".tmp");
        temp.delete();
        FileOutputStream out = new FileOutputStream(temp);
        try { out.write(bytes); out.getFD().sync(); } finally { out.close(); }
        Os.chmod(temp.getPath(), mode);
        if (!temp.renameTo(file)) throw new IOException("cannot write " + file);
    }

    // ---------------------------------------------------------------------------------------------------------------- the socket

    private void listen() throws IOException {
        WebView.enableSlowWholeDocumentDraw(); // before the first WebView of the process: draw the whole page, not only the visible part
        socketFile.delete();
        bound = new LocalSocket(LocalSocket.SOCKET_STREAM);
        bound.bind(new LocalSocketAddress(socketFile.getPath(), LocalSocketAddress.Namespace.FILESYSTEM));
        try { Os.chmod(socketFile.getPath(), 0600); } catch (Exception error) { Log.w(TAG, "chmod socket: " + error); }
        server = new LocalServerSocket(bound.getFileDescriptor());
        Thread accept = new Thread(new Runnable() {
            @Override public void run() {
                while (true) {
                    final LocalSocket client;
                    try {
                        client = server.accept();
                    } catch (IOException error) {
                        Log.w(TAG, "accept: " + error);
                        synchronized (BrowserHost.class) { if (instance == BrowserHost.this) instance = null; } // the next session listens again
                        return;
                    }
                    final Pending conn = new Pending(client);
                    track(conn);
                    try {
                        worker.execute(new Runnable() { @Override public void run() { serve(conn); } });
                    } catch (RejectedExecutionException busy) {
                        reply(conn, error("The browser is busy with other calls. Try again in a minute."));
                    }
                }
            }
        }, "pba-browser-accept");
        accept.setDaemon(true);
        accept.start();
        Log.i(TAG, "listening on " + socketFile);
    }

    private void serve(Pending conn) {
        LocalSocket client = conn.client;
        JSONObject answer;
        try {
            client.setSoTimeout(30_000); // a client that never finishes its line cannot hold the browser
            Credentials peer = client.getPeerCredentials();
            if (peer.getUid() != Process.myUid()) { drop(conn); return; }
            String caller = sessionOf(peer.getPid());
            if (caller == null) answer = error("pba-browser works only inside an agent's task.");
            else if (!LIVE.containsKey(caller)) answer = error("This task has ended; pba-browser is closed for it.");
            else if (taint == Taint.INVENTORY) answer = error(closedMessage()); // a failed cleanup is tried again by this call (handle)
            else {
                JSONObject request = new JSONObject(readLine(client.getInputStream(), System.nanoTime() + 30_000_000_000L));
                answer = admitted(conn, caller, request);
                if (answer == null) { // the caller went while it waited for a hold to end: nothing to answer
                    drop(conn);
                    return;
                }
            }
        } catch (Throwable failure) {
            Log.w(TAG, "call failed", failure);
            answer = error("The browser failed: " + failure.getClass().getSimpleName() + ": " + failure.getMessage());
        }
        reply(conn, answer);
        afterCall();
    }

    /** A connection that gets no answer (its caller went away, or it is not this app's): no more keep-alive spaces, and closed. */
    private void drop(Pending conn) {
        untrack(conn);
        try { conn.client.close(); } catch (IOException ignored) { }
    }

    /** The end of every call, input and release: the page stays open IDLE_MILLIS from now. */
    private void afterCall() {
        lastActivity = System.currentTimeMillis();
        main.removeCallbacks(idleReset);
        main.postDelayed(idleReset, IDLE_MILLIS);
    }

    /**
     * One agent call, its request read: waits while a phone holds the page, then takes the browser and runs the call. The keep-alive spaces a waiting caller needs are {@link #pingTick}'s (every accepted connection gets them, this one and the
     * ones queued behind it alike); the wait here is cut into KEEPALIVE_MILLIS slices only to notice that the caller went away. Null when it did. With nobody holding the page this is one look at the gate.
     */
    private JSONObject admitted(Pending conn, String caller, JSONObject request) throws Exception {
        BrowserHold.Waiter waiter = hold.enter(caller);
        try {
            BrowserHold.Turn turn = hold.poll(waiter);
            boolean waited = turn == BrowserHold.Turn.WAIT;
            if (waited && conn != null) conn.ping(); // a call that starts waiting gets its first space now, not on the next tick: the client counts its wait limit from it
            while (turn == BrowserHold.Turn.WAIT) {
                if (conn != null && conn.gone()) return null;
                turn = hold.awaitTurn(waiter, KEEPALIVE_MILLIS);
            }
            if (turn == BrowserHold.Turn.ENDED || !LIVE.containsKey(caller)) return error("This task ended while the call waited; the browser was closed.");
            busy.lock();
            try {
                if (!LIVE.containsKey(caller)) return error("This task ended while the call waited; the browser was closed.");
                // Admission, the last look before the command runs: a connection that ever got a space is sent one TAB now ("started": its client stops counting its wait limit and cannot report "Nothing was done" any more).
                // The client may have given up (exit 75) before, Codex's limit is 8 s and the tick 20 s: the write to its closed socket fails at once and then nothing runs. A call that never waited gets nothing new.
                if (conn != null && !conn.admit()) return null;
                runningCaller = caller;
                return handle(caller, request);
            } finally {
                runningCaller = null;
                busy.unlock();
                version.incrementAndGet(); // the end of an agent call: the page may look different
            }
        } finally {
            hold.leave(waiter);
        }
    }

    /**
     * An accepted agent connection, from accept until its answer starts, whether it is queued behind the worker or waits at the gate. While a phone holds the page (or a hold is being taken) {@link #pingTick} writes it a space every
     * KEEPALIVE_MILLIS: pba-browser reads to the newline and JSON ignores whitespace, so its 150 s read timeout never fires on a call that waits. At {@link #admit}, right before the command runs, a connection that was ever spaced gets one TAB
     * ("started": the client stops counting its wait limit) and then nothing but the answer: the tick skips a running call. {@link #finish} is the last word before the answer: nothing is written after it but the answer.
     */
    private static final class Pending {
        final LocalSocket client;
        private boolean finished, dead, spaced, running; // guarded by this

        Pending(LocalSocket client) { this.client = client; }

        /** One space. False when the connection takes no more: it is answered or closed, or its peer went away (then {@link #gone}). A running call is skipped (true, nothing written). The write holds the lock, so {@link #finish} waits for it and no space lands inside the answer. */
        synchronized boolean ping() {
            if (finished) return false;
            if (running) return true;
            try {
                OutputStream out = client.getOutputStream();
                out.write(' ');
                out.flush();
                spaced = true;
                return true;
            } catch (IOException gone) {
                dead = true;
                return false;
            }
        }

        /** The call is admitted, its command about to run. A connection that was ever spaced is written one TAB: when that fails its client is gone (it gave up, exit 75) and nothing may run, so false. From here on {@link #ping} writes nothing. */
        synchronized boolean admit() {
            if (finished || dead) return false;
            running = true;
            if (!spaced) return true;
            try {
                OutputStream out = client.getOutputStream();
                out.write('\t');
                out.flush();
                return true;
            } catch (IOException gone) {
                dead = true;
                return false;
            }
        }

        synchronized void finish() { finished = true; }

        /** Whether a space or the TAB could not be written: the caller is no longer there. */
        synchronized boolean gone() { return dead; }
    }

    private void track(Pending conn) {
        synchronized (waiting) {
            waiting.add(conn);
            if (!pingScheduled) {
                pingScheduled = true;
                pinger.schedule(pingTick, KEEPALIVE_MILLIS, TimeUnit.MILLISECONDS);
            }
        }
    }

    /** Before the connection's answer (or its close): when this returns no space is written to it any more, and it is no longer pinged. */
    private void untrack(Pending conn) {
        conn.finish();
        synchronized (waiting) { waiting.remove(conn); }
    }

    /** Every KEEPALIVE_MILLIS while a connection is accepted and unanswered: with a phone holding the page (or taking it), a space to each of them that is not running yet (an admitted call is never written to again before its answer); a connection whose write fails is dropped from the set. Schedules itself again while any is left. */
    private final Runnable pingTick = new Runnable() {
        @Override public void run() {
            try {
                List<Pending> all;
                synchronized (waiting) { all = new ArrayList<Pending>(waiting); }
                if (!all.isEmpty() && hold.active()) {
                    for (Pending conn : all) {
                        if (!conn.ping()) synchronized (waiting) { waiting.remove(conn); }
                    }
                }
            } catch (RuntimeException error) {
                Log.w(TAG, "keep-alive: " + error);
            }
            synchronized (waiting) {
                if (waiting.isEmpty()) pingScheduled = false;
                else pinger.schedule(this, KEEPALIVE_MILLIS, TimeUnit.MILLISECONDS);
            }
        }
    };

    private static ScheduledThreadPoolExecutor newPinger() {
        ScheduledThreadPoolExecutor pool = new ScheduledThreadPoolExecutor(1, new ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, "pba-browser-keepalive");
                thread.setDaemon(true);
                return thread;
            }
        });
        pool.setKeepAliveTime(5, TimeUnit.SECONDS);
        pool.allowCoreThreadTimeOut(true); // no thread exists while no connection waits
        return pool;
    }

    /** Opens the lab fixture as an agent's page, without starting a shell or using the browser socket. */
    static JSONObject openLabPage(Context context, String caller, File work, String page) throws Exception {
        start(context);
        BrowserHost host;
        synchronized (BrowserHost.class) { host = instance; }
        if (host == null) throw new IOException("The browser is not running.");
        if (LIVE.putIfAbsent(caller, work.getCanonicalFile()) != null) throw new IOException("The browser session is already registered.");
        boolean opened = false;
        try {
            JSONObject answer = host.admitted(null, caller, new JSONObject().put("cmd", "text").put("target", page).put("cwd", work.getPath()));
            host.afterCall();
            opened = answer.optBoolean("ok");
            return answer;
        } finally {
            if (!opened) endSession(caller);
        }
    }

    /** Lab only (debuggable build, adb): marks the browser closed the way a failed cleanup or an unreliable origin list would, so browser_test.py can check the retry. */
    static void labTaint(Context context, String kind) throws IOException {
        if ((context.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) == 0) throw new IOException("The test taint needs a debuggable build");
        BrowserHost host;
        synchronized (BrowserHost.class) { host = instance; }
        if (host == null) throw new IOException("The browser is not running.");
        if ("cleanup".equals(kind)) {
            // An origin the wipe has to confirm (its wipe page is served by the host itself, no network), then the failure.
            if (!host.inventory.admit("https://taint-lab.invalid", new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return false; } }, new boolean[1])) throw new IOException("The origin was not recorded.");
            host.taint(Taint.CLEANUP);
        } else if ("inventory".equals(kind)) {
            host.taint(Taint.INVENTORY);
        } else if ("clear".equals(kind)) {
            synchronized (host.taintLock) { host.taint = Taint.NONE; }
        } else {
            throw new IOException("unknown taint " + kind);
        }
    }

    /** The connection's answer, its last bytes: {@link #untrack} comes first, so no keep-alive space is written inside it. */
    private void reply(Pending conn, JSONObject answer) {
        untrack(conn);
        LocalSocket client = conn.client;
        try {
            OutputStream out = client.getOutputStream();
            out.write((answer.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            out.flush();
        } catch (IOException gone) {
            Log.w(TAG, "reply: " + gone);
        } finally {
            try { client.close(); } catch (IOException ignored) { }
        }
    }

    /** One request line, read before the deadline (System.nanoTime) or not at all. */
    private static String readLine(InputStream in, long deadline) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int c;
        while ((c = in.read()) >= 0 && c != '\n') {
            if (System.nanoTime() > deadline) throw new IOException("request not complete within 30 s");
            if (line.size() >= BrowserRules.MAX_REQUEST) throw new IOException("request too long");
            line.write(c);
        }
        return line.toString("UTF-8");
    }

    /** The session marker of a process of this UID, or null. */
    static String sessionOf(int pid) {
        byte[] environ;
        try {
            FileInputStream in = new FileInputStream("/proc/" + pid + "/environ");
            try {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int n;
                while ((n = in.read(buffer)) > 0 && out.size() < 1 << 20) out.write(buffer, 0, n);
                environ = out.toByteArray();
            } finally {
                in.close();
            }
        } catch (IOException unreadable) {
            return null;
        }
        String prefix = com.vokativ.phoneagent.lab.ProcessSupervisor.MARKER + "=";
        for (String entry : new String(environ, StandardCharsets.UTF_8).split("\0")) {
            if (entry.startsWith(prefix) && entry.length() > prefix.length()) return entry.substring(prefix.length());
        }
        return null;
    }

    private static JSONObject error(String message) {
        try { return new JSONObject().put("ok", false).put("error", message); } catch (Exception impossible) { return new JSONObject(); }
    }

    // ---------------------------------------------------------------------------------------------------------------- the commands

    /** A plain sentence for the agent. */
    static final class Refusal extends Exception {
        Refusal(String message) { super(message); }
    }

    private JSONObject handle(String caller, JSONObject request) throws Exception {
        String cmd = request.optString("cmd");
        boolean readOnly = cmd.equals("shot") || cmd.equals("text") || cmd.equals("pdf");
        if (deadline == 0 && taint == Taint.CLEANUP) retryCleanup(); // an agent's call only: a phone's call has a deadline and never retries
        if (!caller.equals(session)) {
            resetFully();
            session = caller;
            previewHost = BrowserRules.previewHost(caller);
            previewRoot = null;
            clearVerdicts();
        }
        // Checked after the reset: a wipe that could not be confirmed must not let this call use the old profile (critical fix check).
        if (tainted()) return error(closedMessage());
        for (int attempt = 0; ; attempt++) {
            rendererGone = false;
            try {
                JSONObject answer = run(cmd, request);
                return answer.put("ok", true);
            } catch (Refusal refusal) {
                return error(refusal.getMessage());
            } catch (RendererGoneException gone) {
                resetOnMain();
                if (!readOnly || attempt > 0 || request.optString("target").isEmpty()) {
                    return error("The page crashed the browser and was closed. Open it again" + (readOnly ? "." : "; the last click or fill may or may not have happened."));
                }
            }
        }
    }

    static final class RendererGoneException extends Exception { }

    private JSONObject run(String cmd, JSONObject request) throws Exception {
        // A navigation the page started by itself (a script, a timer, a form after fill) to a host not yet checked was stopped and is
        // waiting: every action handles it first, so it is never silently dropped.
        if (deferred != null && request.optString("target").isEmpty()) { followDeferred(0); settle(); }
        switch (cmd) {
            case "shot": return shot(request);
            case "text": return text(request);
            case "pdf": return pdf(request);
            case "snapshot": return snapshot(request);
            case "click": return click(request);
            case "fill": return fill(request);
            default: throw new Refusal("Unknown command " + cmd + ". Use shot, text, pdf, snapshot, click or fill.");
        }
    }

    private JSONObject shot(JSONObject request) throws Exception {
        JSONObject answer = open(request);
        File out = output(request, ".png");
        boolean full = request.optBoolean("full");
        int pageDev = full ? pageDevHeight() : devH;
        int cssW = Math.round(devW / density());
        int outW = BrowserRules.outputWidth(cssW);
        // Only a full page is cut into tiles: the visible part is one picture (two, the second nearly empty, puzzled the canary agent).
        List<int[]> tiles = full || (long) devW * devH > BrowserRules.MAX_BITMAP_PIXELS ? BrowserRules.tiles(pageDev, devW, outW)
            : Collections.singletonList(new int[] {0, devH});
        // The view keeps its viewport size: making it as tall as the page would change a layout built on viewport units (critical
        // P1); with slow whole-document drawing the page below the viewport is drawn all the same.
        try {
            if (full) visualState();
            JSONArray written = new JSONArray(), shots = new JSONArray();
            for (int i = 0; i < tiles.size(); i++) {
                int[] tile = tiles.get(i);
                Bitmap bitmap = draw(tile[0], tile[1]);
                if (i == 0 && blank(bitmap)) { // a first draw right after a cold start can come out white (docs/BROWSER.md)
                    bitmap.recycle();
                    Thread.sleep(800);
                    visualState();
                    bitmap = draw(tile[0], tile[1]);
                }
                File file = tiles.size() == 1 ? out : numbered(out, i + 1);
                if (java.nio.file.Files.isSymbolicLink(file.toPath())) throw new Refusal("Cannot write " + file + ": it is a symbolic link.");
                stillLive();
                String sha = writePng(bitmap, outW, file);
                written.put(file.getAbsolutePath());
                shots.put(new JSONObject().put("file", file.getAbsolutePath()).put("sha256", sha));
            }
            recordShot(shots);
            answer.put("files", written).put("width_px", outW).put("css_width", cssW);
            if (full) answer.put("page_css_height", Math.round(pageDev / density())).put("truncated", capped || BrowserRules.truncated(pageDev, tiles));
            return answer;
        } finally {
            if (full) layout(devW, devH); // unchanged size; kept as the restore point if a step changed it
        }
    }

    private JSONObject text(JSONObject request) throws Exception {
        JSONObject answer = open(request);
        String text = eval("document.body ? document.body.innerText : ''");
        boolean cut = text.length() > BrowserRules.MAX_TEXT;
        return answer.put("text", cut ? text.substring(0, BrowserRules.MAX_TEXT) : text).put("truncated", cut);
    }

    /** A PDF of the whole page as drawn (pictures of A4-shaped slices: the text is not selectable). */
    private JSONObject pdf(JSONObject request) throws Exception {
        JSONObject answer = open(request);
        File out = output(request, ".pdf");
        int pageDev = pageDevHeight();
        int sliceDev = Math.round(devW * 842f / 595f);
        if ((long) devW * sliceDev > BrowserRules.MAX_BITMAP_PIXELS) throw new Refusal("The page is too wide for a PDF; use a smaller --width.");
        PdfDocument document = new PdfDocument();
        int pages = 0;
        try {
            visualState();
            for (int top = 0; top < pageDev && pages < MAX_PDF_PAGES; top += sliceDev) {
                int height = Math.min(sliceDev, pageDev - top);
                Bitmap bitmap = draw(top, height);
                PdfDocument.Page page = document.startPage(new PdfDocument.PageInfo.Builder(595, 842, ++pages).create());
                float scale = 595f / devW;
                // A copy at 1190 px wide (twice the page's points) is what the document records, not the device-sized bitmap.
                Bitmap small = Bitmap.createScaledBitmap(bitmap, 1190, Math.max(1, Math.round(height * 1190f / devW)), true);
                page.getCanvas().drawBitmap(small, null, new Rect(0, 0, 595, Math.round(height * scale)), null);
                document.finishPage(page);
                if (small != bitmap) small.recycle();
                bitmap.recycle();
            }
            final PdfDocument doc = document;
            writeOutput(out, new Writer() { @Override public void write(OutputStream stream) throws IOException { doc.writeTo(stream); } });
        } finally {
            document.close();
            layout(devW, devH);
        }
        return answer.put("files", new JSONArray().put(out.getAbsolutePath())).put("pages", pages)
            .put("truncated", capped || (long) pages * sliceDev < pageDev);
    }

    private static final String SNAPSHOT_JS = "(function(epoch){"
        + "document.querySelectorAll('[data-pba-h]').forEach(function(e){e.removeAttribute('data-pba-h');});"
        + "var sel='a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[contenteditable=true],[onclick]';"
        + "var out=[],n=0;"
        + "document.querySelectorAll(sel).forEach(function(el){if(out.length>=200)return;"
        + "var r=el.getBoundingClientRect(),st=getComputedStyle(el);"
        + "if(r.width<1||r.height<1||st.visibility=='hidden'||st.display=='none')return;"
        + "n++;var h=epoch+'.'+n;el.setAttribute('data-pba-h',h);"
        + "var field=/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);"
        + "var own=(field||el.isContentEditable)?'':el.innerText;"
        + "var label=(own||el.getAttribute('aria-label')||el.getAttribute('placeholder')||el.getAttribute('name')||el.getAttribute('title')||(!field&&el.getAttribute('alt'))||'').replace(/\\s+/g,' ').trim().slice(0,120);"
        + "out.push({handle:h,tag:el.tagName.toLowerCase(),type:el.getAttribute('type')||el.getAttribute('role')||'',label:label,"
        + "href:(el.getAttribute('href')||'').slice(0,200),disabled:!!el.disabled});});"
        + "return JSON.stringify(out);})";

    private JSONObject snapshot(JSONObject request) throws Exception {
        JSONObject answer = open(request);
        int epoch = ++snapshotEpoch;
        String list = eval(SNAPSHOT_JS + "(" + epoch + ")");
        return answer.put("elements", new JSONArray(list.isEmpty() ? "[]" : list));
    }

    private static String find(String handle) {
        return "document.querySelector('[data-pba-h=\"' + " + JSONObject.quote(handle) + " + '\"]')";
    }

    private JSONObject click(JSONObject request) throws Exception {
        stillLive();
        requirePage();
        String handle = handle(request);
        navigated = false;
        finished = new CountDownLatch(1);
        String result = eval("(function(){var el=" + find(handle) + ";if(!el)return 'missing';if(el.disabled)return 'disabled';"
            + "el.scrollIntoView({block:'center'});el.click();return 'ok';})()");
        refuseHandle(result, handle);
        Thread.sleep(SETTLE_MILLIS);
        if (navigated && deferred == null) await(finished, LOAD_MILLIS);
        followDeferred(0);
        settle();
        return page(new JSONObject());
    }

    private JSONObject fill(JSONObject request) throws Exception {
        stillLive();
        requirePage();
        String handle = handle(request);
        String value = request.optString("value");
        if (value.length() > 2000) throw new Refusal("The text is too long (2000 characters at most).");
        String result = eval("(function(){var el=" + find(handle) + ";if(!el)return 'missing';if(el.disabled||el.readOnly)return 'disabled';"
            + "var t=(el.getAttribute('type')||'').toLowerCase();if(t=='password'||t=='hidden'||t=='file')return 'refused';"
            + "var v=" + JSONObject.quote(value) + ";el.focus();"
            + "if(el.isContentEditable){el.innerText=v;}else{var p=el.tagName=='TEXTAREA'?HTMLTextAreaElement.prototype:"
            + "(el.tagName=='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype);"
            + "var d=Object.getOwnPropertyDescriptor(p,'value');if(!d||!d.set)return 'refused';d.set.call(el,v);}"
            + "el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));return 'ok';})()");
        if ("refused".equals(result)) throw new Refusal("pba-browser does not fill password, hidden or file fields.");
        refuseHandle(result, handle);
        settle();
        if (deferred != null) { await(finished, LOAD_MILLIS); followDeferred(0); settle(); }
        return page(new JSONObject());
    }

    private static String handle(JSONObject request) throws Refusal {
        String handle = request.optString("handle");
        if (!handle.matches("[0-9]{1,6}\\.[0-9]{1,4}")) throw new Refusal("A handle looks like 3.12: take it from `pba-browser snapshot`.");
        return handle;
    }

    private static void refuseHandle(String result, String handle) throws Refusal {
        if ("missing".equals(result)) throw new Refusal("No element " + handle + " on the page now (it changed or another snapshot was taken). Run snapshot again.");
        if ("disabled".equals(result)) throw new Refusal("Element " + handle + " is disabled or read-only.");
        if (!"ok".equals(result)) throw new Refusal("The page did not answer.");
    }

    // ---------------------------------------------------------------------------------------------------------------- loading

    private void requirePage() throws Exception {
        final boolean[] has = new boolean[1];
        onMain(new Job() { @Override public void run() throws Exception { has[0] = web != null && web.getUrl() != null; } });
        if (!has[0]) throw new Refusal("No page is open. Give a file or an https address first.");
    }

    /** Opens request.target (if any) at the requested size; returns the page's title and address. */
    private JSONObject open(JSONObject request) throws Exception {
        final int cssW = BrowserRules.bound(request.optInt("width"), request.optBoolean("desktop") ? 1280 : 390, BrowserRules.MIN_SIZE, BrowserRules.MAX_WIDTH);
        final int cssH = BrowserRules.bound(request.optInt("height"), cssW >= 1000 ? 800 : 844, BrowserRules.MIN_SIZE, BrowserRules.MAX_HEIGHT);
        final boolean desktop = request.optBoolean("desktop"), wide = request.optBoolean("wide");
        String target = request.optString("target");
        final String url = target.isEmpty() ? null : address(target, request.optString("cwd"));
        if (url == null) requirePage();
        final float density = density();
        final boolean fresh = url != null && loadedOnce && (Math.round(cssW * density) != loadW || Math.round(cssH * density) != loadH);
        onMain(new Job() {
            @Override public void run() throws Exception {
                // WebView 113 (Android 14) ran a page's scripts at the old width when the page was loaded after a resize, also after a
                // visual-state callback, an empty page in between, or a reload (measured on an emulator, docs/BROWSER.md); a new WebView
                // laid out at the new size first gets it right. Cookies and storage live outside the view and stay.
                if (fresh && web != null) { web.destroy(); web = null; pageOpen = false; clearPage(); }
                if (web == null) web = create();
                WebSettings settings = web.getSettings();
                settings.setUseWideViewPort(wide);
                settings.setLoadWithOverviewMode(wide);
                String agent = WebSettings.getDefaultUserAgent(context);
                settings.setUserAgentString(desktop ? agent.replace("; wv", "").replace(" Mobile", "")
                    .replaceAll("\\(Linux; Android [^)]*\\)", "(X11; Linux x86_64)") : agent);
                int w = Math.round(cssW * density), h = Math.round(cssH * density);
                devW = w;
                devH = h;
                place(devW, devH);
            }
        });
        if (url != null) {
            lastBlocked = null;
            loadW = devW;
            loadH = devH;
            navigate(url);
            loadedOnce = true;
        }
        settle();
        return page(new JSONObject());
    }

    /** Loads url and waits for it to finish (LOAD_MILLIS at most, and never past the phone's call deadline). */
    private void navigate(final String url) throws Exception {
        if (!wiping) stillLive(); // a call admitted just before its session ended opens nothing
        deferred = null;
        finished = new CountDownLatch(1);
        loadError = null;
        onMain(new Job() { @Override public void run() throws Exception { view().loadUrl(url); } });
        if (!await(finished, loadMillis())) {
            onMain(new Job() { @Override public void run() throws Exception { view().stopLoading(); } });
            throw new Refusal("The page did not finish loading within 30 s.");
        }
        followDeferred(0);
        if (url.equals(lastBlocked)) throw new Refusal("That address is on this device or its local network, or not https, and is refused.");
        if (loadError != null) throw new Refusal(loadError);
    }

    /**
     * {@link #hostAllowed} for a call with a deadline: the lookup runs on a thread of its own and is waited for only as long as is left (a slow resolver is a refusal, never a held browser
     * worker). The helper thread only returns a verdict: it publishes nothing. This thread accepts it, into the generation that asked, only if it came in time.
     */
    private boolean hostAllowedInTime(final String host) {
        long limit = deadline;
        if (limit == 0) return hostAllowed(host);
        if (host == null || host.isEmpty()) return false;
        final String key = host.toLowerCase(Locale.ROOT);
        Boolean known = hostVerdicts.get(key);
        if (known != null) return known;
        final long epoch = currentVerdictEpoch();
        final boolean[] verdict = new boolean[1];
        Thread lookup = new Thread(new Runnable() { @Override public void run() { verdict[0] = resolvesPublic(key); } }, "pba-browser-dns");
        lookup.setDaemon(true);
        lookup.start();
        try {
            lookup.join(Math.max(1, (limit - System.nanoTime()) / 1_000_000L));
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            return false;
        }
        if (lookup.isAlive()) return false;
        publishVerdict(epoch, key, verdict[0]);
        return verdict[0];
    }

    /** A main-frame redirect stopped in shouldOverrideUrlLoading: checked here (worker thread, DNS allowed) and loaded if allowed. */
    private void followDeferred(int depth) throws Exception {
        final String next = deferred;
        if (next == null) return;
        deferred = null;
        if (depth >= 10 || !hostAllowedInTime(Uri.parse(next).getHost())) {
            lastBlocked = next;
            throw new Refusal("The page redirected to an address on this device or its local network (or redirected too often); refused.");
        }
        finished = new CountDownLatch(1);
        loadError = null;
        onMain(new Job() { @Override public void run() throws Exception { view().loadUrl(next); } });
        if (!await(finished, loadMillis())) {
            onMain(new Job() { @Override public void run() throws Exception { view().stopLoading(); } });
            throw new Refusal("The page did not finish loading within 30 s.");
        }
        if (next.equals(lastBlocked)) throw new Refusal("That address is on this device or its local network, or not https, and is refused.");
        if (loadError != null) throw new Refusal(loadError); // after every step of a redirect chain, whoever started it (critical P1)
        followDeferred(depth + 1);
    }

    private JSONObject page(JSONObject answer) throws Exception {
        final String[] about = new String[2];
        onMain(new Job() { @Override public void run() throws Exception { about[0] = view().getTitle(); about[1] = view().getUrl(); } });
        String url = shown(about[1]), title = about[0] == null ? "" : about[0];
        // A page without <title> gets its address as the title: show the agent the file path there too, never the virtual origin.
        if (about[1] != null && (title.isEmpty() || about[1].endsWith(title))) title = "";
        answer.put("title", title).put("url", url);
        if (lastBlocked != null) answer.put("blocked", lastBlocked);
        return answer;
    }

    /** The address the agent sees: a preview page shows its file's path instead of the virtual origin. */
    private String shown(String url) {
        if (url == null) return "";
        File root = previewRoot;
        String prefix = "https://" + previewHost + "/";
        if (root != null && url.startsWith(prefix)) return new File(root, Uri.decode(url.substring(prefix.length()).replaceAll("[?#].*$", ""))).getPath();
        return url;
    }

    /** The URL to load for a target: an https address as it is, a file of the agent's folder through the preview origin. */
    private String address(String target, String cwd) throws Exception {
        if (viewing()) {
            // The phone's page: only the file the broker opened, named as it asked, at this session's own origin; the page's bytes come from AcpPreview.Source, never from a path.
            AcpPreview.Source source = viewSource;
            if (source == null || !target.equals(source.relative())) throw new Refusal("No readable file " + target + " in this task's folder.");
            previewRoot = null;
            pageSha = null;
            if (AcpPreview.isSvg(target)) return "https://" + previewHost + SVG_VIEW; // an SVG is never the document: the page of this host's own making shows it as an image
            return "https://" + previewHost + encodedPath(target);
        }
        String lower = target.toLowerCase(Locale.ROOT);
        if (lower.startsWith("http://")) throw new Refusal("Only https pages open; http is refused.");
        if (lower.startsWith("https://")) {
            if (BrowserRules.classify(target, previewHost) != BrowserRules.Kind.WEB) throw new Refusal("That address is refused.");
            if (!hostAllowed(Uri.parse(target).getHost())) throw new Refusal("That address is on this device or its local network and is refused.");
            previewRoot = null;
            pageSha = null;
            return target;
        }
        if (lower.matches("^[a-z][a-z0-9+.-]*:.*") && !lower.matches("^[a-z]:[\\\\/].*")) throw new Refusal("Give an https address or a file.");
        File folder = cwd.isEmpty() ? null : new File(cwd);
        File file = new File(target).isAbsolute() || folder == null ? new File(target) : new File(folder, target);
        // The served folder is always the session's own work folder, never one the request names (review P0: a page beside the
        // agent's sign-in files must not get them as same-origin files).
        File work = LIVE.get(session);
        File root = work == null ? null : BrowserRules.previewRoot(work, work, file);
        if (root == null || !root.equals(work)) throw new Refusal("No readable file " + target + " in this task's folder.");
        previewRoot = root;
        pageSha = sha256Of(file.getCanonicalFile());
        String relative = file.getCanonicalPath().substring(root.getPath().length()).replace(File.separatorChar, '/');
        if (!relative.startsWith("/")) relative = "/" + relative;
        StringBuilder path = new StringBuilder();
        for (String part : relative.split("/", -1)) {
            if (path.length() > 0 || !part.isEmpty()) path.append('/');
            path.append(Uri.encode(part));
        }
        return "https://" + previewHost + (path.length() == 0 ? "/" : path.toString());
    }

    private static String encodedPath(String relative) {
        StringBuilder path = new StringBuilder();
        for (String part : relative.split("/")) path.append('/').append(Uri.encode(part));
        return path.toString();
    }

    private File output(JSONObject request, String extension) throws Refusal {
        String out = request.optString("out");
        if (out.isEmpty()) throw new Refusal("Give an output file with -o.");
        File file = new File(out);
        if (!file.isAbsolute()) file = new File(request.optString("cwd"), out);
        if (!file.getName().toLowerCase(Locale.ROOT).endsWith(extension)) file = new File(file.getPath() + extension);
        // Only into the session's own work folder, and never through a symlink (critical P0: a link in the folder could point at a sign-in
        // file or another task's output, and the final rename would replace it).
        File work = LIVE.get(session);
        if (java.nio.file.Files.isSymbolicLink(file.toPath())) throw new Refusal("Cannot write " + out + ": it is a symbolic link.");
        File checked = work == null ? null : BrowserRules.outputFile(work, file);
        if (checked == null) throw new Refusal("Cannot write " + out + ": give a file in this task's folder.");
        if (!checked.getName().toLowerCase(Locale.ROOT).endsWith(extension)) throw new Refusal("Cannot write " + out + ".");
        return checked;
    }

    private static File numbered(File out, int n) {
        String name = out.getName();
        int dot = name.lastIndexOf('.');
        return new File(out.getParentFile(), name.substring(0, dot) + "-" + n + name.substring(dot));
    }

    private void settle() throws Exception {
        Thread.sleep(SETTLE_MILLIS);
        visualState();
        if (rendererGone) throw new RendererGoneException();
    }

    /** A fixed wait of {@code base} ms, and for a call of the phone never longer than what is left of its time (at least 1 ms). */
    private long waitMillis(long base) {
        long limit = deadline;
        return limit == 0 ? base : Math.max(1, Math.min(base, (limit - System.nanoTime()) / 1_000_000L));
    }

    private void visualState() throws Exception {
        final CountDownLatch drawn = new CountDownLatch(1);
        onMain(new Job() {
            @Override public void run() throws Exception {
                view().postVisualStateCallback(System.nanoTime(), new WebView.VisualStateCallback() {
                    @Override public void onComplete(long id) { drawn.countDown(); }
                });
                view().invalidate();
            }
        });
        await(drawn, waitMillis(5000));
        if (rendererGone) throw new RendererGoneException();
    }

    private boolean capped;

    /** The page's height in device pixels, at most MAX_PAGE_CSS (capped says it was cut there). */
    private int pageDevHeight() throws Exception {
        final int[] css = new int[1];
        onMain(new Job() { @Override public void run() throws Exception { css[0] = view().getContentHeight(); } });
        capped = css[0] > BrowserRules.MAX_PAGE_CSS;
        return Math.round(Math.min(Math.max(css[0], 1), BrowserRules.MAX_PAGE_CSS) * density());
    }

    /** Refuses to write anything for a session that ended meanwhile. */
    private void stillLive() throws Refusal {
        String current = session;
        if (current == null || !LIVE.containsKey(current)) throw new Refusal("This task has ended; nothing was written.");
    }

    private interface Writer { void write(OutputStream out) throws IOException; }

    /**
     * Writes out through a descriptor of its folder pinned at check time (critical P0: a same-UID process could swap a checked folder for
     * a symbolic link between the check and the rename). The folder is opened with O_NOFOLLOW and its real path (the descriptor's
     * /proc/self/fd link) must be inside the session's work folder; the temporary file is created O_EXCL|O_NOFOLLOW in that folder
     * object, and the rename (which replaces, never follows, a link at the destination) goes through the same descriptor, atomically
     * with the session's revocation (endSession holds the LIVE lock).
     */
    /**
     * Keeps a host-side record of every picture written (files/browser-shots.jsonl, the newest 200, outside every task's folder): the
     * session, each picture's SHA-256, and for a page from the task's own files that file's SHA-256 as it was served. A verifier can
     * then tell a picture pba-browser drew of a given page from any other file with the same name (the canary, critical P1).
     */
    private void recordShot(JSONArray shots) {
        try {
            JSONObject row = new JSONObject().put("utc", System.currentTimeMillis()).put("session", session).put("shots", shots)
                .put("page_sha256", pageSha == null ? JSONObject.NULL : pageSha);
            File file = new File(files, "browser-shots.jsonl");
            java.util.List<String> lines = new java.util.ArrayList<String>();
            if (file.isFile()) for (String line : new String(java.nio.file.Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).split("\n")) {
                if (!line.isEmpty()) lines.add(line);
            }
            lines.add(row.toString());
            while (lines.size() > 200) lines.remove(0);
            StringBuilder text = new StringBuilder();
            for (String line : lines) text.append(line).append('\n');
            writeWhole(file, text.toString().getBytes(StandardCharsets.UTF_8), 0600);
        } catch (Exception error) {
            Log.w(TAG, "shot record: " + error);
        }
    }

    /** Writes out (see below) and returns the SHA-256 of the bytes written, in hex. */
    private String writeOutput(File out, Writer writer) throws Exception {
        File work = LIVE.get(session);
        if (work == null) throw new Refusal("This task has ended; nothing was written.");
        java.io.FileDescriptor dir = android.system.Os.open(out.getParent(),
            android.system.OsConstants.O_RDONLY | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_CLOEXEC, 0);
        // O_DIRECTORY is not in OsConstants (its value differs by CPU): check the opened object is a folder instead.
        if (!android.system.OsConstants.S_ISDIR(android.system.Os.fstat(dir).st_mode)) {
            android.system.Os.close(dir);
            throw new Refusal("Cannot write " + out + ": its folder is not a folder.");
        }
        android.os.ParcelFileDescriptor pinned = android.os.ParcelFileDescriptor.dup(dir);
        android.system.Os.close(dir);
        String base = "/proc/self/fd/" + pinned.getFd();
        String temp = null, sha = null;
        try {
            File real = new File(android.system.Os.readlink(base));
            if (!BrowserRules.inside(work, real)) throw new Refusal("Cannot write " + out + ": give a file in this task's folder.");
            temp = "." + out.getName() + "." + Long.toHexString(new java.security.SecureRandom().nextLong()) + ".tmp";
            java.io.FileDescriptor fd = android.system.Os.open(base + "/" + temp, android.system.OsConstants.O_WRONLY | android.system.OsConstants.O_CREAT
                | android.system.OsConstants.O_EXCL | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_CLOEXEC, 0600);
            FileOutputStream stream = new FileOutputStream(fd);
            java.security.MessageDigest digest = java.security.MessageDigest.getInstance("SHA-256");
            java.security.DigestOutputStream hashed = new java.security.DigestOutputStream(stream, digest);
            try { writer.write(hashed); hashed.flush(); android.system.Os.fsync(fd); } finally { stream.close(); android.system.Os.close(fd); }
            sha = hex(digest.digest());
            synchronized (LIVE) {
                stillLive();
                android.system.Os.rename(base + "/" + temp, base + "/" + out.getName());
                temp = null;
            }
        } finally {
            if (temp != null) try { android.system.Os.remove(base + "/" + temp); } catch (Exception ignored) { }
            pinned.close();
        }
        return sha;
    }

    private static String sha256Of(File file) {
        try {
            java.security.MessageDigest digest = java.security.MessageDigest.getInstance("SHA-256");
            digest.update(java.nio.file.Files.readAllBytes(file.toPath()));
            return hex(digest.digest());
        } catch (Exception unreadable) {
            return null;
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return out.toString();
    }

    private float density() { return context.getResources().getDisplayMetrics().density; }

    private void layout(final int w, final int h) throws Exception {
        onMain(new Job() { @Override public void run() throws Exception { place(w, h); } });
    }

    /** The live WebView; throws if its renderer died (onRenderProcessGone dropped it). Main thread. */
    private WebView view() throws RendererGoneException {
        if (web == null) throw new RendererGoneException();
        return web;
    }

    private void place(int w, int h) throws RendererGoneException {
        view().measure(View.MeasureSpec.makeMeasureSpec(w, View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(h, View.MeasureSpec.EXACTLY));
        web.layout(0, 0, w, h);
    }

    private Bitmap draw(final int top, final int height) throws Exception {
        if ((long) devW * height > BrowserRules.MAX_BITMAP_PIXELS) throw new Refusal("The picture would be too big; use a smaller --width.");
        final Bitmap[] bitmap = new Bitmap[1];
        onMain(new Job() {
            @Override public void run() throws Exception {
                Bitmap b = Bitmap.createBitmap(devW, height, Bitmap.Config.ARGB_8888);
                Canvas canvas = new Canvas(b);
                canvas.translate(0, -top);
                view().draw(canvas);
                bitmap[0] = b;
            }
        });
        if (rendererGone) throw new RendererGoneException();
        return bitmap[0];
    }

    static boolean blank(Bitmap b) {
        int w = b.getWidth(), h = b.getHeight(), first = b.getPixel(0, 0);
        for (int y = 0; y < h; y += Math.max(1, h / 60)) for (int x = 0; x < w; x += Math.max(1, w / 40)) if (b.getPixel(x, y) != first) return false;
        return true;
    }

    private String writePng(Bitmap bitmap, int outW, File file) throws Exception {
        Bitmap scaled = outW == bitmap.getWidth() ? bitmap
            : Bitmap.createScaledBitmap(bitmap, outW, Math.max(1, Math.round((float) bitmap.getHeight() * outW / bitmap.getWidth())), true);
        final Bitmap picture = scaled;
        try {
            return writeOutput(file, new Writer() { @Override public void write(OutputStream out) throws IOException { picture.compress(Bitmap.CompressFormat.PNG, 100, out); } });
        } finally {
            if (scaled != bitmap) scaled.recycle();
            bitmap.recycle();
        }
    }

    private String eval(final String script) throws Exception {
        final String[] value = new String[1];
        final CountDownLatch done = new CountDownLatch(1);
        onMain(new Job() {
            @Override public void run() throws Exception {
                view().evaluateJavascript(script, new ValueCallback<String>() {
                    @Override public void onReceiveValue(String v) { value[0] = v; done.countDown(); }
                });
            }
        });
        if (!await(done, waitMillis(15_000))) throw new Refusal("The page did not answer within 15 s.");
        if (rendererGone) throw new RendererGoneException();
        String v = value[0];
        if (v == null || v.equals("null")) return "";
        Object parsed = new JSONTokener(v).nextValue();
        return parsed instanceof String ? (String) parsed : String.valueOf(parsed);
    }

    // ---------------------------------------------------------------------------------------------------------------- the phone's picture of a page

    /** The session key of a page drawn for the phone: its own, so no cookie or storage is shared with the agent's session of that task. */
    private static final String VIEW_PREFIX = "view-";

    private boolean viewing() {
        String current = session;
        return current != null && current.startsWith(VIEW_PREFIX);
    }

    /** The wait for a page to load: LOAD_MILLIS, and never past the deadline of the phone's call being drawn. */
    private long loadMillis() {
        long limit = deadline;
        if (limit == 0) return LOAD_MILLIS;
        return Math.max(1, Math.min(LOAD_MILLIS, (limit - System.nanoTime()) / 1_000_000L));
    }

    private void checkTime() throws Refusal {
        long limit = deadline;
        if (limit != 0 && System.nanoTime() - limit >= 0) throw new Refusal("The page took too long to draw.");
        if (gone()) throw new Refusal("The phone stopped waiting for the page.");
    }

    private boolean gone() {
        java.util.function.BooleanSupplier phone = wanted;
        return phone != null && phone.getAsBoolean();
    }

    /**
     * What draws a task's HTML page for the phone (AcpBroker's GET .../preview, docs/BROWSER.md "The phone's picture of a page"): the agent's own browser, the same one WebView, its
     * rules and its limits, reached in this process and not over the socket, as a session of its own ({@value #VIEW_PREFIX}&lt;task&gt;, registered for the call and ended after it, so the
     * page is closed and what it stored is wiped before anything else runs). The task folder is the only folder the page can read; public https is the only network it can reach.
     */
    static AcpPreview.Previewer previewer(final Context context) {
        return new AcpPreview.Previewer() {
            @Override public AcpPreview.Page render(String sessionId, AcpPreview.Source source, long deadlineNanos, java.util.function.BooleanSupplier phoneGone) throws AcpPreview.Failed {
                BrowserHost host;
                try {
                    start(context);
                    synchronized (BrowserHost.class) { host = instance; }
                } catch (IOException | RuntimeException unavailable) {
                    throw new AcpPreview.Failed(AcpPreview.Why.UNAVAILABLE, "The browser could not start on this device.");
                }
                if (host == null) throw new AcpPreview.Failed(AcpPreview.Why.UNAVAILABLE, "The browser is not running on this device.");
                return host.drawPage(VIEW_PREFIX + sessionId, source, deadlineNanos, phoneGone);
            }
        };
    }

    /** What a page's session holds in {@link #LIVE}: the phone's page has no folder of its own to resolve by path, only the files of its {@link AcpPreview.Source}. */
    private static final File NO_FOLDER = new File("/pba-view-has-no-folder");

    private AcpPreview.Page drawPage(final String key, final AcpPreview.Source source, final long limit, final java.util.function.BooleanSupplier phoneGone) throws AcpPreview.Failed {
        final Object[] result = new Object[1]; // an AcpPreview.Page or an AcpPreview.Failed
        final CountDownLatch answered = new CountDownLatch(1);
        final AtomicBoolean abandoned = new AtomicBoolean();
        final Runnable task = new Runnable() {
                @Override public void run() {
                    LIVE.put(key, NO_FOLDER);
                    BrowserHold.Waiter gate = hold.enter(key);
                    try {
                        // A page a phone holds is never reset by this draw: it waits for the hold to end, until its own time is up (the phone's panel is told before it asks, see below).
                        BrowserHold.Turn turn;
                        while ((turn = hold.awaitTurn(gate, 250)) == BrowserHold.Turn.WAIT) {
                            if (abandoned.get() || phoneGone.getAsBoolean()) throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
                            if (System.nanoTime() - limit >= 0) throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "late");
                        }
                        if (turn != BrowserHold.Turn.FREE) throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
                        // The wait for the browser, in short turns: a phone that has gone (Cancel) or an answer already given up on leaves the queue at once, before anything is reset or navigated.
                        while (!busy.tryLock(Math.max(0, Math.min(250_000_000L, limit - System.nanoTime())), TimeUnit.NANOSECONDS)) {
                            if (abandoned.get() || phoneGone.getAsBoolean()) throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
                            if (System.nanoTime() - limit >= 0) throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "late");
                        }
                        try {
                            if (abandoned.get() || phoneGone.getAsBoolean()) throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
                            if (System.nanoTime() - limit >= 0) throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "late"); // work that waited past its time starts nothing: no reset, no navigation
                            result[0] = drawLocked(key, source, limit, phoneGone);
                        } finally { deadline = 0; wanted = null; busy.unlock(); }
                    } catch (AcpPreview.Failed failed) {
                        result[0] = failed;
                    } catch (InterruptedException stop) {
                        result[0] = new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "interrupted");
                        Thread.currentThread().interrupt();
                    } catch (Throwable broken) {
                        Log.w(TAG, "page for the phone failed", broken);
                        result[0] = new AcpPreview.Failed(AcpPreview.Why.FAILED, "The page could not be drawn.");
                    } finally {
                        hold.leave(gate);
                        answered.countDown();
                        endSession(key); // the page is closed and wiped after the answer is out, before the browser takes another call
                    }
                }
            };
        if (hold.holder() != null) throw new AcpPreview.Failed(AcpPreview.Why.BUSY, "A phone has the browser's page in its hands: give it back to see a picture of another page.");
        try {
            worker.execute(task);
        } catch (RejectedExecutionException full) {
            throw new AcpPreview.Failed(AcpPreview.Why.BUSY, "The browser is busy with other calls.");
        }
        try {
            long giveUp = limit + 3_000_000_000L;
            while (!answered.await(Math.max(0, Math.min(250_000_000L, giveUp - System.nanoTime())), TimeUnit.NANOSECONDS)) {
                if (phoneGone.getAsBoolean()) {
                    abandoned.set(true);
                    worker.remove(task); // still queued: it leaves the queue (its slot is free for the next call); one that has started sees `abandoned` at its next step
                    throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
                }
                if (System.nanoTime() - giveUp >= 0) {
                    abandoned.set(true);
                    worker.remove(task);
                    throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "The page took too long to draw.");
                }
            }
        } catch (InterruptedException stop) {
            abandoned.set(true);
            worker.remove(task);
            Thread.currentThread().interrupt();
            throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "Interrupted.");
        }
        if (result[0] instanceof AcpPreview.Failed) throw (AcpPreview.Failed) result[0];
        return (AcpPreview.Page) result[0];
    }

    /** Under {@link #busy}: a fresh browser for this session, then the page; a crashed renderer is tried once more. */
    private AcpPreview.Page drawLocked(String key, AcpPreview.Source source, long limit, java.util.function.BooleanSupplier phoneGone) throws AcpPreview.Failed {
        deadline = limit;
        for (int attempt = 0; ; attempt++) {
            try {
                if (!key.equals(session)) {
                    // The wipe of the last session's origins is part of this draw's own time (charged to it, never a budget of its own); one that cannot even start in what is left
                    // draws nothing and leaves the browser as it was, rather than failing the wipe and closing the browser for it.
                    if (!tainted() && (limit - System.nanoTime()) / 1_000_000L < (inventory.isEmpty() ? PRE_RESET_MIN_MILLIS : CLEANUP_MILLIS)) throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "late");
                    resetFully(true);
                    clearVerdicts();
                    // A reset that was not confirmed closed the browser: this key is not made the session, so nothing ends it again (no second wipe of the same origins in this call).
                    if (!tainted()) {
                        session = key;
                        previewHost = BrowserRules.previewHost(key);
                        previewRoot = null;
                    }
                }
                if (tainted()) throw new AcpPreview.Failed(AcpPreview.Why.UNAVAILABLE, closedMessage());
                viewSource = source;
                rendererGone = false;
                wanted = phoneGone; // from here on, a phone that has gone stops the draw before its next step (checkTime, onMain)
                return drawPageNow(source.relative());
            } catch (RendererGoneException gone) {
                // The recovery is part of this draw's own time: it starts only with time for it left and is charged to the call's deadline (the end of the call tears down once, in endSession).
                if (attempt > 0 || (limit - System.nanoTime()) / 1_000_000L < PRE_RESET_MIN_MILLIS) throw new AcpPreview.Failed(System.nanoTime() - limit >= 0 ? AcpPreview.Why.TIMEOUT : AcpPreview.Why.FAILED, "The page crashed the browser.");
                java.util.function.BooleanSupplier phone = wanted;
                wanted = null;
                try { resetNow(); } finally { wanted = phone; }
            } catch (AcpPreview.Failed failed) {
                throw failed;
            } catch (Refusal refusal) {
                throw new AcpPreview.Failed(phoneGone.getAsBoolean() ? AcpPreview.Why.CANCELLED : System.nanoTime() - limit >= 0 ? AcpPreview.Why.TIMEOUT : AcpPreview.Why.FAILED, refusal.getMessage());
            } catch (Exception broken) {
                String name = broken.getClass().getName();
                boolean noEngine = name.contains("MissingWebView") || name.contains("AndroidRuntimeException");
                throw new AcpPreview.Failed(System.nanoTime() - limit >= 0 ? AcpPreview.Why.TIMEOUT : noEngine ? AcpPreview.Why.UNAVAILABLE : AcpPreview.Why.FAILED,
                    noEngine ? "This device has no web engine to draw a page with." : "The page could not be drawn: " + broken.getClass().getSimpleName());
            }
        }
    }

    private AcpPreview.Page drawPageNow(String relative) throws Exception {
        JSONObject request = new JSONObject().put("target", relative).put("cwd", "").put("width", 390).put("height", 844);
        AcpPreview.Page page = new AcpPreview.Page();
        page.title = open(request).optString("title");
        checkTime();
        visualState();
        // The cap is applied in the page's own script (one character more than the cap says it was cut): the text of a page that makes a huge report at runtime never crosses into the app whole.
        String text = eval("(function(){var t=document.body?document.body.innerText:'';return t.length>" + AcpPreview.MAX_TEXT + "?t.slice(0," + (AcpPreview.MAX_TEXT + 1) + "):t;})()");
        page.textCut = text.length() > AcpPreview.MAX_TEXT;
        page.text = page.textCut ? text.substring(0, AcpPreview.MAX_TEXT) : text;
        float density = density();
        int cssW = Math.round(devW / density), outW = BrowserRules.outputWidth(cssW);
        int fullDev = pageDevHeight();
        if (AcpPreview.isSvg(relative)) { // a picture is as tall as its image, not as tall as the screen the page was laid out on; an image that did not decode is a failed draw, not a blank picture
            String shown = eval("(function(){var i=document.images[0];if(!i||!i.complete)return -1;var h=Math.ceil(i.getBoundingClientRect().height);return i.naturalWidth>0||h>1?h:-1;})()");
            int imageCss = shown.matches("-?[0-9]{1,7}") ? Integer.parseInt(shown) : -1;
            if (imageCss <= 0) throw new Refusal("The picture could not be read: it is not a drawing the browser can show.");
            fullDev = Math.min(fullDev, Math.max(1, Math.round(imageCss * density)));
        }
        int allowedDev = Math.round(AcpPreview.MAX_PAGE_CSS * density), pageDev = Math.min(fullDev, allowedDev);
        List<int[]> tiles = BrowserRules.tiles(pageDev, devW, outW);
        while (tiles.size() > AcpPreview.MAX_TILES) tiles.remove(tiles.size() - 1);
        page.pageCut = capped || fullDev > allowedDev || BrowserRules.truncated(pageDev, tiles);
        page.width = outW;
        page.tiles = new ArrayList<byte[]>();
        page.heights = new int[tiles.size()];
        try {
            for (int i = 0; i < tiles.size(); i++) {
                checkTime();
                int[] tile = tiles.get(i);
                Bitmap bitmap = draw(tile[0], tile[1]);
                if (i == 0 && blank(bitmap)) { // a first draw right after a cold start can come out white (docs/BROWSER.md)
                    bitmap.recycle();
                    Thread.sleep(800);
                    visualState();
                    bitmap = draw(tile[0], tile[1]);
                }
                int outH = Math.max(1, Math.round((float) tile[1] * outW / devW));
                Bitmap scaled = Bitmap.createBitmap(outW, outH, Bitmap.Config.ARGB_8888);
                try {
                    Canvas canvas = new Canvas(scaled);
                    canvas.drawBitmap(bitmap, null, new Rect(0, 0, outW, outH), new android.graphics.Paint(android.graphics.Paint.FILTER_BITMAP_FLAG));
                    if (i == tiles.size() - 1 && page.pageCut) cutLine(canvas, outW, outH);
                    ByteArrayOutputStream png = new ByteArrayOutputStream();
                    scaled.compress(Bitmap.CompressFormat.PNG, 100, png);
                    page.tiles.add(png.toByteArray());
                    page.heights[i] = outH;
                } finally {
                    scaled.recycle();
                    bitmap.recycle();
                }
            }
        } finally {
            layout(devW, devH);
        }
        return page;
    }

    /** The last picture of a page that goes on ends with a band that says so (a picture of the top of a page must not pass for the whole page). */
    private static void cutLine(Canvas canvas, int width, int height) {
        int band = Math.min(height, 64);
        android.graphics.Paint fill = new android.graphics.Paint();
        fill.setColor(0xF0E8E8E8);
        canvas.drawRect(0, height - band, width, height, fill);
        android.graphics.Paint ink = new android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG);
        ink.setColor(0xFF333333);
        ink.setTextSize(28);
        ink.setTextAlign(android.graphics.Paint.Align.CENTER);
        canvas.drawText("The page goes on below this line.", width / 2f, height - band / 2f + 10, ink);
    }

    // ---------------------------------------------------------------------------------------------------------------- the WebView

    private WebView create() {
        WebView view = new WebView(context);
        WebSettings s = view.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setSupportMultipleWindows(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setGeolocationEnabled(false);
        s.setMediaPlaybackRequiresUserGesture(true);
        s.setSafeBrowsingEnabled(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(view, false);
        view.setWebViewClient(new WebViewClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest request) { return intercept(request); }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                if (!request.isForMainFrame()) return false;
                // The wipe page of an origin in the inventory is the host's own page (intercept serves it, no network): never blocked or deferred here, whatever the current
                // session's preview host is (the origin being wiped is an earlier session's, and a draw that was refused leaves previewHost on another one).
                if (isWipeLoad(request.getUrl())) return false;
                String url = request.getUrl().toString();
                BrowserRules.Kind kind = BrowserRules.classify(url, previewHost);
                // No DNS here (the UI thread). A first request goes through intercept, which checks the addresses; a redirect does not
                // (Android shows interception only the first URL of a chain), so a redirect to a host not checked yet is stopped here
                // and handed to the worker, which checks it and loads it itself if allowed (followDeferred).
                if (kind == BrowserRules.Kind.PREVIEW) return false;
                if (kind != BrowserRules.Kind.WEB) { lastBlocked = url; return true; }
                Boolean known = hostVerdicts.get(String.valueOf(request.getUrl().getHost()).toLowerCase(Locale.ROOT));
                if (Boolean.TRUE.equals(known)) return false;
                if (Boolean.FALSE.equals(known)) { lastBlocked = url; return true; }
                deferred = url;
                CountDownLatch l = finished;
                if (l != null) l.countDown();
                return true;
            }
            @Override public void onPageStarted(WebView v, String url, Bitmap icon) {
                if (wiping) wipeStarted = true;
                else if (v == web) setPage(phoneUrl(url), "");
                navigated = true; pageOpen = true; clearTapMaps(); version.incrementAndGet();
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest request, android.webkit.WebResourceError error) {
                if (request.isForMainFrame()) loadError = "The page did not load: " + error.getDescription();
            }
            @Override public void onReceivedHttpError(WebView v, WebResourceRequest request, WebResourceResponse response) {
                if (request.isForMainFrame()) loadError = response.getStatusCode() == 403 && "Refused".equals(response.getReasonPhrase())
                    ? "That address is on this device or its local network, or not https, and is refused."
                    : "The page answered HTTP " + response.getStatusCode() + ".";
            }
            @Override public void onReceivedSslError(WebView v, android.webkit.SslErrorHandler handler, android.net.http.SslError error) {
                handler.cancel(); // never overridden
                loadError = "The page's certificate was refused.";
            }
            @Override public void onPageFinished(WebView v, String url) {
                if (wiping) wipeFinished = true;
                else if (v == web) {
                    String shown = url != null ? url : v.getUrl();
                    setPage(phoneUrl(shown), phoneTitle(v.getTitle(), shown));
                }
                version.incrementAndGet(); CountDownLatch l = finished; if (l != null) l.countDown();
            }
            @Override public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail detail) {
                if (web != v) { Log.w(TAG, "renderer gone in a WebView already replaced"); v.destroy(); return true; }
                Log.w(TAG, "renderer gone (crash " + detail.didCrash() + ")");
                rendererGone = true;
                CountDownLatch l = finished;
                if (l != null) l.countDown();
                web = null;
                pageOpen = false;
                clearPage();
                v.destroy();
                return true;
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            // Page scripts may print the contents of fields. Do not relay their console to logcat.
            @Override public boolean onConsoleMessage(android.webkit.ConsoleMessage message) { return true; }
            @Override public void onReceivedTitle(WebView v, String title) {
                if (!wiping && v == web) {
                    setPageTitle(phoneTitle(title, v.getUrl()));
                    version.incrementAndGet();
                }
            }
            @Override public void onPermissionRequest(PermissionRequest request) { request.deny(); }
            @Override public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) { callback.invoke(origin, false, false); }
            @Override public boolean onCreateWindow(WebView v, boolean dialog, boolean user, android.os.Message message) { return false; }
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback, FileChooserParams params) { return false; }
        });
        view.setDownloadListener(null);
        try {
            ServiceWorkerController.getInstance().setServiceWorkerClient(new ServiceWorkerClient() {
                // Service workers are refused outright: their registrations and caches would outlive a session's wipe (review P1).
                @Override public WebResourceResponse shouldInterceptRequest(WebResourceRequest request) { return refused(); }
            });
        } catch (Throwable unsupported) {
            Log.w(TAG, "no service-worker interception: " + unsupported);
        }
        return view;
    }

    /** Every request a page or its service workers make (any thread). Null lets the WebView fetch it. */
    private WebResourceResponse intercept(WebResourceRequest request) {
        String url = request.getUrl().toString();
        if (isWipeLoad(request.getUrl()) && request.isForMainFrame()) {
            return new WebResourceResponse("text/html", "utf-8", 200, "OK", Collections.<String, String>emptyMap(),
                new ByteArrayInputStream(WIPE_HTML.getBytes(StandardCharsets.UTF_8)));
        }
        // A browser that could not keep or confirm its cleanup serves nothing more (critical fix check 2: a later request for an origin
        // refused once must not get through).
        if (tainted()) {
            if (request.isForMainFrame()) lastBlocked = url;
            return refused();
        }
        // Every origin a request goes to may run a frame that stores data; the reset wipes each one. Past 300 the browser cannot vouch
        // for its wipe and closes for good (tainted).
        if (request.getUrl().getScheme() != null && request.getUrl().getHost() != null && "https".equals(request.getUrl().getScheme())) {
            String origin = "https://" + request.getUrl().getAuthority();
            // An origin that cannot be recorded (the inventory is full, or writing it failed) is never served: its storage could not
            // be wiped after a crash (critical P1). Taint, membership, the cap and the write are one step under the inventory's lock,
            // so two requests at the cap cannot both pass. The browser then closes for later calls too.
            boolean[] writeFailed = new boolean[1];
            if (!inventory.admit(origin, new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return tainted(); } }, writeFailed)) {
                if (writeFailed[0]) Log.w(TAG, "origin inventory: cannot write " + inventory.file());
                taint(Taint.INVENTORY);
                if (request.isForMainFrame()) { lastBlocked = url; loadError = "The browser cannot record this site for its cleanup and refuses it."; }
                return refused();
            }
        }
        switch (BrowserRules.classify(url, previewHost)) {
            case INLINE: return null;
            case PREVIEW: return preview(request);
            case WEB: if (hostAllowed(request.getUrl().getHost())) return null; break;
            default: break;
        }
        if (request.isForMainFrame()) lastBlocked = url;
        return refused();
    }

    /** While the browser wipes: whether url is the wipe page of an origin the inventory holds (it never depends on the current session's preview host). */
    private boolean isWipeLoad(Uri url) {
        return wiping && WIPE_PATH.equals(url.getPath()) && "https".equals(url.getScheme()) && url.getAuthority() != null
            && inventory.snapshot().contains("https://" + url.getAuthority());
    }

    private static WebResourceResponse refused() {
        return new WebResourceResponse("text/plain", "utf-8", 403, "Refused", Collections.<String, String>emptyMap(),
            new ByteArrayInputStream("Refused by pba-browser".getBytes(StandardCharsets.UTF_8)));
    }

    private WebResourceResponse preview(WebResourceRequest request) {
        if (viewing()) return viewed(request);
        File root = previewRoot;
        if (root == null || !"GET".equalsIgnoreCase(request.getMethod())) return refused();
        File file = BrowserRules.previewFile(root, request.getUrl().getEncodedPath());
        if (file == null) return missing();
        try {
            return served(file.getName(), new FileInputStream(file));
        } catch (IOException unreadable) {
            return refused();
        }
    }

    private static WebResourceResponse missing() {
        return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", Collections.<String, String>emptyMap(), new ByteArrayInputStream(new byte[0]));
    }

    private static WebResourceResponse served(String name, InputStream body) {
        String type = BrowserRules.mimeType(name);
        return new WebResourceResponse(type, type.startsWith("text/") || type.endsWith("json") || type.endsWith("javascript") ? "utf-8" : null,
            200, "OK", Collections.singletonMap("Cache-Control", "no-store"), body);
    }

    /**
     * A request of the page drawn for the phone: its own file from the bytes the broker read from the descriptor it checked, any other file of the task from {@link AcpPreview.Source#open}
     * (checked and streamed from one descriptor each, closed with the response). No file is looked up by path here: a path swapped, linked or re-pointed since the check changes nothing,
     * and a file the check refuses (a link, a hidden name, a hard link, another folder) is a 404.
     */
    private WebResourceResponse viewed(WebResourceRequest request) {
        AcpPreview.Source source = viewSource;
        String raw = request.getUrl().getEncodedPath();
        if (source == null || raw == null || !"GET".equalsIgnoreCase(request.getMethod())) return refused();
        String path;
        try { path = java.net.URLDecoder.decode(raw.replace("+", "%2B"), "UTF-8"); } catch (Exception bad) { return missing(); }
        if (path.equals(SVG_VIEW)) return AcpPreview.isSvg(source.relative()) ? svgView(source.relative()) : missing(); // the host's own page, only for an SVG; a hidden name is never a file of the folder
        if (path.endsWith("/")) path = path + "index.html";
        if (!path.startsWith("/")) return missing();
        String relative = path.substring(1);
        InputStream body;
        if (relative.equals(source.relative())) {
            body = new ByteArrayInputStream(source.page());
            if (AcpPreview.isSvg(relative)) return svgFile(body);
        } else {
            try { body = source.open(relative); } catch (IOException refused) { return missing(); }
        }
        return served(relative.substring(relative.lastIndexOf('/') + 1), body);
    }

    /** The path of the page this host makes to show an SVG: a hidden name, which no file of the task's folder can have (the check refuses every hidden name). */
    private static final String SVG_VIEW = "/.pba-svg-view.html";

    /**
     * An SVG picture of the task, drawn for the phone: never loaded as a page (an SVG document can run scripts at this origin), only as the image of a page of this host's making. An
     * image has no scripts and loads nothing (no script, no stylesheet, no other file, no address); the page's policy then refuses everything but that one image of the same origin.
     */
    private static WebResourceResponse svgView(String relative) {
        String html = "<!doctype html><meta charset=\"utf-8\"><title></title><style>html,body{margin:0;padding:0;background:#fff}img{display:block;width:100%;height:auto;min-height:1px}</style>"
            + "<img alt=\"\" src=\"" + encodedPath(relative) + "\">";
        Map<String, String> headers = new java.util.HashMap<String, String>();
        headers.put("Cache-Control", "no-store");
        headers.put("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'");
        return new WebResourceResponse("text/html", "utf-8", 200, "OK", headers, new ByteArrayInputStream(html.getBytes(StandardCharsets.UTF_8)));
    }

    /** The SVG's own bytes, for the image of {@link #svgView}: a policy that would stop anything in it from running if it were ever loaded as a document. */
    private static WebResourceResponse svgFile(InputStream body) {
        Map<String, String> headers = new java.util.HashMap<String, String>();
        headers.put("Cache-Control", "no-store");
        headers.put("Content-Security-Policy", "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'");
        headers.put("X-Content-Type-Options", "nosniff");
        return new WebResourceResponse("image/svg+xml", "utf-8", 200, "OK", headers, body);
    }

    /** False for a host whose addresses (any of them) are on this device or a private network, or that does not resolve. */
    private boolean hostAllowed(String host) {
        if (host == null || host.isEmpty()) return false;
        String key = host.toLowerCase(Locale.ROOT);
        Boolean known = hostVerdicts.get(key);
        if (known != null) return known;
        long epoch = currentVerdictEpoch();
        boolean allowed = resolvesPublic(key);
        publishVerdict(epoch, key, allowed);
        return allowed;
    }

    /** The lookup itself (no cache, nothing published): true when the name resolves and none of its addresses is on this device or a private network. */
    private static boolean resolvesPublic(String key) {
        try {
            String literal = key.startsWith("[") && key.endsWith("]") ? key.substring(1, key.length() - 1) : key;
            InetAddress[] addresses = InetAddress.getAllByName(literal);
            boolean allowed = addresses.length > 0;
            for (InetAddress address : addresses) if (BrowserRules.blockedAddress(address)) allowed = false;
            return allowed;
        } catch (IOException unresolved) {
            return false;
        }
    }

    private void clearVerdicts() { synchronized (hostVerdicts) { verdictEpoch++; hostVerdicts.clear(); } }

    private long currentVerdictEpoch() { synchronized (hostVerdicts) { return verdictEpoch; } }

    /** Keeps a verdict only if no session started or reset since the lookup began (the epoch is the one asked under). */
    private void publishVerdict(long epoch, String key, boolean allowed) {
        synchronized (hostVerdicts) { if (epoch == verdictEpoch && hostVerdicts.size() < 2000) hostVerdicts.put(key, allowed); }
    }

    /**
     * From any thread but the main one: destroys the WebView on the main thread and waits (5 s at most) for that to happen. Used when a
     * session ends while a call of it still runs: the page stops running before the session is reported over (critical P1). The call
     * still running then fails (its WebView is gone) and writes nothing (its session is no longer live).
     */
    private void destroyNow() {
        final CountDownLatch done = new CountDownLatch(1);
        main.post(new Runnable() {
            @Override public void run() {
                try { if (web != null) { terminateRenderer(web); web.stopLoading(); web.destroy(); web = null; } pageOpen = false; clearPage(); } finally { done.countDown(); }
            }
        });
        try {
            long left = deadline == 0 ? 3000 : Math.max(0, Math.min(3000, (deadline - System.nanoTime()) / 1_000_000L)); // inside the one cleanup deadline: the destroy is posted either way, and what is left of the time is all it is waited for
            if (!done.await(left, TimeUnit.MILLISECONDS)) Log.w(TAG, "destroyNow: the main thread did not run the destroy within " + left + " ms");
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
        }
    }

    /**
     * Main thread: ends the renderer process of w. A page that never lets go of its thread (a script loop) keeps the shared renderer busy after its WebView is destroyed, so the wipe page of the next
     * attempt, in a fresh WebView, would never load; the process is killed so that a retry starts with a healthy one.
     */
    private static void terminateRenderer(WebView w) {
        try {
            android.webkit.WebViewRenderProcess process = w.getWebViewRenderProcess();
            Log.w(TAG, "renderer process " + (process == null ? "not terminable" : process.terminate() ? "terminated" : "not terminated"));
        } catch (RuntimeException failed) {
            Log.w(TAG, "renderer process: " + failed);
        }
    }

    /** Any thread: the unconfirmed wipe ran in a renderer that may be stuck; ends it (see {@link #terminateRenderer}). Posted, so it works with the cleanup's time spent. */
    private void killRenderer() {
        main.post(new Runnable() { @Override public void run() { if (web != null) terminateRenderer(web); } });
    }

    /** Main thread: closes the page and clears what pages stored. */
    private void wipe() {
        if (web != null) { web.stopLoading(); web.clearCache(true); web.destroy(); web = null; }
        CookieManager.getInstance().removeAllCookies(null);
        CookieManager.getInstance().flush();
        WebStorage.getInstance().deleteAllData();
        WebViewDatabase.getInstance(context).clearHttpAuthUsernamePassword();
    }

    /**
     * Worker thread: as resetOnMain, after wiping Cache Storage (and any service-worker registration) of every origin the browser showed:
     * WebStorage.deleteAllData leaves Cache Storage (measured on the tablet: a same-origin page of the next session still found its cache).
     * Each origin gets a synthetic page of our own at WIPE_PATH (served by intercept, no network) whose script deletes them.
     */
    private void resetFully() { resetFully(false); }

    private void resetFully(boolean charged) { resetFully(charged, false); }

    /**
     * Under {@link #busy}. {@code charged}: the reset runs inside the deadline of the call that needs it (the wipe before a page is drawn), not in a budget of its own. A wipe that failed once (the browser is
     * {@link #tainted}) is not tried again, every later reset only closes the page, except with {@code retry} (an agent's call, {@link #retryCleanup}): then a CLEANUP taint is wiped again and cleared
     * when every origin is confirmed wiped and forgotten and the page is closed.
     */
    private void resetFully(boolean charged, boolean retry) {
        long saved = charged ? deadline : cleanupBudget();
        try {
            java.util.List<String> origins = inventory.snapshot();
            boolean clean = taint == Taint.NONE || (retry && taint == Taint.CLEANUP);
            if (!origins.isEmpty() && clean) {
                wiping = true;
                try {
                    final int w = Math.round(390 * density()), h = Math.round(844 * density());
                    final boolean fresh = retry; // a retry never reuses the WebView of the failed cleanup (its renderer may be stuck on that page)
                    onMain(new Job() { @Override public void run() throws Exception {
                        if (fresh && web != null) { web.stopLoading(); web.destroy(); web = null; }
                        if (web == null) web = create();
                        place(w, h);
                    } });
                    for (String origin : origins) {
                        String title = "";
                        wipeStarted = wipeFinished = false;
                        lastBlocked = null;
                        if (expired()) { Log.w(TAG, "wipe out of time before " + origin); taint(Taint.CLEANUP); clean = false; break; }
                        try {
                            navigate(origin + WIPE_PATH);
                            for (int i = 0; i < 50 && !expired() && !(title = eval("document.title")).equals("wiped") && !title.equals("failed"); i++) Thread.sleep(100);
                        } catch (Exception skipped) {
                            Log.w(TAG, "wipe " + origin + ": " + skipped);
                        }
                        if (!"wiped".equals(title)) {
                            Log.w(TAG, "wipe not confirmed for " + origin + " (page started " + wipeStarted + ", finished " + wipeFinished + ", blocked " + (lastBlocked != null) + ", title '" + title + "')");
                            killRenderer();
                            taint(Taint.CLEANUP);
                            clean = false;
                            break; // the renderer is gone: the other origins cannot be wiped in this WebView; the retry starts fresh
                        }
                    }
                } catch (Exception error) {
                    Log.w(TAG, "wipe: " + error);
                    killRenderer();
                    taint(Taint.CLEANUP);
                    clean = false;
                } finally {
                    wiping = false;
                }
            }
            if (clean && !inventory.forget(origins)) { Log.w(TAG, "origin inventory: cannot write " + inventory.file()); taint(Taint.INVENTORY); clean = false; }
            boolean closed = resetNow();
            if (retry && clean && closed) untaintCleanup();
        } finally {
            deadline = saved;
        }
    }

    /** Under {@link #busy}, an agent's call (no deadline), before it serves anything: tries the cleanup that failed again, within {@link #RETRY_CLEANUP_MILLIS}. At most once per call. */
    private void retryCleanup() {
        Log.w(TAG, "an earlier cleanup was not confirmed; trying it again for this call");
        long saved = deadline;
        deadline = System.nanoTime() + RETRY_CLEANUP_MILLIS * 1_000_000L;
        try {
            resetFully(true, true);
        } finally {
            deadline = saved;
        }
        Log.w(TAG, taint == Taint.NONE ? "cleanup confirmed on retry; the browser is open again" : "cleanup not confirmed on retry; the browser stays closed (" + taint + ")");
    }

    /** Closes the page and forgets everything a page may have stored, within {@link #CLEANUP_MILLIS} when it is the phone's page or a call with a deadline. */
    private void resetOnMain() {
        long saved = cleanupBudget();
        java.util.function.BooleanSupplier phone = wanted;
        wanted = null; // the cleanup of a page goes on whether or not the phone is still waiting
        try { resetNow(); } finally { deadline = saved; wanted = phone; }
    }

    /** The time the wipe of a page drawn for the phone, and the closing of its WebView, may take in all; a cleanup that is not confirmed in it closes the browser (fail closed). */
    private static final long CLEANUP_MILLIS = 8_000;

    /**
     * Under {@link #busy}: gives the cleanup its own {@link #CLEANUP_MILLIS} (the call's own deadline may be spent already, and a page that ran out of time still has to be wiped)
     * when the session is the phone's page or a call that had a deadline, and returns the deadline to restore. An agent's call keeps no deadline.
     */
    private long cleanupBudget() {
        long saved = deadline;
        if (saved != 0 || viewing()) deadline = System.nanoTime() + CLEANUP_MILLIS * 1_000_000L;
        return saved;
    }

    private boolean expired() {
        long limit = deadline;
        return limit != 0 && System.nanoTime() - limit >= 0;
    }

    private boolean resetNow() {
        boolean closed = true;
        try {
            onMain(new Job() {
                @Override public void run() throws Exception {
                    pageOpen = false;
                    clearPage();
                    liveSmall = null;
                    liveRow = null;
                    lastJpeg = null;
                    clearTapMaps();
                    if (web != null) {
                        web.stopLoading();
                        web.clearCache(true);
                        web.destroy();
                        web = null;
                    }
                    CookieManager.getInstance().removeAllCookies(null);
                    CookieManager.getInstance().flush();
                    WebStorage.getInstance().deleteAllData();
                    WebViewDatabase.getInstance(context).clearHttpAuthUsernamePassword();
                }
            });
        } catch (Exception error) {
            Log.w(TAG, "reset: " + error + "; the page is destroyed and the browser closed for later calls");
            taint(Taint.CLEANUP); // what the page stored could not be cleared in time: closed until an agent's next call clears it
            closed = false;
            destroyNow();
        }
        previewRoot = null;
        viewSource = null;
        clearVerdicts();
        loadedOnce = false;
        loadW = loadH = 0;
        return closed;
    }

    // ---------------------------------------------------------------------------------------------------------------- threads

    private interface Job { void run() throws Exception; }

    /**
     * Runs job on the main thread and waits for it (MAIN_MILLIS at most, and for a call with a {@link #deadline} no longer than what is left of it, so a call that is out of time
     * posts nothing); its exception is rethrown here. A job that did not start when the wait ended is cancelled: it never runs later, over a page another call has since opened.
     */
    private void onMain(final Job job) throws Exception {
        if (Looper.myLooper() == Looper.getMainLooper()) { job.run(); return; }
        long wait = MAIN_MILLIS;
        long limit = deadline;
        if (limit != 0) {
            wait = Math.min(wait, (limit - System.nanoTime()) / 1_000_000L);
            if (wait <= 0) throw new Refusal("The page took too long to draw.");
            if (gone()) throw new Refusal("The phone stopped waiting for the page.");
        }
        postAndWait(job, wait, limit != 0 ? "The page took too long to draw." : "The browser did not answer within 20 s.");
    }

    /** Posts job to the main thread and waits for it at most {@code wait} ms; {@code lateMessage} is the refusal when it did not finish in time (a job that had not started is then cancelled). */
    private void postAndWait(final Job job, long wait, String lateMessage) throws Exception {
        final Throwable[] failure = new Throwable[1];
        final CountDownLatch done = new CountDownLatch(1);
        final AtomicBoolean claimed = new AtomicBoolean(); // whoever sets it first: the main thread (runs the job) or the timed-out waiter (cancels it)
        main.post(new Runnable() {
            @Override public void run() {
                if (!claimed.compareAndSet(false, true)) return;
                try { job.run(); } catch (Throwable t) { failure[0] = t; } finally { done.countDown(); }
            }
        });
        if (!done.await(wait, TimeUnit.MILLISECONDS)) {
            claimed.compareAndSet(false, true);
            throw new Refusal(lateMessage);
        }
        if (failure[0] instanceof Exception) throw (Exception) failure[0];
        if (failure[0] != null) throw new RuntimeException(failure[0]);
    }

    private static boolean await(CountDownLatch latch, long millis) throws InterruptedException {
        return latch.await(millis, TimeUnit.MILLISECONDS);
    }

    // ---------------------------------------------------------------------------------------------------------------- the phone's live view (7 December 2026)

    /** The width of a live picture in pixels; the height follows the page's shape. */
    private static final int LIVE_WIDTH = 780, LIVE_JPEG_QUALITY = 70;
    /** A frame's or an input step's wait for the main thread, the page's answer about its focused field, and how long the live pictures' buffers are kept after the last frame. */
    private static final long LIVE_MAIN_MILLIS = 5_000, LIVE_ACTIVE_MILLIS = 1_500, LIVE_FREE_MILLIS = 30_000;
    /** The gap between keep-alive spaces to every accepted agent connection while a phone holds the page (pba-browser reads with a 150 s timeout per step), and the slice a call waits at the gate between looks at whether its caller is still there. */
    private static final long KEEPALIVE_MILLIS = 20_000;
    private static final String IDLE_CALLER = "\0idle";
    private static final java.util.List<String> KEYS = java.util.Arrays.asList("Enter", "Backspace", "Tab", "Escape", "Back", "Reload");
    /** The broker's ear for holds that end on their own; set once at wiring ({@link Live#listen}), kept across a restart of the host. */
    private static volatile AcpBrowserLive.Released externalListener;
    private static AcpBrowserLive liveInstance;

    /** The live view's side of {@link AcpBrowserLive}, one per process (docs/BROWSER.md "Live view and taking the page over"). Needs no context of its own: a page exists only once a session has started the host. */
    static synchronized AcpBrowserLive live(Context context) {
        if (liveInstance == null) liveInstance = new Live();
        return liveInstance;
    }

    /**
     * Called by the gate when a hold ends, on the thread that ended it and after the gate's own lock is let go: a different picture to show, the idle time starts again, and the broker hears of it before the call that ended the
     * hold returns, so its log reads in the order the transitions happened. What is reported under {@link #busy} (an input's lease renewal) waits until {@link #liveInput} has let go of it. The main thread never ends a hold ({@link #leaseTick}).
     */
    private void onReleased(String sessionId, String client, String why) {
        afterCall();
        if (busy.isHeldByCurrentThread()) deferredReleases.add(new String[] {sessionId, client, why});
        else tell(sessionId, client, why);
    }

    private void tell(String sessionId, String client, String why) {
        AcpBrowserLive.Released listener = externalListener;
        if (listener == null) return;
        try { listener.released(sessionId, client, why); } catch (RuntimeException error) { Log.w(TAG, "release listener: " + error); }
    }

    /** Looks for a hold that lapsed with nobody asking, and again when the next lapse is due. It runs on the main thread only to hand the look to the keep-alive thread: the broker's listener must not run on the UI thread. */
    private final Runnable leaseTick = new Runnable() {
        @Override public void run() {
            final Runnable self = this;
            pinger.execute(new Runnable() {
                @Override public void run() {
                    hold.tick();
                    long left = hold.millisToExpiry();
                    if (left >= 0) main.postDelayed(self, left + 50);
                }
            });
        }
    };

    /** Main thread: lets go of the picture buffers when no frame was asked for a while. */
    private final Runnable freeLive = new Runnable() {
        @Override public void run() { liveSmall = null; liveRow = null; lastJpeg = null; }
    };

    static final class Live implements AcpBrowserLive {
        private static BrowserHost host() {
            synchronized (BrowserHost.class) { return instance; }
        }

        private static BrowserHost need() throws Failed {
            BrowserHost host = host();
            if (host == null) throw new Failed(404, "no_page", "This task has no page open in the browser.");
            return host;
        }

        /** For the lab: how the last input was delivered ("tap native", "scroll script"); never the text. */
        String pathOfLastInput() {
            BrowserHost host = host();
            return host == null ? "" : host.lastInputPath;
        }

        @Override public State state(String sessionId) {
            BrowserHost host = host();
            return host == null ? null : host.liveState(sessionId);
        }

        @Override public Frame frame(String sessionId, long since, String client) throws Failed { return need().liveFrame(sessionId, since, client); }

        @Override public State hold(String sessionId, String client, String name, long deadlineNanos) throws Failed { return need().liveHold(sessionId, client, name, deadlineNanos); }

        @Override public State release(String sessionId, String client) throws Failed {
            BrowserHost host = host();
            return host == null ? new State() : host.liveRelease(sessionId, client);
        }

        @Override public long input(String sessionId, String client, Input input, long deadlineNanos) throws Failed { return need().liveInput(sessionId, client, input, deadlineNanos); }

        @Override public void ended(String sessionId) {
            BrowserHost host = host();
            if (host == null) return;
            host.hold.ended(sessionId);
        }

        @Override public void listen(Released released) { externalListener = released; }
    }

    /** Whether the session's page is open in the browser as things stand (cheap: no main-thread call). */
    private boolean hasPage(String id) {
        return id != null && id.equals(session) && pageOpen && !wiping && !tainted() && LIVE.containsKey(id);
    }

    private void requireLive(String id) throws AcpBrowserLive.Failed {
        if (tainted()) throw new AcpBrowserLive.Failed(501, "browser_unavailable", closedMessage());
        if (!hasPage(id)) throw new AcpBrowserLive.Failed(404, "no_page", "This task has no page open in the browser.");
    }

    private AcpBrowserLive.State stateFor(String id, BrowserHold.Holder holder) {
        AcpBrowserLive.State state = new AcpBrowserLive.State();
        state.version = version.get();
        if (hasPage(id)) {
            BrowserRules.PageMeta meta = page.forSession(id);
            state.url = meta.url;
            state.title = meta.title;
        }
        if (holder != null && holder.session.equals(id)) {
            state.state = "held";
            state.holderClient = holder.client;
            state.holderName = holder.name;
            state.holderSince = holder.sinceWall / 1000.0;
            state.leaseExpires = holder.expiresWall / 1000.0;
        } else if (id != null && id.equals(runningCaller)) {
            state.state = "agent";
        }
        return state;
    }

    private AcpBrowserLive.State liveState(String id) {
        return hasPage(id) ? stateFor(id, hold.holder()) : null;
    }

    // ---- a frame

    /** What the main thread hands back for one frame. */
    private static final class LiveDraw {
        Bitmap small;
        long pixels, version;
        int cssWidth, cssHeight;
        String url, title;
        volatile int active;
        boolean changed;
        volatile TapMap map;
        final CountDownLatch latch = new CountDownLatch(1);
    }

    /** A JavaScript function expression: whether an element's autocomplete attribute has, as any of its space-separated tokens (lower-cased), the name of a secret or a card's number. Such a field is never typed into, like a password field. */
    private static final String SECRET_FIELD_JS = "function(e){try{return String(e.getAttribute('autocomplete')||'').toLowerCase().split(/\\s+/).some(function(t){"
        + "return /^(one-time-code|current-password|new-password|cc-number|cc-csc|cc-exp|cc-exp-month|cc-exp-year)$/.test(t);});}catch(x){return false;}}";
    /** The same, called on the script's {@code e}. */
    private static final String SECRET_FIELD = "(" + SECRET_FIELD_JS + ")(e)";

    /** 0: nothing to type into is focused; 1: a field that takes text; 2: a password field, or a field whose autocomplete names a password, a one-time code or a card (the phone shows it masked and does not enable its box). */
    private static final String ACTIVE_JS = "(function(){try{var e=document.activeElement;if(!e||e===document.body||e===document.documentElement)return 0;"
        + "var t=(e.tagName||'').toLowerCase();if(e.disabled||e.readOnly)return 0;if(" + SECRET_FIELD + ")return 2;"
        + "if(t=='input'){var y=(e.type||'text').toLowerCase();if(y=='password')return 2;"
        + "return /^(text|search|email|url|tel|number|date|datetime-local|month|week|time)$/.test(y)?1:0;}"
        + "return (t=='textarea'||e.isContentEditable)?1:0;}catch(x){return 0;}})()";

    // ---- the tap check: is the control under the finger the one the phone saw?

    /** Within this many CSS px a control's edge, or the page's scroll position, counts as not moved. */
    private static final double TAP_SLACK = 4;
    /** How many published pictures' tap maps are kept. */
    private static final int TAP_MAPS = 8;

    /** A control the page showed, as the page numbered it ({@link #TARGET_PRELUDE}) with its rectangle clipped to the viewport (CSS px). */
    private static final class Target {
        final long id, p; // p: the id of the nearest mapped interactive ancestor of the element, 0 for none
        final double l, t, r, b;

        Target(JSONObject json) throws JSONException {
            id = json.getLong("id");
            p = json.optLong("p");
            l = json.getDouble("l");
            t = json.getDouble("t");
            r = l + json.getDouble("w");
            b = t + json.getDouble("h");
        }

        boolean holds(double x, double y) { return x >= l && x <= r && y >= t && y <= b; }

        /** The same element, and none of its edges moved by more than {@link #TAP_SLACK}. */
        boolean sameAs(Target other) {
            return id == other.id && Math.abs(l - other.l) <= TAP_SLACK && Math.abs(t - other.t) <= TAP_SLACK && Math.abs(r - other.r) <= TAP_SLACK && Math.abs(b - other.b) <= TAP_SLACK;
        }
    }

    /** What the page's interactive elements looked like when a picture was drawn ({@link #MAP_JS}): its address, its scroll position and the visible controls. */
    private static final class TapMap {
        final String url;
        final double scrollX, scrollY;
        final Target[] targets;
        final Map<Long, Long> parents = new HashMap<Long, Long>(); // id → the id of its nearest mapped interactive ancestor (0: none)

        TapMap(JSONObject json) throws JSONException {
            url = json.getString("url");
            scrollX = json.getDouble("scrollX");
            scrollY = json.getDouble("scrollY");
            JSONArray list = json.getJSONArray("targets");
            targets = new Target[list.length()];
            for (int i = 0; i < targets.length; i++) {
                targets[i] = new Target(list.getJSONObject(i));
                parents.put(targets[i].id, targets[i].p);
            }
        }

        /**
         * The control under the point as the map has it, or null when no mapped rectangle holds the point. Several may hold it; they must form one chain of ancestors in the page's own tree (a control and the controls it wraps,
         * whatever their sizes: an {@code a} around a {@code button} of the same size), and the innermost is the answer. Holders that are not ancestors of one another (siblings, stacked buttons) cannot say which control was
         * under the finger: the tap is refused.
         */
        Target at(double x, double y) throws AcpBrowserLive.Failed {
            List<Target> held = new ArrayList<Target>();
            for (Target target : targets) if (target.holds(x, y)) held.add(target);
            if (held.isEmpty()) return null;
            for (Target inner : held) {
                boolean deepest = true;
                for (Target other : held) if (other.id != inner.id && !isAncestor(other.id, inner.id)) { deepest = false; break; }
                if (deepest) return inner;
            }
            throw staleFrame();
        }

        private boolean isAncestor(long ancestor, long id) {
            Long up = parents.get(id);
            for (int i = 0; up != null && up != 0 && i < targets.length; i++) {
                if (up == ancestor) return true;
                up = parents.get(up);
            }
            return false;
        }
    }

    /** The tap maps of the last {@link #TAP_MAPS} pictures published to the phone, by picture version (oldest first); guarded by itself. Cleared when a page starts and when the browser resets. */
    private final LinkedHashMap<Long, TapMap> tapMaps = new LinkedHashMap<Long, TapMap>() {
        @Override protected boolean removeEldestEntry(Map.Entry<Long, TapMap> eldest) { return size() > TAP_MAPS; }
    };

    private void rememberTapMap(long forVersion, TapMap map) {
        if (map == null) return;
        synchronized (tapMaps) { tapMaps.put(forVersion, map); }
    }

    private void clearTapMaps() {
        synchronized (tapMaps) {
            tapMaps.clear();
            pageGen++; // a new page (or a reset): taps that started on the old one record nothing, and native taps are tried again
            strikes = 0;
            scriptTaps = false;
        }
    }

    /**
     * The page-side words of the tap check, shared by {@link #MAP_JS} and {@link #hitScript}: what counts as an interactive element; a number for each, kept in a WeakMap of the document (a new document numbers anew,
     * from a random start, so two documents' numbers do not meet); and the part of a rectangle inside the viewport, in CSS px to a tenth.
     */
    private static final String TARGET_PRELUDE = "var S='a,button,input,select,textarea,summary,label,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[onclick],[contenteditable=true]',W=window,"
        + "ids=W.__pbaIds||(W.__pbaIds=new WeakMap());if(!W.__pbaNext)W.__pbaNext=Math.floor(Math.random()*1e6)*1000;"
        + "function idOf(e){var n=ids.get(e);if(!n){n=++W.__pbaNext;ids.set(e,n);}return n;}"
        + "function clip(r){var l=Math.max(0,r.left),t=Math.max(0,r.top),x=Math.min(W.innerWidth,r.right),y=Math.min(W.innerHeight,r.bottom);"
        + "return x-l>=1&&y-t>=1?{l:Math.round(l*10)/10,t:Math.round(t*10)/10,w:Math.round((x-l)*10)/10,h:Math.round((y-t)*10)/10}:null;}";

    /** The page's interactive elements for a picture: its address, its scroll position and up to 300 visible ones (a fragment of an element that wraps counts apart), each with the page's number, its clipped rectangle and {@code p}, the number of its nearest ancestor that is in the map too (0: none). */
    private static final String MAP_JS = "(function(){try{" + TARGET_PRELUDE
        + "var out=[],els=document.querySelectorAll(S),inMap=new WeakSet();"
        + "for(var i=0;i<els.length&&out.length<300;i++){var e=els[i],rs=e.getClientRects(),ok=null,p=0;"
        + "for(var j=0;j<rs.length&&j<4&&out.length<300;j++){var c=clip(rs[j]);if(!c)continue;"
        + "if(ok===null){var st=getComputedStyle(e);ok=st.visibility!='hidden'&&st.pointerEvents!='none';"
        + "if(ok){inMap.add(e);var a=e.parentElement;while(a&&!inMap.has(a))a=a.parentElement;p=a?idOf(a):0;}}"
        + "if(ok){c.id=idOf(e);c.p=p;out.push(c);}}}"
        + "return {url:location.href,scrollX:W.scrollX,scrollY:W.scrollY,targets:out};}catch(x){return null;}})()";

    /** One question to the page per frame: the kind of focused field ({@link #ACTIVE_JS}) and the tap map ({@link #MAP_JS}). */
    private static final String LIVE_PROBE_JS = "(function(){var a=" + ACTIVE_JS + ",m=" + MAP_JS + ";return {a:a,m:m};})()";

    /** The page as it is now at a tap's point (fractions of the picture): its address, its scroll position, the point in CSS px and the interactive element under it (the nearest ancestor of what is hit that {@link #TARGET_PRELUDE} counts), or null. */
    private static String hitScript(double fx, double fy) {
        return "(function(fx,fy){try{" + TARGET_PRELUDE
            + "var x=fx*(W.innerWidth-1),y=fy*(W.innerHeight-1),el=document.elementFromPoint(x,y),hit=null;"
            + "while(el&&el.nodeType==1){if(el.matches(S)){hit=el;break;}el=el.parentElement;}"
            + "var t=null;if(hit){var rs=hit.getClientRects(),best=null,area=1e18;"
            + "for(var j=0;j<rs.length&&j<4;j++){var c=clip(rs[j]);if(c&&x>=c.l&&x<=c.l+c.w&&y>=c.t&&y<=c.t+c.h&&c.w*c.h<area){best=c;area=c.w*c.h;}}"
            + "t=best||clip(hit.getBoundingClientRect())||{l:0,t:0,w:0,h:0};t.id=idOf(hit);}"
            + "return {url:location.href,scrollX:W.scrollX,scrollY:W.scrollY,x:x,y:y,t:t};}catch(e){return null;}})(" + fx + "," + fy + ")";
    }

    /**
     * The page as it is now, drawn read-only on the main thread beside whatever the worker is doing (no load, no resize, no reset; never through the previewer). The browser's own lock
     * is not taken: every use of the WebView is a main-thread job, a frame is one such job (it checks the session and draws in one step), so it sees a page between two steps of an agent's
     * call, never half of one; taking the lock would make the picture wait for a call that may last 30 s. One frame at a time ({@link #liveLock}): the buffers are shared.
     */
    private AcpBrowserLive.Frame liveFrame(final String id, long since, String client) throws AcpBrowserLive.Failed {
        requireLive(id);
        if (client != null && !client.isEmpty()) hold.renew(id, client);
        try {
            if (!liveLock.tryLock(LIVE_MAIN_MILLIS, TimeUnit.MILLISECONDS)) throw new AcpBrowserLive.Failed(504, "page_timeout", "The page is being drawn for another request.");
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            throw new AcpBrowserLive.Failed(504, "page_timeout", "Interrupted.");
        }
        try {
            final LiveDraw draw = new LiveDraw();
            try {
                postAndWait(new Job() { @Override public void run() throws Exception { drawLive(id, draw); } }, LIVE_MAIN_MILLIS, "The page did not draw in time.");
                draw.latch.await(LIVE_ACTIVE_MILLIS, TimeUnit.MILLISECONDS); // if the page is busy, send its picture but don't enable typing
            } catch (AcpBrowserLive.Failed failed) {
                throw failed;
            } catch (InterruptedException stop) {
                Thread.currentThread().interrupt();
                throw new AcpBrowserLive.Failed(504, "page_timeout", "Interrupted.");
            } catch (Exception broken) {
                throw new AcpBrowserLive.Failed(504, "page_timeout", broken instanceof Refusal ? broken.getMessage() : "The page could not be drawn: " + broken.getClass().getSimpleName());
            }
            requireLive(id);
            int active = draw.active;
            long current = noteDraw(draw);
            boolean changed = draw.changed;
            AcpBrowserLive.Frame frame = new AcpBrowserLive.Frame();
            frame.version = current;
            frame.state = stateFor(id, hold.holder());
            if (!changed && since == current) {
                frame.unchanged = true;
                return frame;
            }
            rememberTapMap(current, draw.map); // the picture the phone is about to see: a tap on it is judged against this
            byte[] bytes = lastJpeg;
            if (bytes == null || jpegPixels != draw.pixels) {
                ByteArrayOutputStream jpeg = new ByteArrayOutputStream(64 * 1024);
                if (!draw.small.compress(Bitmap.CompressFormat.JPEG, LIVE_JPEG_QUALITY, jpeg)) throw new AcpBrowserLive.Failed(501, "browser_unavailable", "The page's picture could not be encoded.");
                bytes = jpeg.toByteArray();
                requireLive(id);
                lastJpeg = bytes;
                jpegPixels = draw.pixels;
            }
            frame.jpeg = bytes;
            frame.width = draw.small.getWidth();
            frame.height = draw.small.getHeight();
            frame.cssWidth = draw.cssWidth;
            frame.cssHeight = draw.cssHeight;
            frame.url = draw.url;
            frame.title = draw.title;
            frame.editable = active == 1; // takeover does not accept input into password fields
            frame.password = active == 2;
            return frame;
        } finally {
            liveLock.unlock();
        }
    }

    /**
     * Under {@link #liveLock}: the version of a picture just drawn. Its signature (the pixels' hash, the address, the title, the kind of focused field, the viewport) is compared with the last one seen, and a different one bumps the shared
     * version: the phone's {@code since} then differs and it gets the new picture, while an unchanged one is answered without a picture. {@code draw.changed} says whether it differed. A tap is not judged by this version (an animation
     * changes it at every draw): see {@link #checkTapTarget}.
     */
    private long noteDraw(LiveDraw draw) {
        long signature = draw.pixels * 31 + draw.url.hashCode();
        signature = ((signature * 31 + draw.title.hashCode()) * 31 + draw.active) * 31 + draw.cssWidth;
        signature = signature * 31 + draw.cssHeight;
        draw.changed = signature != lastSignature;
        long current = draw.version;
        // A draw that raced with navigation or input must not claim the newer version. The next draw will see it.
        if (draw.changed && version.compareAndSet(current, current + 1)) current++;
        lastSignature = signature;
        return current;
    }

    /** Main thread: the page into the shared buffers, scaled to {@link #LIVE_WIDTH}, and a hash of it; starts the question about the focused field and the page's interactive elements. */
    private void drawLive(String id, final LiveDraw draw) throws Exception {
        if (tainted()) throw new AcpBrowserLive.Failed(501, "browser_unavailable", closedMessage());
        if (web == null || !hasPage(id) || devW <= 0 || devH <= 0) throw new AcpBrowserLive.Failed(404, "no_page", "This task has no page open in the browser.");
        String url = web.getUrl();
        if (url == null) throw new AcpBrowserLive.Failed(404, "no_page", "This task has no page open in the browser.");
        long atDraw = version.get();
        WebView view = web;
        int w = devW, h = devH, sh = Math.max(1, Math.round((float) h * LIVE_WIDTH / w));
        if ((long) LIVE_WIDTH * sh > BrowserRules.MAX_BITMAP_PIXELS) throw new AcpBrowserLive.Failed(501, "browser_unavailable", "The page is too big to show here.");
        if (liveSmall == null || liveSmall.getHeight() != sh) liveSmall = Bitmap.createBitmap(LIVE_WIDTH, sh, Bitmap.Config.ARGB_8888);
        liveSmall.eraseColor(Color.WHITE);
        Canvas canvas = new Canvas(liveSmall);
        canvas.scale((float) LIVE_WIDTH / w, (float) sh / h);
        view.draw(canvas);
        if (liveRow == null) liveRow = new int[LIVE_WIDTH];
        long hash = 0xcbf29ce484222325L ^ sh;
        for (int y = 0; y < sh; y++) {
            liveSmall.getPixels(liveRow, 0, LIVE_WIDTH, 0, y, LIVE_WIDTH, 1);
            for (int x = 0; x < LIVE_WIDTH; x++) hash = (hash ^ liveRow[x]) * 0x100000001b3L;
        }
        draw.small = liveSmall;
        draw.pixels = hash;
        float density = density();
        draw.cssWidth = Math.round(w / density);
        draw.cssHeight = Math.round(h / density);
        draw.url = phoneUrl(url);
        draw.title = phoneTitle(view.getTitle(), url);
        setPage(draw.url, draw.title);
        draw.version = atDraw;
        main.removeCallbacks(freeLive);
        main.postDelayed(freeLive, LIVE_FREE_MILLIS);
        view.evaluateJavascript(LIVE_PROBE_JS, new ValueCallback<String>() {
            @Override public void onReceiveValue(String value) {
                try {
                    JSONObject probe = new JSONObject(value);
                    int active = probe.optInt("a");
                    draw.active = active == 2 ? 2 : active == 1 ? 1 : 0;
                    JSONObject map = probe.optJSONObject("m");
                    if (map != null) draw.map = new TapMap(map);
                } catch (Exception unanswered) {
                    // A page that answers nothing usable: no typing is enabled, and no tap on this picture can be judged (it is refused).
                } finally {
                    draw.latch.countDown();
                }
            }
        });
    }

    /** The address the phone shows: a page of the task's own folder by its path in the folder, any other page as it is. */
    private String phoneUrl(String url) {
        if (url == null) return "";
        String prefix = "https://" + previewHost + "/";
        if (url.startsWith(prefix)) return Uri.decode(url.substring(prefix.length()).replaceAll("[?#].*$", ""));
        return url;
    }

    private static String phoneTitle(String title, String url) {
        return title == null || title.isEmpty() || (url != null && url.endsWith(title)) ? "" : title;
    }

    // ---- taking the page and giving it back

    private AcpBrowserLive.State liveHold(final String id, String client, String name, long deadlineNanos) throws AcpBrowserLive.Failed {
        requireLive(id);
        long wait = Math.max(0, Math.min(20_000, (deadlineNanos - System.nanoTime()) / 1_000_000L));
        String shown = name == null ? "" : name;
        BrowserHold.Took took;
        try {
            took = hold.take(id, client, shown, wait, new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return hasPage(id); } });
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            throw new AcpBrowserLive.Failed(504, "busy_agent", "Interrupted.");
        }
        switch (took) {
            case TOOK:
                main.removeCallbacks(leaseTick);
                main.postDelayed(leaseTick, AcpBrowserLive.LEASE_MILLIS + 50);
                warmPress(deadlineNanos);
                break;
            case RENEWED:
                break;
            case OTHER:
                throw new AcpBrowserLive.Failed(409, "held", "Another phone has taken the page.");
            case BUSY:
                throw new AcpBrowserLive.Failed(504, "busy_agent", "The agent's browser call did not end in time; try again in a moment.");
            default:
                throw new AcpBrowserLive.Failed(404, "no_page", "This task has no page open in the browser.");
        }
        return stateFor(id, hold.holder());
    }

    /** Just after a phone took the page: one run of the press probe through the page's JavaScript, so the first real tap does not pay for a cold path inside its press budget. Its result and any failure are ignored; it ends by the call's time. */
    private void warmPress(long deadlineNanos) {
        try {
            if (!busy.tryLock(Math.max(0, Math.min(1_000, (deadlineNanos - System.nanoTime()) / 1_000_000L)), TimeUnit.MILLISECONDS)) return;
            try {
                deadline = deadlineNanos;
                eval(touchLanded(0.5, 0.5));
            } finally {
                deadline = 0;
                busy.unlock();
            }
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
        } catch (Exception ignored) {
            // a page that does not answer is found out by the phone's next call
        }
    }

    private AcpBrowserLive.State liveRelease(String id, String client) {
        hold.release(id, client);
        return stateFor(id, hold.holder());
    }

    // ---- input

    private static AcpBrowserLive.Failed bad(String why) { return new AcpBrowserLive.Failed(400, "bad_input", why); }

    private static boolean fraction(double d) { return d >= 0 && d <= 1; }

    private static void checkInput(AcpBrowserLive.Input in) throws AcpBrowserLive.Failed {
        if (in == null || in.type == null) throw bad("The input has no type.");
        switch (in.type) {
            case "tap":
                if (!fraction(in.x) || !fraction(in.y)) throw bad("x and y are fractions from 0 to 1.");
                break;
            case "scroll":
                if (!fraction(in.x) || !fraction(in.y) || !(in.dx >= -10 && in.dx <= 10) || !(in.dy >= -10 && in.dy <= 10)) throw bad("A scroll starts at x, y (0 to 1) and moves dx, dy (at most 10 frames).");
                break;
            case "text":
                if (in.text == null || in.text.isEmpty() || in.text.length() > AcpBrowserLive.MAX_TEXT) throw bad("The text is 1 to " + AcpBrowserLive.MAX_TEXT + " characters.");
                break;
            case "key":
                if (in.key == null || !KEYS.contains(in.key)) throw bad("The key is Enter, Backspace, Tab, Escape, Back or Reload.");
                break;
            default:
                throw bad("The type is tap, scroll, text or key.");
        }
    }

    /**
     * One input from the holder. The calling thread waits for each main-thread step with a bound ({@link #deadline} is set to the call's, so every wait below ends by it); the browser's lock is
     * held for the whole input, so an agent call that gets in after the hold lapsed waits for the input to end (and an input that finds the lock taken, or the hold gone, is refused).
     */
    private long liveInput(String id, String client, AcpBrowserLive.Input in, long deadlineNanos) throws AcpBrowserLive.Failed {
        checkInput(in);
        requireLive(id);
        if (!hold.renew(id, client)) throw notHeld();
        long limit = deadlineNanos == 0 ? System.nanoTime() + 10_000_000_000L : deadlineNanos;
        boolean locked;
        try {
            locked = busy.tryLock(Math.max(0, Math.min(3_000, (limit - System.nanoTime()) / 1_000_000L)), TimeUnit.MILLISECONDS);
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            throw new AcpBrowserLive.Failed(504, "page_timeout", "Interrupted.");
        }
        if (!locked) {
            if (!hold.renew(id, client)) throw notHeld();
            throw new AcpBrowserLive.Failed(504, "page_timeout", "The browser is busy; try again.");
        }
        String path;
        long now;
        try {
            if (!hold.renew(id, client)) throw notHeld();
            requireLive(id);
            deadline = limit;
            rendererGone = false;
            path = performInput(in);
            lastInputPath = in.type + " " + path;
            now = version.incrementAndGet();
            afterCall();
        } catch (AcpBrowserLive.Failed failed) {
            throw failed;
        } catch (RendererGoneException gone) {
            throw new AcpBrowserLive.Failed(404, "no_page", "The page crashed the browser and was closed.");
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            throw new AcpBrowserLive.Failed(504, "page_timeout", "Interrupted.");
        } catch (Exception broken) {
            // The eval or the touch did not complete in time: a script it started may still run later, over whatever page is there by then. The page goes (the idle timer's reset) and the hold ends as "reset".
            resetAfterStuckInput(id, client);
            throw new AcpBrowserLive.Failed(504, "page_timeout", "The page did not answer in time; the browser closed it.");
        } finally {
            deadline = 0;
            List<String[]> late = deferredReleases.isEmpty() ? Collections.<String[]>emptyList() : new ArrayList<String[]>(deferredReleases);
            deferredReleases.clear();
            busy.unlock();
            for (String[] release : late) tell(release[0], release[1], release[2]); // after the browser's lock is let go, before the call returns or throws
        }
        hold.renew(id, client);
        return now;
    }

    private static AcpBrowserLive.Failed notHeld() { return new AcpBrowserLive.Failed(409, "not_held", "This phone does not hold the page."); }

    private static AcpBrowserLive.Failed staleFrame() { return new AcpBrowserLive.Failed(409, "stale_frame", "The page changed. Wait for the new picture and tap again."); }

    /**
     * Under {@link #busy}, right before a tap's first touch: is the control under the finger the one the phone saw? The picture is named by its version, and the host keeps the tap maps of the last {@link #TAP_MAPS}
     * pictures it published. No version (0), or one the host does not keep (too old, or from before the last navigation or reset), is refused. Then one script reads the page as it is now: its address, its scroll position
     * and the control under the point. A different address, a scroll of more than {@link #TAP_SLACK} CSS px, a control where there was none (or none where there was one), another control, or the same one with an edge moved
     * by more than that, is refused; so is a point that several overlapping controls hold without one wrapping the next ({@link TapMap#at}). A change of pixels alone (an animation, a caret) never refuses a tap. A script that fails or times out refuses it too: never dispatched blind.
     */
    private void checkTapTarget(AcpBrowserLive.Input in) throws InterruptedException, AcpBrowserLive.Failed {
        if (in.version < 1) throw staleFrame();
        TapMap seen;
        synchronized (tapMaps) { seen = tapMaps.get(in.version); }
        if (seen == null) throw staleFrame();
        try {
            JSONObject now = new JSONObject(eval(hitScript(in.x, in.y)));
            if (!seen.url.equals(now.getString("url")) || Math.abs(now.getDouble("scrollX") - seen.scrollX) > TAP_SLACK || Math.abs(now.getDouble("scrollY") - seen.scrollY) > TAP_SLACK) throw staleFrame();
            JSONObject under = now.optJSONObject("t");
            Target here = under == null ? null : new Target(under);
            Target there = seen.at(now.getDouble("x"), now.getDouble("y"));
            if (here == null ? there != null : (there == null || !there.sameAs(here))) throw staleFrame();
        } catch (InterruptedException stop) {
            throw stop;
        } catch (Exception failed) {
            throw staleFrame();
        }
    }

    /**
     * Under {@link #busy}: a phone's input did not complete in time, so a script it started may still run. The page is closed and wiped as the idle timer does ({@link #resetFully}), and the phone's hold ends as "reset" through the gate (its
     * listener tells the broker), so the agent's waiting calls go on against a browser with no page. The lease is renewed first: the reset may take longer than what is left of it, and the end should be reported as a reset, not as silence.
     */
    private void resetAfterStuckInput(String id, String client) {
        hold.renew(id, client);
        try {
            if (id.equals(session)) {
                resetFully();
                session = null;
            }
        } finally {
            version.incrementAndGet();
            hold.reset(id, client);
        }
    }

    /** Under {@link #busy}. Returns how it was delivered: "native" (touch events or the browser's own back and reload) or "script" (page events from JavaScript). */
    private String performInput(AcpBrowserLive.Input in) throws Exception {
        navigated = false;
        finished = new CountDownLatch(1);
        String path;
        switch (in.type) {
            case "tap":
                checkTapTarget(in);
                path = tap(in.x, in.y);
                break;
            case "scroll": path = scroll(in); break;
            case "text": path = typeText(in.text); break;
            default: path = key(in.key); break;
        }
        // Like an agent's click: a load the input started is waited for, and a redirect it set off to an address not checked yet is checked and followed (or refused: the page stays).
        if (navigated && deferred == null) await(finished, loadMillis()); // a deferral that stands already cancelled its load; this latch would never fall
        try {
            followDeferred(0);
        } catch (Refusal refused) {
            Log.i(TAG, "live input: a redirect was refused");
        }
        return path;
    }

    private int[] viewSize() throws Exception {
        final int[] size = new int[2];
        onMain(new Job() { @Override public void run() throws Exception { view(); size[0] = devW; size[1] = devH; } });
        if (size[0] <= 0 || size[1] <= 0) throw new RendererGoneException();
        return size;
    }

    private void touch(final int action, final float x, final float y) throws Exception {
        onMain(new Job() {
            @Override public void run() throws Exception {
                long now = SystemClock.uptimeMillis();
                if (action == MotionEvent.ACTION_DOWN) touchDown = now;
                MotionEvent event = MotionEvent.obtain(touchDown, now, action, x, y, 0);
                event.setSource(InputDevice.SOURCE_TOUCHSCREEN);
                try { view().dispatchTouchEvent(event); } finally { event.recycle(); }
            }
        });
    }

    /** Install a one-shot listener before the press. Only a trusted pointerdown can acknowledge it; it also keeps the event's target (see {@link #touchLanded}). */
    private static final String TOUCH_LISTEN_JS = "(function(){window.__pbaTap=0;window.__pbaTapTarget=null;"
        + "window.__pbaTapListener=function(e){if(e.isTrusted){window.__pbaTap=1;window.__pbaTapTarget=e.target;window.removeEventListener('pointerdown',window.__pbaTapListener,true);}};"
        + "window.addEventListener('pointerdown',window.__pbaTapListener,true);return 1;})()";
    private static final String TOUCH_CLEAR_JS = "window.removeEventListener('pointerdown',window.__pbaTapListener,true);";

    /**
     * Where the native press stands: 0 when no trusted pointerdown has arrived yet, 1 when it reached the control the DOM has under the point now, 2 when it reached something else. The compositor hit-tests a native touch against its own layout,
     * which can lag the DOM's in a WebView that is not attached (a control the page just moved gets the press at its old place). It reached the control if its target is the element at the point, or one wraps the other.
     */
    private static String touchLanded(double fx, double fy) {
        return "(function(fx,fy){try{var t=window.__pbaTapTarget;if(window.__pbaTap!==1)return 0;"
            + "var el=document.elementFromPoint(fx*(window.innerWidth-1),fy*(window.innerHeight-1));"
            + "return t&&el&&(t===el||t.contains(el)||el.contains(t))?1:2;}catch(e){return 2;}})(" + fx + "," + fy + ")";
    }

    /** A native press that has lasted this long (three quarters of Android's long-press time, which is 400 ms by default) is cancelled, not released: the probing between DOWN and UP must never turn a tap into a long press, which gives no click. */
    private static final long TAP_PRESS_MILLIS = ViewConfiguration.getLongPressTimeout() * 3 / 4;

    /**
     * Consecutive native presses that were not confirmed on the right control (none reached the page, one reached another control, or one came too late), whether taps of this page go by script only, and the page's generation
     * ({@link #clearTapMaps} bumps it). Written under the lock of {@link #tapMaps}.
     */
    private int strikes;
    private volatile boolean scriptTaps;
    private volatile long pageGen;

    /** A native press's outcome counts for the page its tap started on only: a navigation or reset in between (another generation) records nothing. */
    private void pressOutcome(long gen, boolean confirmed) {
        synchronized (tapMaps) {
            if (gen != pageGen) return;
            if (confirmed) strikes = 0;
            else if (++strikes >= 2 && !scriptTaps) {
                scriptTaps = true;
                Log.i(TAG, "native taps are not confirmed on this page: its taps go by script from now on");
            }
        }
    }

    /**
     * One tap, one mechanism. Native (the default): DOWN, then asking the page every ~30 ms where the press arrived; confirmed on the right control within {@link #TAP_PRESS_MILLIS}, or a load started: UP. Otherwise the press is
     * cancelled and the tap refused (409): nothing is replayed by script after a native press, whose pointerdown handlers may have run. Two such presses in a row switch the current page to script taps, which never
     * dispatch a MotionEvent; a new page (a navigation, a reset) gets native taps again.
     */
    private String tap(double fx, double fy) throws Exception {
        if (navigated || deferred != null) { // a navigation is pending: honor it, as an input does after it, and refuse this tap
            if (navigated && deferred == null) await(finished, loadMillis()); // a deferred address was cancelled before this latch existed: nothing would count it down
            try {
                followDeferred(0);
            } catch (Refusal refused) {
                Log.i(TAG, "live input: a redirect was refused");
            }
            throw new AcpBrowserLive.Failed(409, "stale_frame", "The page is changing. Look again and tap.");
        }
        long gen = pageGen;
        if (scriptTaps) return scriptTap(fx, fy);
        int[] size = viewSize();
        float x = (float) (fx * (size[0] - 1)), y = (float) (fy * (size[1] - 1));
        if (!"1".equals(eval(TOUCH_LISTEN_JS))) return scriptTap(fx, fy); // no press has been sent: a script's tap is the only one
        long down = SystemClock.uptimeMillis();
        touch(MotionEvent.ACTION_DOWN, x, y);
        String where = "0";
        while (!navigated && deferred == null) {
            where = eval(touchLanded(fx, fy));
            if (!"0".equals(where) || SystemClock.uptimeMillis() - down >= TAP_PRESS_MILLIS) break;
            Thread.sleep(waitMillis(30));
        }
        // A press that already started a load has acted. Otherwise it is a tap only if it reached the control the DOM has under the point, and is still short.
        if (navigated || deferred != null || ("1".equals(where) && SystemClock.uptimeMillis() - down < TAP_PRESS_MILLIS)) {
            pressOutcome(gen, true);
            touch(MotionEvent.ACTION_UP, x, y);
            Thread.sleep(waitMillis(120));
            return "native";
        }
        touch(MotionEvent.ACTION_CANCEL, x, y);
        pressOutcome(gen, false);
        throw new AcpBrowserLive.Failed(409, "stale_frame", "The tap did not go through. Look again and tap.");
    }

    /** The whole tap by script: pointerdown, mousedown, focus, pointerup, mouseup and click on the element at the point. */
    private String scriptTap(double fx, double fy) throws Exception {
        String result = eval("(function(fx,fy){try{" + TOUCH_CLEAR_JS
            + "var x=fx*(window.innerWidth-1),y=fy*(window.innerHeight-1);var el=document.elementFromPoint(x,y);if(!el)return 'none';var win=window;"
            + "while(el&&el.tagName=='IFRAME'){try{var r=el.getBoundingClientRect();x-=r.left;y-=r.top;var inner=el.contentDocument&&el.contentDocument.elementFromPoint(x,y);if(!inner)break;el=inner;win=el.ownerDocument.defaultView;}catch(e){break;}}"
            + "var o={bubbles:true,cancelable:true,composed:true,view:win,clientX:x,clientY:y,screenX:x,screenY:y,button:0,buttons:1,detail:1};"
            + "var p={bubbles:true,cancelable:true,composed:true,view:win,clientX:x,clientY:y,screenX:x,screenY:y,button:0,buttons:1,pointerId:1,pointerType:'touch',isPrimary:true,width:1,height:1,pressure:0.5};"
            + "var P=win.PointerEvent||PointerEvent,M=win.MouseEvent||MouseEvent;"
            + "el.dispatchEvent(new P('pointerdown',p));el.dispatchEvent(new M('mousedown',o));"
            + "var f=el.closest&&el.closest('input,textarea,select,button,a[href],summary,[contenteditable],[tabindex]');var lab=el.closest&&el.closest('label');if(!f&&lab&&lab.control)f=lab.control;"
            + "var a=document.activeElement;if(f&&f.focus)f.focus();else if(a&&a!==document.body&&a.blur)a.blur();"
            + "o.buttons=0;p.buttons=0;p.pressure=0;el.dispatchEvent(new P('pointerup',p));el.dispatchEvent(new M('mouseup',o));el.dispatchEvent(new M('click',o));return 'ok';}catch(e){return 'error';}})("
            + fx + "," + fy + ")");
        if ("error".equals(result)) throw bad("The page did not take the tap.");
        Thread.sleep(waitMillis(120));
        return "script";
    }

    private static String scrollState(double fx, double fy) {
        return "(function(fx,fy){var chain=[],el=document.elementFromPoint(fx*(window.innerWidth-1),fy*(window.innerHeight-1));"
            + "while(el){chain.push([el,el.scrollLeft,el.scrollTop]);el=el.parentElement;}var x=window.scrollX,y=window.scrollY;"
            + "window.__pbaMoved=function(){return x!==window.scrollX||y!==window.scrollY||chain.some(function(a){return a[0].scrollLeft!==a[1]||a[0].scrollTop!==a[2]});};return 1;})("
            + fx + "," + fy + ")";
    }

    /** Try a real drag; if it didn't move the scroll position, cancel it (no stray click) before using scrollBy. */
    private String scroll(AcpBrowserLive.Input in) throws Exception {
        int[] size = viewSize();
        float w = size[0] - 1, h = size[1] - 1;
        float sx = (float) (in.x * w), sy = (float) (in.y * h);
        float ex = sx - (float) (in.dx * size[0]), ey = sy - (float) (in.dy * size[1]);
        if (ex >= 0 && ex <= w && ey >= 0 && ey <= h && Math.hypot(ex - sx, ey - sy) >= 12 && "1".equals(eval(scrollState(in.x, in.y)))) {
            touch(MotionEvent.ACTION_DOWN, sx, sy);
            Thread.sleep(waitMillis(16));
            for (int i = 1; i <= 6; i++) {
                touch(MotionEvent.ACTION_MOVE, sx + (ex - sx) * i / 6f, sy + (ey - sy) * i / 6f);
                Thread.sleep(waitMillis(16));
            }
            Thread.sleep(waitMillis(120));
            boolean moved = "true".equals(eval("(function(){var check=window.__pbaMoved;delete window.__pbaMoved;return !!check&&check();})()"));
            touch(moved ? MotionEvent.ACTION_UP : MotionEvent.ACTION_CANCEL, ex, ey);
            if (moved) return "native";
        }
        String result = eval("(function(fx,fy,dx,dy){try{var W=window.innerWidth,H=window.innerHeight,mx=dx*W,my=dy*H;var el=document.elementFromPoint(fx*(W-1),fy*(H-1));"
            + "function can(e){var s=getComputedStyle(e),oy=s.overflowY,ox=s.overflowX;"
            + "var vy=my!=0&&(oy=='auto'||oy=='scroll'||oy=='overlay')&&e.scrollHeight>e.clientHeight&&(my>0?e.scrollTop+e.clientHeight<e.scrollHeight-1:e.scrollTop>0);"
            + "var vx=mx!=0&&(ox=='auto'||ox=='scroll'||ox=='overlay')&&e.scrollWidth>e.clientWidth&&(mx>0?e.scrollLeft+e.clientWidth<e.scrollWidth-1:e.scrollLeft>0);return vx||vy;}"
            + "while(el&&el!==document.body&&el!==document.documentElement){if(can(el)){el.scrollBy({left:mx,top:my,behavior:'instant'});return 'element';}el=el.parentElement;}"
            + "window.scrollBy({left:mx,top:my,behavior:'instant'});return 'window';}catch(e){return 'error';}})(" + in.x + "," + in.y + "," + in.dx + "," + in.dy + ")");
        if ("error".equals(result)) throw bad("The page did not take the scroll.");
        Thread.sleep(waitMillis(60));
        return "script";
    }

    /** A JavaScript string literal for s in plain ASCII (every other character as \\uXXXX): no text can end the literal early or run as code. */
    private static String jsString(String s) {
        StringBuilder out = new StringBuilder(s.length() + 2).append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c >= 0x20 && c < 0x7f) out.append(c);
            else out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
        }
        return out.append('"').toString();
    }

    /** Text at the caret of the focused field: insertText, else the value setter and an input event. Password, one-time-code and card fields (by type or by autocomplete), hidden and file fields stay off until personal logins are supported. */
    private String typeText(String text) throws Exception {
        String result = eval("(function(t){try{var e=document.activeElement;if(!e||e===document.body)return 'nofocus';"
            + "var tag=(e.tagName||'').toUpperCase(),ty=(e.type||'').toLowerCase();if((tag=='INPUT'&&/^(password|hidden|file)$/.test(ty))||" + SECRET_FIELD + ")return 'refused';"
            + "var ok=e.isContentEditable||tag=='TEXTAREA'||(tag=='INPUT'&&!/^(checkbox|radio|button|submit|reset|image|range|color|hidden|file)$/.test(ty));"
            + "if(!ok||e.disabled||e.readOnly)return 'nofocus';"
            + "if(document.execCommand&&document.execCommand('insertText',false,t))return 'exec';if(e.isContentEditable)return 'error';"
            + "var d=Object.getOwnPropertyDescriptor(tag=='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype,'value');if(!d||!d.set)return 'error';"
            + "var v=e.value,s=e.selectionStart,n=e.selectionEnd;if(s==null||n==null){s=n=v.length;}"
            + "d.set.call(e,v.slice(0,s)+t+v.slice(n));try{e.setSelectionRange(s+t.length,s+t.length);}catch(x){}"
            + "e.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:t}));return 'set';}catch(x){return 'error';}})(" + jsString(text) + ")");
        if ("nofocus".equals(result)) throw bad("No text field is focused on the page: tap one first.");
        if ("refused".equals(result)) throw bad("The browser does not type into password, one-time code, card or hidden fields.");
        if (!"exec".equals(result) && !"set".equals(result)) throw bad("The page's field did not take the text.");
        return "script";
    }

    /** Enter is a browser's implicit submission: in a form's field it clicks the form's default submit button (its click handlers run, and it submits unless they prevent it); requestSubmit() only when the form has none. */
    private String key(String key) throws Exception {
        if (key.equals("Back") || key.equals("Reload")) {
            final boolean back = key.equals("Back");
            onMain(new Job() {
                @Override public void run() throws Exception {
                    WebView view = view();
                    if (!back) view.reload();
                    else if (view.canGoBack()) view.goBack();
                }
            });
            Thread.sleep(waitMillis(150)); // time for the load to start, so the call waits for it afterwards
            return "native";
        }
        String result = eval("(function(k){try{var e=document.activeElement||document.body;var c={Enter:13,Backspace:8,Tab:9,Escape:27}[k];"
            + "var o={key:k,code:k,keyCode:c,which:c,bubbles:true,cancelable:true};"
            + "if((e.tagName=='IFRAME')||(e.tagName=='INPUT'&&/^(password|hidden|file)$/.test(e.type))||" + SECRET_FIELD + "||(e.shadowRoot&&e.shadowRoot.activeElement))return 'refused';"
            + "var go=e.dispatchEvent(new KeyboardEvent('keydown',o));"
            + "if(k=='Enter'){if(go&&e.dispatchEvent(new KeyboardEvent('keypress',o))){"
            + "var t=(e.tagName||'').toLowerCase(),y=(e.type||'').toLowerCase();"
            + "if(t=='textarea'){document.execCommand('insertLineBreak');}else if(e.isContentEditable){document.execCommand('insertParagraph');}"
            + "else if(t=='input'&&/^(button|submit|reset|image)$/.test(y)){e.click();}"
            + "else if(t=='input'||t=='select'){var f=e.form;if(f){var b=f.querySelector('button:not([type]):not([disabled]),button[type=submit]:not([disabled]),input[type=submit]:not([disabled]),input[type=image]:not([disabled])');"
            + "var n=f.querySelectorAll('input:not([type]),input[type=text],input[type=search],input[type=url],input[type=tel],input[type=email],input[type=password],input[type=number],input[type=date],input[type=month],input[type=week],input[type=time],input[type=datetime-local]').length;"
            + "if(b||n<=1){if(b){b.click();}else if(f.requestSubmit){f.requestSubmit();}else if(f.reportValidity()&&f.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))){HTMLFormElement.prototype.submit.call(f);}}}}"
            + "else if(t=='button'||t=='summary'||(t=='a'&&e.href)){e.click();}}}"
            + "else if(go&&k=='Backspace'){var t2=(e.tagName||'').toLowerCase();if(t2=='textarea'||e.isContentEditable||(t2=='input'&&!/^(password|hidden|file)$/.test(e.type)))document.execCommand('delete');}"
            + "else if(go&&k=='Tab'){var all=Array.prototype.filter.call(document.querySelectorAll('a[href],button,input,select,textarea,summary,[tabindex],[contenteditable=true]'),function(n){"
            + "var r=n.getBoundingClientRect(),s=getComputedStyle(n);return r.width>0&&r.height>0&&s.visibility!='hidden'&&!n.disabled&&n.type!='hidden'&&n.getAttribute('tabindex')!='-1';});"
            + "if(all.length){var i=all.indexOf(e);all[(i+1)%all.length].focus();}}"
            + "e.dispatchEvent(new KeyboardEvent('keyup',o));return 'ok';}catch(x){return 'error';}})(" + jsString(key) + ")");
        if ("refused".equals(result)) throw bad("This key is not sent to a password, one-time code, card, hidden or file field.");
        if (!"ok".equals(result)) throw bad("The page did not take the key.");
        if (key.equals("Enter")) Thread.sleep(waitMillis(150)); // a submit may start a load: let it start, so the call waits for it
        return "script";
    }
}
