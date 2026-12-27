package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.function.LongSupplier;

/**
 * The Linux mode watch's decisions, with no Android in them (so a plain JVM can test them with a fake clock and a stub
 * server; tests/LinuxModeWatchCheck.java). LinuxMode runs it: one probe at a time on its own thread, the notification, the
 * stored flag.
 *
 * The probe. Linux mode is agentd inside the Terminal app's VM, which the Terminal app's port forwarder publishes on
 * 127.0.0.1:8765. The app does not hold agentd's token (it stays inside the VM), so the probe sends an unauthenticated
 * GET /v1/health. agentd checks the token before it looks at the path (agentd.py: do_GET calls authorized() first, which
 * answers 401 {"error": "unauthorized"}), so a healthy agentd answers 401 and never runs the health handler. A status of
 * 401 (or 200) is "reachable". Everything else is "not reachable": the connection is refused (forwarder gone), is reset or
 * closed with no answer (forwarder up, VM or agentd down), hangs (no answer within the deadline), or answers something
 * that is not agentd's. A 503 is agentd's "no valid token" and counts as not reachable: no job could run there either.
 *
 * The rule. One failure is not enough (a blip, a VM that resumes): after a failure the next probe comes soon (RETRY_MS),
 * and two failures in a row make "unreachable". Steady state costs one probe every INTERVAL_MS. The notice is posted once
 * per outage (never again for the same one, even if the user swiped it away) and cleared when a probe answers again.
 *
 * Time here is the caller's schedule, not this class's: LinuxMode schedules on the monotonic clock, which stands still
 * while the CPU is suspended, so a suspended phone is not probed and the next probe runs after it wakes.
 */
final class LinuxModeWatch {
    static final String HOST = "127.0.0.1";
    static final int PORT = 8765;
    /** Between probes while Linux mode answers: a probe is a loopback connect and one small request, so this is about notice latency, not battery. */
    static final long INTERVAL_MS = 5 * 60_000L;
    /** Between probes after a failure, until one answers again: the second failure confirms the outage, and recovery clears the notice soon after the user's tap. */
    static final long RETRY_MS = 30_000L;
    static final int FAILURES_FOR_UNREACHABLE = 2;
    /** One probe, connect to last byte read. */
    static final int PROBE_TIMEOUT_MS = 5_000;

    enum State {
        OFF, UNKNOWN, REACHABLE, UNREACHABLE;
        String text() { return name().toLowerCase(java.util.Locale.ROOT); }
    }

    /** Which wording the user gets. NEVER_REACHABLE: not once since the watch was turned on. NOT_RUNNING: it answered before this boot, not since (the VM does not start after a restart until the Terminal app is opened). STOPPED: it answered during this boot. */
    enum Notice { NONE, NEVER_REACHABLE, NOT_RUNNING, STOPPED }

    /** What the caller must do with the notification after record(): nothing, post notice(), or remove it. */
    enum Act { NONE, POST, CLEAR }

    private static final byte[] REQUEST = ("GET /v1/health HTTP/1.0\r\nHost: " + HOST + ":" + PORT
        + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII);

    private final LongSupplier clock;
    private State state;
    private long since;
    private int failures;
    private long boot = -1;
    private long lastReachableBoot;
    private Notice posted;

    /**
     * clock: epoch milliseconds. on: whether the user's switch is on. lastReachableBoot: the boot count when a probe last
     * answered since the switch was turned on, or -1 for never. announced: the outage already announced, or NONE. The last two
     * are what LinuxMode stores, so a new process of the app carries on where the old one was.
     */
    LinuxModeWatch(LongSupplier clock, boolean on, long lastReachableBoot, Notice announced) {
        this.clock = clock;
        this.state = on ? State.UNKNOWN : State.OFF;
        this.since = clock.getAsLong();
        this.lastReachableBoot = lastReachableBoot;
        this.posted = on ? announced : Notice.NONE;
    }

    /** The user turned the switch on: nothing is known, and "since you turned it on" starts now. */
    synchronized void enable() {
        state = State.UNKNOWN;
        since = clock.getAsLong();
        failures = 0;
        lastReachableBoot = -1;
        posted = Notice.NONE;
    }

    /** The user turned the switch off: no state, no notice. */
    synchronized void disable() {
        state = State.OFF;
        since = clock.getAsLong();
        failures = 0;
        lastReachableBoot = -1;
        posted = Notice.NONE;
    }

    /** Probing starts or stops (the service came up or went down): the last answer is stale. The memory of what was posted and when it last answered stays. */
    synchronized void reset() {
        if (state == State.OFF) return;
        state = State.UNKNOWN;
        since = clock.getAsLong();
        failures = 0;
    }

    /** The boot count of this boot (-1 if unreadable), set before the first record(). */
    synchronized void boot(long boot) { this.boot = boot; }

    /** One probe's result. Ignored while the switch is off. */
    synchronized Act record(boolean reachable) {
        if (state == State.OFF) return Act.NONE;
        long now = clock.getAsLong();
        if (reachable) {
            failures = 0;
            lastReachableBoot = boot >= 0 ? boot : 0; // 0: answered, boot count unreadable (never -1, which means never)
            if (state == State.REACHABLE) return Act.NONE;
            // From unknown too: a notice posted by an earlier process of the app may still be showing.
            state = State.REACHABLE;
            since = now;
            posted = Notice.NONE;
            return Act.CLEAR;
        }
        if (failures < Integer.MAX_VALUE) failures++;
        if (failures >= FAILURES_FOR_UNREACHABLE && state != State.UNREACHABLE) { state = State.UNREACHABLE; since = now; }
        Notice wanted = notice();
        if (wanted != Notice.NONE && posted == Notice.NONE) { posted = wanted; return Act.POST; }
        return Act.NONE;
    }

    /** Milliseconds until the next probe. */
    synchronized long nextDelayMs() { return failures > 0 ? RETRY_MS : INTERVAL_MS; }

    synchronized Notice notice() {
        if (state != State.UNREACHABLE) return Notice.NONE;
        if (lastReachableBoot < 0) return Notice.NEVER_REACHABLE;
        return boot >= 0 && lastReachableBoot != boot ? Notice.NOT_RUNNING : Notice.STOPPED;
    }

    synchronized State state() { return state; }
    synchronized long since() { return since; }
    synchronized int failures() { return failures; }
    synchronized long lastReachableBoot() { return lastReachableBoot; }
    /** The kind of outage already announced (None: no outage announced since the last answer or switch change). LinuxMode stores it so a new process does not announce the same outage again. */
    synchronized Notice announced() { return posted; }

    /**
     * The caller could not show the notice that record() just answered POST for (notifications are off, the channel is blocked,
     * posting threw): the outage is not announced after all. The next failed probe answers POST again, until a post works. A notice
     * the user dismissed was posted, so it is never retracted: it stays announced.
     */
    synchronized void retract() { posted = Notice.NONE; }

    // --- The probe ---

    /**
     * True if something on host:port answers an HTTP request with 401 or 200 within timeoutMs (the connect and the reads
     * share one deadline, so a server that trickles bytes cannot hold it). Blocks; never call it on the main thread.
     * False on any failure.
     */
    static boolean answers(String host, int port, int timeoutMs) { return answers(host, port, timeoutMs, new Cancel()); }

    /** Lets stop() end a probe in flight: cancel() closes its socket, so a blocked connect or read fails at once and the probe answers false. */
    static final class Cancel {
        private Socket socket;
        private boolean cancelled;

        synchronized void cancel() {
            cancelled = true;
            if (socket != null) {
                try { socket.close(); } catch (IOException ignored) { }
            }
        }

        private synchronized boolean attach(Socket opened) {
            if (cancelled) return false;
            socket = opened;
            return true;
        }
    }

    /** As above; a probe that cancel has been called for, before or during, answers false. */
    static boolean answers(String host, int port, int timeoutMs, Cancel cancel) {
        long deadline = System.nanoTime() + timeoutMs * 1_000_000L;
        try (Socket socket = new Socket()) {
            if (!cancel.attach(socket)) return false;
            socket.connect(new InetSocketAddress(host, port), timeoutMs);
            OutputStream out = socket.getOutputStream();
            out.write(REQUEST);
            out.flush();
            InputStream in = socket.getInputStream();
            byte[] line = new byte[16];
            int length = 0;
            while (length < line.length) {
                long left = (deadline - System.nanoTime()) / 1_000_000L;
                if (left <= 0) return false;
                socket.setSoTimeout((int) left);
                int next = in.read();
                if (next < 0 || next == '\n') break;
                line[length++] = (byte) next;
            }
            return statusIsReachable(new String(line, 0, length, StandardCharsets.US_ASCII));
        } catch (IOException | RuntimeException error) {
            return false;
        }
    }

    /** True for a status line that starts "HTTP/1.x 401" or "HTTP/1.x 200" (only its first 16 bytes are read). */
    static boolean statusIsReachable(String line) {
        if (line.length() < 12 || !line.startsWith("HTTP/1.") || line.charAt(8) != ' ') return false;
        String code = line.substring(9, 12);
        return (code.equals("401") || code.equals("200")) && (line.length() == 12 || line.charAt(12) == ' ' || line.charAt(12) == '\r');
    }
}
