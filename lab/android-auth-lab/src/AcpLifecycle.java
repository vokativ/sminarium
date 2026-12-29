package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The lifecycle object of one ACP session (docs/ACP.md 9.7). It is the ONLY holder of the session's adapter (the {@link Conn} of the
 * current epoch), of a launch in flight, of the reservation (the broker's slot and the device gate), of the single stop operation and of
 * the list of open requests (the phone's prompt, its unanswered settings calls, the pending permission and elicitation requests). The
 * session asks it to {@link #launch}, {@link #stop}, {@link #beginDelete}, {@link #shutdown}; nothing else changes any of that.
 *
 * <pre>
 * gone         nothing                                       initial; also after a confirmed stop
 * starting     reservation, launch token (epoch n)           a launch is in flight
 * live         reservation, adapter (epoch n)                the adapter is adopted; the handshake runs, then the session is usable
 * stopping     reservation, the one stop operation, the adapter or the launch still to be reaped
 * quarantined  reservation, the adapter record               a stop could not be confirmed (survivors, or an unconfirmed scope)
 * </pre>
 *
 * Locking. Every transition runs under this object's monitor and calls nothing that can block or take another lock: the launcher and the
 * stop run on the broker's executor (the lifecycle's worker) and report back with the epoch they belong to; the session's callbacks
 * ({@link Owner}) and the broker's reservation code are called after the monitor was released. The order of locks is therefore:
 * the session's monitor, then the broker's gate lock, then this monitor; this monitor is the innermost.
 *
 * Exactly once. A request is open from its acceptance until somebody removes it with take*; whoever removes it answers it. The transition
 * into stopping removes every open request at once and the session's {@link Owner#answer} answers each of them, before the stop is even
 * started, so a request is never answered twice and never left open when a delete is refused or a stop cannot be confirmed.
 */
final class AcpLifecycle {
    enum State { GONE, STARTING, LIVE, STOPPING, QUARANTINED }

    enum Kind { PENDING, SETTING, PROMPT } // the order in which a transition answers them

    /** A failure of the start: the code the snapshot shows (auth_required, unsupported_protocol, adapter_start_timeout, adapter_start_failed ...). */
    static final class StartFailure extends Exception {
        final String code;

        StartFailure(String code, String message) { super(message); this.code = code; }
    }

    /** Why an adapter is being stopped (the table of 9.7: park, close, delete, exit, crash, protocol error, stall, preempt, shutdown), and what its open requests are answered with. */
    static final class Reason {
        static final Reason PARK = new Reason("park", null, null, null), CLOSE = new Reason("close", null, null, null),
            DELETE = new Reason("delete", null, null, null), SHUTDOWN = new Reason("shutdown", null, null, null),
            CANCEL_FORCED = new Reason("cancel_forced", null, null, null),
            STALL = new Reason("stall", "adapter_stalled", "the agent produced no output", null);
        final String name, code, message;
        /** For an exit or a protocol error: the error the turn ends with, or null. */
        final Map<String, Object> error;

        private Reason(String name, String code, String message, Map<String, Object> error) { this.name = name; this.code = code; this.message = message; this.error = error; }

        static Reason exit(Map<String, Object> error) { return new Reason("exit", null, null, error); }

        /** The session cannot go on: failed with this code (auth_required ...); also a start that failed. */
        static Reason fail(String code, String message) { return new Reason("fail", code, message, null); }
    }

    /** An accepted request nobody has answered yet. key: the phone's JSON-RPC id (prompt, settings call) or the broker's request id "a<n>" (pending). data belongs to the session. */
    static final class Open {
        final Kind kind;
        final Object key, data;
        int epoch;
        long adapterId = -1;

        Open(Kind kind, Object key, Object data) { this.kind = kind; this.key = key; this.data = data; }
    }

    /** A call of the start (initialize, session/new ...) waiting for the adapter's answer. Guarded by the session's monitor. */
    static final class Waiter {
        Map<String, Object> frame;
        String failure;
        boolean done;
    }

    /** What a completion is issued under: the adapter record of an epoch (Conn) or an operation (Op). The lifecycle's fence ({@link #accepts}) is the only judge of whether it is current. */
    interface Token { }

    /** One adapter of one epoch: the process, its outgoing queue and the protocol state of the connection. The lifecycle owns it; its fields are guarded by the session's monitor. */
    static final class Conn implements Token {
        static final String POISON = new String("poison");
        static final long JOIN_NANOS = 3_000_000_000L;
        /** Per adapter: frames and bytes waiting to be written to it (docs/ACP.md 6.2). */
        static final int MAX_QUEUE_FRAMES = 256;
        static final long MAX_QUEUE_BYTES = 4L << 20;

        final int epoch;
        final AcpAdapters.Adapter adapter;
        /** Whether the adapter's end was reported: once, by the reader at the end of stdout or by the exit watcher. */
        final AtomicBoolean goneReported = new AtomicBoolean();
        final LinkedBlockingQueue<String> out = new LinkedBlockingQueue<String>();
        final AtomicInteger queuedFrames = new AtomicInteger();
        final AtomicLong queuedBytes = new AtomicLong();
        final Map<Long, Waiter> waiters = new HashMap<Long, Waiter>();
        /** Requests the start gave up on (a revival call that did not answer in time): a late answer to one is dropped, not a protocol error (docs/ACP.md 9.3). Guarded by the session's monitor. */
        final java.util.Set<Long> abandoned = new java.util.HashSet<Long>();
        /** The adapter session whose replay may still be arriving after its load was given up: its updates are dropped. Guarded by the session's monitor. */
        String abandonedSession;
        long nextId = 1, lines, lastProtocolErrorLine = -1;
        boolean ready, discard, ended;
        /** Serializes the stderr pump's whole write (retired check, file length, open, write) against the end of the stop: after finish() no pump touches adapter.log. */
        final Object logLock = new Object();
        int badRun;
        volatile Thread reader, writer, errors;
        /** Set when the stop of this adapter is over: its pipe pumps must write nothing more (the next epoch rotates and reopens adapter.log). */
        volatile boolean retired;

        Conn(int epoch, AcpAdapters.Adapter adapter) { this.epoch = epoch; this.adapter = adapter; }

        void send(Map<String, Object> frame) { sendLine(AcpJson.write(frame)); }

        /** Queues a serialized frame; what is counted is what the writer will write: its UTF-8 bytes and the newline. */
        void sendLine(String line) {
            queuedFrames.incrementAndGet();
            queuedBytes.addAndGet(AcpJson.utf8Length(line) + 1L);
            out.add(line);
        }

        /**
         * Whether a setting call's frame may be queued now: 256 frames and 4 MiB are the limits, counted with this frame in. A prompt, a cancel and an
         * answer are queued whatever the queue holds. Callers hold the session's monitor, so nothing is added between this and sendLine.
         */
        boolean fits(String line) { return queuedFrames.get() + 1 <= MAX_QUEUE_FRAMES && queuedBytes.get() + AcpJson.utf8Length(line) + 1L <= MAX_QUEUE_BYTES; }

        /**
         * After the signal: stdin closes (the writer ends on the poison) and the pipe pumps are joined (at most joinMillis), then the log is retired under its
         * lock: a pump that did not finish in time is either done with its write or never starts one, so the next epoch never overlaps this one's files. Worker, no locks.
         */
        void finish(long joinMillis) {
            out.add(POISON);
            long until = System.nanoTime() + joinMillis * 1_000_000L;
            Thread[] threads = {errors, writer, reader};
            for (Thread thread : threads) {
                if (thread == null || thread == Thread.currentThread()) continue;
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) break;
                try { thread.join(left); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
            }
            synchronized (logLock) { retired = true; }
        }
    }

    /**
     * One launch or one stop (a retry, a close, a delete, a shutdown each elect their own): the token of its completion. Only the operation in flight
     * ({@link #current}) may publish its result, write the ownership record or settle the session; the last settled one stays valid until a newer one is elected.
     * Two operations of the same epoch are different tokens.
     */
    static final class Op implements Token {
        static final Op INIT = new Op(0, 0, false);
        final long seq;
        final int epoch;
        final boolean launch;
        volatile boolean confirmed;

        Op(long seq, int epoch, boolean launch) { this.seq = seq; this.epoch = epoch; this.launch = launch; }
    }

    /** What the lifecycle asks of its session. Every method is called WITHOUT the lifecycle's monitor; the session takes its own. */
    interface Owner {
        /** Worker, before the launcher is called: rotate adapter.log. */
        void beforeLaunch();
        /** Worker: the launch returned an adapter and the epoch is current (state live). Start its threads, log adapter_started. */
        void adopted(Conn conn);
        /** Worker, right after adopted: the protocol handshake (initialize, session/new or revival, config) up to ready. */
        void handshake(Conn conn);
        /** Exactly once for every open request, by the transition that ended it (before the stop starts). */
        void answer(Open open, Reason reason);
        /** The adapter left live, and why (the stop's reason): whoever waits for an answer of it stops waiting, and what no open request carries (a turn of the Claude app) is settled. */
        void retired(Conn conn, Reason reason);
        /** The launch failed (or the adapter could not be created): the lifecycle is gone again. The session answers EVERY open request now, those accepted since the lifecycle went gone included, and publishes its failed state under its own monitor. op is the token. */
        void launchFailed(Op op, StartFailure failure);
        /** A stop (or a launch that created nothing, or a restored record) could not be confirmed and cleared: the lifecycle is quarantined. */
        void quarantined(Op op);
        /** A stop (or the startup containment) confirmed and its record was cleared: the lifecycle is gone. */
        void contained(Op op);
    }

    /** Test seams (tests/AcpCoreCheck.java): called without locks at the points the interleavings of the review need to hold. Empty in the app. */
    static class Hooks {
        /** The launcher returned (or failed), before the lifecycle looks at the result. */
        void launchReturned(int epoch) { }
        /** The stop operation is elected and about to run on the worker. */
        void stopStarted(int epoch) { }
        /** The stop ran, before the lifecycle takes its result. */
        void stopEnded(int epoch, boolean confirmed) { }
        /** The retry timer elected a stop of a quarantined adapter. */
        void retryFired(int epoch) { }
        /** A delete is about to wait for gone. */
        void deleteWaiting() { }
        /** The handshake of an epoch reports its failure to the session (the "starter" of the review's A-F02), before the session looks at it. */
        void starterReport(int epoch) { }
        /** The launch failed and the lifecycle is gone; the session has not yet been told (the window of the review's R2-APP-03). */
        void launchFailing(int epoch) { }
        /** A handshake call got its answer and has not published it yet (the delayed success of R2-APP-02). */
        void handshakeResult(int epoch, String method) { }
        /** The stderr pump is inside its write critical section (R2-APP-08). */
        void pumpWrite(int epoch) { }
        /** The write-ahead record of a launch is on disk and the launcher has not been called yet (a crash here leaves a record and no process). */
        void launchStarting(int epoch) { }
        /** A starter is about to enter its setup (after its initialize was published). */
        void setupStarting(int epoch) { }
        /** The stop (or launch) result has been published under the lifecycle's lock and the session has not been told yet (the window of APP-C3-01). */
        void settling(int epoch, boolean gone) { }
        /** The session was told the result (its callbacks ran, or were dropped by the fence). */
        void settled(int epoch, boolean gone) { }
        /** An ownership record is about to be written (throw IOException to fail the write; block to hold it). */
        void ownershipWrite(int epoch, boolean mayOwn, boolean stopping) throws IOException { }
    }

    /** One consistent reading of the lifecycle and its reservation, for the tests of the invariants and for health. */
    static final class View {
        final State state;
        final boolean slot, gate, admitting, settling;

        View(State state, boolean slot, boolean gate, boolean admitting, boolean settling) { this.state = state; this.slot = slot; this.gate = gate; this.admitting = admitting; this.settling = settling; }
    }

    final AcpBroker broker;
    final AcpSession session;
    final String id, harness;
    private final File work;
    /** The work directory the last loaded record named (an operation that works in a session's directory), else null. */
    private volatile String recordedWork;
    private final Owner owner;
    /** The write-ahead ownership record (docs/ACP.md 9.7); null where nothing is persisted. */
    private final File ownershipFile;

    private State state = State.GONE;
    private int epoch; // the last epoch issued
    /** The operation in flight (a launch, or a stop): the only token whose completion may publish. Null while live or gone. */
    private Op current;
    /** The operation whose result was published last: its session callbacks are valid until a newer operation is elected. */
    private Op settlement;
    private Op lastOp;
    /** True from the moment a stop (or a launch or a restored record) could not be confirmed and cleared until one is: it stays true while a retry is running (state stopping), when the record is not yet cleared and the reservation is held. */
    private boolean uncontained;
    /** The operation whose result is being reported to the session now (a delete or shutdown waits for it). */
    private Op settlingOp;
    private long nextSeq;
    private final Object ownershipLock = new Object();
    private Conn conn;
    private static final int WROTE = 0, DROPPED = 1, FAILED = 2;
    /** What the reservation holds now: changed only by the broker's reservation code (under its gate lock). */
    private boolean slot, gate;
    private boolean admitting, busy, gateAtStop;
    private boolean shutdown, deleting, deleted;
    // (a transition into gone or quarantined is reported to the session under settlingOp)
    private int tries;
    private long nextRetryMillis;
    private final List<Open> opens = new ArrayList<Open>();

    AcpLifecycle(AcpBroker broker, AcpSession session, String id, String harness, File work, File ownershipFile, Owner owner) {
        this.broker = broker; this.session = session; this.id = id; this.harness = harness; this.work = work; this.ownershipFile = ownershipFile; this.owner = owner;
    }

    // --- reading ---------------------------------------------------------------------------------------------------------

    synchronized State state() { return state; }

    synchronized boolean uncontained() { return uncontained; }

    /** Whether any operation was ever elected: a lifecycle that was only registered and has not begun its first admission is gone and must not be taken for a finished one. */
    synchronized boolean started() { return lastOp != null; }

    synchronized View view() { return new View(state, slot, gate, admitting, settlingOp != null); }

    synchronized int epoch() { return epoch; }

    /** A saved session starts at the epoch it ended at. */
    synchronized void restoreEpoch(int saved) { epoch = saved; }

    /** The adapter record of the current epoch while it is usable (state live), else null. */
    synchronized Conn live() { return state == State.LIVE ? conn : null; }

    private boolean isLive(Conn candidate) { return state == State.LIVE && conn == candidate && candidate != null; }

    /**
     * THE fence (docs/ACP.md 9.7): every asynchronous completion carries the token it was issued under and is published only while that token is current: an
     * adapter record (handshake and setup results, configuration and settings completions) while it is the live one; an operation (a launch result, a stop or
     * retry result and everything it publishes: the ownership record, the session's state) while it is the one in flight or the last one settled. Callers
     * hold the session's monitor, which is where every election happens, so the answer holds until they release it. Nothing outside this object decides currency.
     */
    synchronized boolean accepts(Token token) {
        if (token instanceof Conn) return isLive((Conn) token);
        if (token instanceof Op) return current == token || settlement == token;
        return false;
    }

    /** The fence as an exception, for the starter's straight-line code. */
    synchronized void accept(Token token) throws StartFailure {
        if (!accepts(token)) throw new StartFailure("adapter_exited", "the adapter stopped");
    }

    synchronized boolean isDeleting() { return deleting; }

    synchronized boolean isDeleted() { return deleted; }

    synchronized boolean isShutdown() { return shutdown; }

    synchronized boolean slotHeld() { return slot; }

    synchronized boolean gateHeld() { return gate; }


    // --- the reservation (the broker's slot and the device gate) -------------------------------------------------------------

    /** What the reservation must hold now: {slot, gate}. Slot: whenever the lifecycle is not gone (or is being admitted). Gate: see the table in docs/ACP.md 9.2: not for an idle live adapter. */
    synchronized boolean[] wants() {
        boolean wantSlot = state != State.GONE || admitting, wantGate;
        switch (state) {
            case STARTING: case QUARANTINED: wantGate = true; break;
            case LIVE: wantGate = busy; break;
            case STOPPING: wantGate = gateAtStop; break;
            default: wantGate = false;
        }
        return new boolean[] {wantSlot, wantGate};
    }

    /** True while an admission is under way: the reservation code leaves the lifecycle alone. */
    synchronized boolean admitting() { return admitting; }

    /** A record restored at start-up that may own processes: true from the moment it is read until a clean-up confirmed it gone (AcpTable rule 1). */
    private boolean restored;
    /** The ACP handshake (initialize) was answered on this launch. */
    private boolean loaded;
    /** The clean-ups of a restored record that failed (counted after the sweep returned): the text says to restart the app after three. */
    private int restoredFailures;

    /** The row this lifecycle is in the broker's table, with what the table needs, read in one step (AcpTable). */
    synchronized AcpTable.Entry entry() {
        AcpTable.Row row;
        if (restored) row = AcpTable.Row.RESTORED;
        else switch (state) {
            case GONE: row = admitting ? AcpTable.Row.STARTING : AcpTable.Row.NONE; break;
            case STARTING: row = AcpTable.Row.STARTING; break;
            case LIVE: row = loaded ? AcpTable.Row.LOADED : AcpTable.Row.STARTING; break;
            case STOPPING: row = AcpTable.Row.STOPPING; break;
            default: row = tries >= AcpBroker.MAX_STOP_RETRIES ? AcpTable.Row.STUCK : AcpTable.Row.QUARANTINED;
        }
        boolean startup = !restored && row != AcpTable.Row.NONE && row != AcpTable.Row.STUCK && (!loaded || state == State.GONE); // until initialize is answered or the stop is confirmed (or given up)
        return new AcpTable.Entry(row, harness, background && !restored, restoredFailures, startup);
    }

    /** The adapter answered initialize: the next start may begin (one start at a time). */
    synchronized void markLoaded() { loaded = true; }

    synchronized boolean isRestored() { return restored; }

    /** An idle scan or a capability probe (not a user's import, fork or delete): the kind of row a task start may stop. */
    private volatile boolean background;

    void setBackground(boolean value) { background = value; }

    synchronized void setSlot(boolean held) { slot = held; }

    synchronized void setGate(boolean held) { gate = held; }

    /** The session wants the device gate while its adapter is live (a turn is to be sent, running or waiting on a request). Set before the gate is asked for. */
    void setBusy(boolean wanted) {
        synchronized (this) {
            if (busy == wanted) return;
            busy = wanted;
        }
        if (!wanted) broker.reservationChanged(this);
    }

    // --- admission and launch ---------------------------------------------------------------------------------------------------

    /** One admission at a time: false if the lifecycle is not gone, an admission is under way, or shutdown or a delete began (no new adapter then). */
    synchronized boolean beginAdmission() {
        if (state != State.GONE || admitting || settlingOp != null || shutdown || deleting || deleted || broker.isStopped()) return false; // not while a result is being published
        admitting = true;
        return true;
    }

    /** The admission ends without a launch: what it took is given back. Not called with a session's monitor held. */
    void cancelAdmission() {
        synchronized (this) {
            admitting = false;
            notifyAll();
        }
        broker.syncReservation(this);
    }

    /**
     * gone -> starting after an admission was granted: a new epoch, the launch token, and the launch on the worker. False (the caller then
     * cancels the admission) if shutdown or a delete began, or the state is not gone any more. The caller holds the session's monitor and has set
     * the session's own state before the worker can report (the worker's callbacks wait for that monitor).
     */
    boolean launch() {
        final Op op;
        synchronized (this) {
            if (!admitting || state != State.GONE || shutdown || deleting || deleted || broker.isStopped()) return false;
            admitting = false;
            loaded = false;
            state = State.STARTING;
            epoch++;
            op = elect(true);
            notifyAll();
        }
        try {
            broker.executor.execute(new Runnable() { @Override public void run() { runLaunch(op); } });
        } catch (RejectedExecutionException shut) {
            launched(op, null, new StartFailure("adapter_start_failed", "the host is shutting down")); // never a launch after the executor is gone
        }
        return true;
    }

    /** Lock held: a new operation becomes the only one whose completion may publish; every older one, and the last settlement, are stale from here on. */
    private Op elect(boolean launch) {
        Op op = new Op(++nextSeq, epoch, launch);
        current = op;
        lastOp = op;
        settlement = null;
        return op;
    }

    /** The launch, on the worker, with no lock. Its result carries its token. */
    private void runLaunch(Op op) {
        AcpAdapters.Adapter adapter = null;
        StartFailure failure = null;
        try {
            int written = writeOwnership(op, true, false); // write-ahead: the record is on disk before the launcher can create anything
            if (written != WROTE) throw new IOException(written == DROPPED ? "the launch was superseded" : "the ownership record cannot be written");
            broker.hooks.launchStarting(op.epoch);
            owner.beforeLaunch();
            adapter = broker.launcher.start(harness, id, work);
        } catch (IOException cannot) {
            failure = new StartFailure("adapter_start_failed", AcpFrames.cleanText(String.valueOf(cannot.getMessage()), new boolean[1]));
        } catch (Throwable broken) {
            System.err.println("acp session " + id + " start: " + broken);
            failure = new StartFailure("adapter_error", "the broker could not start the adapter");
        }
        broker.hooks.launchReturned(op.epoch);
        launched(op, adapter, failure);
    }

    /**
     * The launch's result, through the fence: only the launch in flight publishes. A result under a stale token is stopped (a process it carries), never published,
     * and writes nothing. A launch that created nothing clears its record durably BEFORE the lifecycle is gone, so a replacement cannot start in between.
     */
    private void launched(Op op, AcpAdapters.Adapter adapter, StartFailure failure) {
        Conn adopted = null, reap = null;
        Op stopOp = null;
        boolean stale = false, report = false;
        synchronized (this) {
            if (current != op) stale = true;
            else if (adapter != null && state == State.STARTING) { conn = new Conn(op.epoch, adapter); state = State.LIVE; current = null; adopted = conn; }
            else if (adapter != null && state == State.STOPPING) { conn = new Conn(op.epoch, adapter); reap = conn; stopOp = elect(false); } // a stop was requested while the launch was in flight
            else if (adapter == null && (state == State.STARTING || state == State.STOPPING)) { } // nothing was created: settled below, after its record is cleared
            else stale = true;
            notifyAll();
        }
        if (stale) {
            if (adapter != null) try { adapter.stop(broker.cfg.termGraceMillis); } catch (RuntimeException broken) { System.err.println("acp session " + id + ": " + broken); }
            return;
        }
        if (adopted != null) {
            owner.adopted(adopted);
            owner.handshake(adopted);
            return;
        }
        if (reap != null) { runStop(reap, stopOp); return; }
        int cleared = writeOwnership(op, false, false);
        if (cleared == DROPPED) return;
        boolean gone = cleared == WROTE;
        synchronized (this) {
            if (current != op) return;
            report = state == State.STARTING; // a stop requested while the clear was written (state stopping) is its own report: the launch stays quiet
            current = null; settlement = op; settlingOp = op;
            uncontained = !gone;
            if (gone) { state = State.GONE; conn = null; }
            else { state = State.QUARANTINED; tries = AcpBroker.MAX_STOP_RETRIES; nextRetryMillis = broker.nowMillis() + AcpBroker.STOP_RETRY_MILLIS; } // the clearing failed: still possibly owning; no adapter record and no UID-wide stop for it (a sibling may run): stuck until the restart
            notifyAll();
        }
        broker.hooks.launchFailing(op.epoch);
        try {
            if (!gone) owner.quarantined(op);
            else if (report) owner.launchFailed(op, failure); // the session answers what is open now, including what was accepted since the lifecycle went gone
            else owner.contained(op); // a stop requested during the launch is confirmed now: whoever waits for it (a preempted scan, PR #132) is told
        } finally {
            endSettling(op);
        }
        broker.reservationChanged(this);
        broker.wakePump();
    }

    // --- stop -------------------------------------------------------------------------------------------------------------------

    /**
     * The one way an adapter ends (park, close, delete, exit, crash, protocol error, stall, preempt, shutdown). Never blocks. Every open request is
     * answered exactly once now, by the owner, before the stop runs. From live: stopping, the stop operation is elected on the worker.
     * From starting: stopping at once; the launch's result is stopped when it returns. From stopping: joins the stop under way (never a second
     * one). From quarantined: stopping, a new operation (its own token). From gone: only the open requests are answered.
     */
    void stop(Reason reason) { stop(reason, false); }

    /** onlyActive: a preemption by a task start elects a stop only for a launch or a live adapter; a quarantined one is left to its own bounded retries. */
    void stop(Reason reason, boolean onlyActive) {
        List<Open> drained;
        Conn retired = null, target = null;
        Op op = null;
        synchronized (this) {
            drained = takeOpens();
            switch (state) {
                case STARTING:
                    gateAtStop = true;
                    state = State.STOPPING;
                    break;
                case LIVE:
                    gateAtStop = busy;
                    state = State.STOPPING;
                    retired = target = conn;
                    op = elect(false);
                    break;
                case QUARANTINED:
                    if (onlyActive || (shutdown && reason != Reason.SHUTDOWN)) break;
                    gateAtStop = true;
                    state = State.STOPPING;
                    target = conn;
                    op = elect(false);
                    break;
                default: // gone, or stopping: nothing to elect
            }
            notifyAll();
        }
        try {
            for (Open open : drained) owner.answer(open, reason);
            if (retired != null) owner.retired(retired, reason);
        } finally {
            if (op != null) submitStop(target, op);
            broker.reservationChanged(this);
        }
    }

    private void submitStop(final Conn target, final Op op) {
        submit(new Runnable() { @Override public void run() { runStop(target, op); } });
    }

    /** The stop, on the worker, with no lock. target is null for a quarantine restored at startup: the containment check is the stop then. */
    private void runStop(Conn target, Op op) {
        boolean confirmed = false;
        try {
            if (writeOwnership(op, true, true) == DROPPED) return; // write-ahead: the record says a stop is in flight before the first signal (a superseded stop does not run)
            broker.hooks.stopStarted(op.epoch);
            try {
                if (target != null) confirmed = target.adapter.stop(broker.cfg.termGraceMillis).isEmpty();
                else if (isRestored()) confirmed = broker.retryContainmentAlone(this); // the UID-wide stop only for a record restored at start-up (nothing of this instance runs then): never for a launch of this instance whose clearing failed, a sibling may run
                else confirmed = false; // no adapter record to stop: stays quarantined (stuck) until the app restarts and the start-up clean-up confirms it
            } catch (RuntimeException broken) {
                System.err.println("acp session " + id + ": the stop failed: " + broken);
            }
            if (target != null) target.finish(broker.cfg.pumpJoinMillis); // stdin closes after the signals, never before
            broker.hooks.stopEnded(op.epoch, confirmed);
        } finally {
            stopped(op, confirmed);
        }
    }

    /**
     * The result of a stop or a retry, through the fence. The record is made durable FIRST (cleared only by a confirmed stop; a clearing that fails leaves the
     * lifecycle quarantined and still reserved, and the next retry clears again), then the state is published, then the session is told under the same token: if a newer
     * operation was elected meanwhile, the session's callbacks drop this one.
     */
    private void stopped(Op op, boolean confirmed) {
        int cleared = writeOwnership(op, !confirmed, false);
        if (cleared == DROPPED) return;
        boolean gone = confirmed && cleared == WROTE;
        synchronized (this) {
            if (current != op || state != State.STOPPING) return;
            current = null; settlement = op; settlingOp = op;
            op.confirmed = confirmed;
            uncontained = !gone;
            if (gone) restored = false; else if (restored) restoredFailures++; // counted after the sweep returned
            if (gone) { state = State.GONE; conn = null; tries = 0; }
            else { state = State.QUARANTINED; nextRetryMillis = broker.nowMillis() + AcpBroker.STOP_RETRY_MILLIS; }
            notifyAll();
        }
        broker.hooks.settling(op.epoch, gone);
        try {
            if (gone) owner.contained(op); else owner.quarantined(op);
            broker.hooks.settled(op.epoch, gone);
        } finally {
            endSettling(op);
        }
        broker.reservationChanged(this);
        broker.wakePump();
    }

    private synchronized void endSettling(Op op) {
        if (settlingOp == op) settlingOp = null;
        notifyAll();
    }

    /** The retry timer (the broker's tick): a quarantined stop is tried again every 60 s, at most 5 times; close and delete try on top of these. */
    void retryDue(long now) {
        Conn target;
        Op op;
        synchronized (this) {
            if (state != State.QUARANTINED || shutdown || deleting || (tries >= AcpBroker.MAX_STOP_RETRIES && !restored) || now < nextRetryMillis) return; // a restored record is tried every minute with nothing running
            tries++;
            nextRetryMillis = now + AcpBroker.STOP_RETRY_MILLIS;
            gateAtStop = true;
            state = State.STOPPING;
            target = conn;
            op = elect(false);
            notifyAll();
        }
        broker.hooks.retryFired(op.epoch);
        submitStop(target, op);
        broker.reservationChanged(this);
    }

    /**
     * Startup (docs/ACP.md 9.7): anything that may own a process (a record that says so, or is unknown, or damaged session metadata) starts quarantined until the
     * startup containment confirms. contained: the sweep confirmed, so the record is cleared durably (a clearing that fails keeps it quarantined); otherwise it
     * stays quarantined with the retry timer. Called by the broker's start.
     */
    void restoreQuarantine(int savedEpoch, boolean contained) {
        Op op;
        synchronized (this) {
            epoch = savedEpoch;
            if (state != State.GONE) return;
            restored = true;
            op = elect(false);
        }
        int written = writeOwnership(op, !contained, false);
        if (written == DROPPED) return;
        boolean gone = contained && written == WROTE;
        synchronized (this) {
            if (current != op) return;
            current = null; settlement = op; settlingOp = op;
            uncontained = !gone;
            if (gone) restored = false;
            else { state = State.QUARANTINED; tries = 0; nextRetryMillis = broker.nowMillis() + AcpBroker.STOP_RETRY_MILLIS; }
            notifyAll();
        }
        try {
            if (gone) owner.contained(op); else owner.quarantined(op);
        } finally {
            endSettling(op);
        }
    }

    /** Test seam (tests/AcpLifecycleCheck): every completion of a stale operation (launch result without or with an adapter, stop and retry results, record writes) must change nothing. */
    void deliverStale(Op old, AcpAdapters.Adapter carried) {
        launched(old, null, new StartFailure("stale_failure", "a launch result of an old operation"));
        if (carried != null) launched(old, carried, null);
        stopped(old, true);
        stopped(old, false);
        writeOwnership(old, true, false);
        writeOwnership(old, false, false);
    }

    /** The newest operation elected (its result may already be published); null before the first. */
    synchronized Op latest() { return lastOp; }

    // --- the write-ahead ownership record ---------------------------------------------------------------------------------------------

    /**
     * The write-ahead record, written by the holder of the CURRENT token only (the operation in flight): a stale holder's write is dropped. Writes are serialized
     * (one temporary file at a time). Returns WROTE, DROPPED (stale holder) or FAILED (the write failed: the older record stands and still says may_own).
     */
    private int writeOwnership(Op op, boolean mayOwn, boolean stopping) {
        if (ownershipFile == null) return WROTE;
        synchronized (ownershipLock) {
            synchronized (this) { if (current != op && !(op == Op.INIT && nextSeq == 0)) return DROPPED; }
            try {
                broker.hooks.ownershipWrite(op.epoch, mayOwn, stopping);
                Map<String, Object> record = AcpJson.object("v", AcpJson.num(1), "may_own", mayOwn, "epoch", AcpJson.num(op.epoch), "stopping", stopping, "marker", id);
                if (work != null) record.put("work", work.getAbsolutePath()); // where the process works: a directory that must outlive an unconfirmed process (docs/ACP.md 9.7)
                File temp = new File(ownershipFile.getPath() + ".tmp");
                try (FileOutputStream out = new FileOutputStream(temp)) {
                    out.write(AcpJson.bytes(AcpJson.write(record)));
                    out.getFD().sync();
                }
                Files.move(temp.toPath(), ownershipFile.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
                return WROTE;
            } catch (IOException failed) {
                System.err.println("acp " + id + ": the ownership record cannot be written: " + failed);
                return FAILED;
            }
        }
    }

    /** A fresh lifecycle owns nothing: recorded at creation, so a missing record is unknown (never "nothing owned"). */
    void initOwnership() { writeOwnership(Op.INIT, false, false); }

    /**
     * Startup: whether something may be owned. Only a record that is exactly version 1, complete and consistent can say "nothing"; a missing, unreadable, unparsable,
     * damaged or unrecognised record is UNKNOWN and counts as owning (fail closed; there is no legacy format).
     */
    boolean loadOwnership() {
        if (ownershipFile == null) return false;
        try {
            Map<String, Object> record = AcpJson.map(AcpJson.parse(new String(Files.readAllBytes(ownershipFile.toPath()), StandardCharsets.UTF_8)));
            Long version = record == null ? null : AcpJson.integer(record.get("v"));
            Long saved = record == null ? null : AcpJson.integer(record.get("epoch"));
            if (record == null || version == null || version != 1 || saved == null || saved < 0 || !id.equals(record.get("marker"))
                || !(record.get("may_own") instanceof Boolean) || !(record.get("stopping") instanceof Boolean)) return true;
            boolean mayOwn = (Boolean) record.get("may_own"), stopping = (Boolean) record.get("stopping");
            if (stopping && !mayOwn) return true;
            if (record.get("work") instanceof String) recordedWork = (String) record.get("work");
            synchronized (this) { if (saved > epoch) epoch = saved.intValue(); }
            return mayOwn || stopping;
        } catch (IOException | RuntimeException unreadable) {
            return true;
        }
    }

    /** The work directory named by the record loaded last (null: none). */
    String recordedWork() { return recordedWork; }

    /** The record of a probe that is finished (gone and confirmed) is removed. */
    void discardOwnership() { if (ownershipFile != null) ownershipFile.delete(); }

    // --- delete and shutdown --------------------------------------------------------------------------------------------------------

    /** Begins a delete: false if one is under way or done. The stop of reason DELETE is joined or elected; the open requests are answered now. */
    boolean beginDelete() {
        synchronized (this) {
            if (deleting || deleted) return false;
            deleting = true;
            notifyAll();
        }
        stop(Reason.DELETE);
        return true;
    }

    enum Wait { GONE, QUARANTINED, TIMEOUT }

    /** Waits (real time, at most maxMillis) until the lifecycle is gone with no launch or admission in flight, or quarantined. Not called with a session's monitor held. */
    Wait awaitGone(long maxMillis) {
        broker.hooks.deleteWaiting();
        long until = System.nanoTime() + maxMillis * 1_000_000L;
        synchronized (this) {
            while (true) {
                if (state == State.GONE && !admitting && settlingOp == null) return Wait.GONE;
                if (state == State.QUARANTINED && settlingOp == null) return Wait.QUARANTINED;
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) return Wait.TIMEOUT;
                try { wait(Math.min(left, 100)); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return Wait.TIMEOUT; }
            }
        }
    }

    /** The delete is over: done (the session is deleted for good) or refused (nothing else changes: the next delete may try again). */
    synchronized void endDelete(boolean done) {
        deleting = false;
        if (done) deleted = true;
        notifyAll();
    }

    /** Shutdown begins: no new admission or launch from now on; everything open is answered; the stop runs (or a launch in flight is reaped when it returns). */
    void beginShutdown() {
        synchronized (this) { shutdown = true; notifyAll(); }
        stop(Reason.SHUTDOWN);
    }

    /** The bounded wait of shutdown (the stop, or the launch in flight, may take a while); then the reservation is given back if the lifecycle is gone. */
    void awaitShutdown(long maxMillis) {
        long until = System.nanoTime() + maxMillis * 1_000_000L;
        synchronized (this) {
            while (!(state == State.GONE && !admitting && settlingOp == null) && !(state == State.QUARANTINED && settlingOp == null)) {
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) break;
                try { wait(Math.min(left, 100)); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
            }
        }
        broker.syncReservation(this);
    }

    // --- open requests --------------------------------------------------------------------------------------------------------------------

    /** Removes every open request: the caller answers each of them (the session does so under its own monitor, after the transition it is reporting). */
    synchronized List<Open> takeAll() { return takeOpens(); }

    private List<Open> takeOpens() {
        List<Open> out = new ArrayList<Open>();
        for (Kind kind : Kind.values()) for (Open open : opens) if (open.kind == kind) out.add(open);
        opens.clear();
        return out;
    }

    /** The phone's prompt, from its acceptance; null (nothing opened) if one is open already. */
    synchronized Open openPrompt(Object phoneId, Object data) {
        for (Open open : opens) if (open.kind == Kind.PROMPT) return null;
        Open open = new Open(Kind.PROMPT, phoneId, data);
        opens.add(open);
        return open;
    }

    synchronized Open prompt() {
        for (Open open : opens) if (open.kind == Kind.PROMPT) return open;
        return null;
    }

    /** Removes the prompt: the caller answers it. Null if it was answered already. */
    synchronized Open takePrompt() {
        for (int i = 0; i < opens.size(); i++) if (opens.get(i).kind == Kind.PROMPT) return opens.remove(i);
        return null;
    }

    /** The prompt went out to the adapter as its request id. */
    synchronized boolean markSent(Open prompt, Conn on, long adapterId) {
        if (!opens.contains(prompt) || conn != on) return false;
        prompt.epoch = on.epoch;
        prompt.adapterId = adapterId;
        return true;
    }

    /** A set_mode or set_config_option of the phone, forwarded to the live adapter; null (not accepted) unless that adapter is live. */
    synchronized Open openSetting(Conn on, long adapterId, Object phoneId, Object data) {
        if (!isLive(on)) return null;
        Open open = new Open(Kind.SETTING, phoneId, data);
        open.epoch = on.epoch;
        open.adapterId = adapterId;
        opens.add(open);
        return open;
    }

    /** A permission or elicitation request of the live adapter; null unless that adapter is live. */
    synchronized Open openPending(Conn on, String requestId, Object data) {
        if (!isLive(on)) return null;
        Open open = new Open(Kind.PENDING, requestId, data);
        open.epoch = on.epoch;
        opens.add(open);
        return open;
    }

    /** The adapter answered a request the broker forwarded (prompt or settings call): removes and returns it, null if it is not open (answered already, or another epoch's). */
    synchronized Open takeForwarded(Conn from, long adapterId) {
        for (int i = 0; i < opens.size(); i++) {
            Open open = opens.get(i);
            if ((open.kind == Kind.PROMPT || open.kind == Kind.SETTING) && open.epoch == from.epoch && open.adapterId == adapterId) return opens.remove(i);
        }
        return null;
    }

    synchronized Open pending(String requestId) {
        for (Open open : opens) if (open.kind == Kind.PENDING && open.key.equals(requestId)) return open;
        return null;
    }

    synchronized Open takePending(String requestId) {
        for (int i = 0; i < opens.size(); i++) if (opens.get(i).kind == Kind.PENDING && opens.get(i).key.equals(requestId)) return opens.remove(i);
        return null;
    }

    /** Removes every pending request: the caller answers each of them. */
    synchronized List<Open> takePendings() {
        List<Open> out = new ArrayList<Open>();
        for (int i = opens.size() - 1; i >= 0; i--) if (opens.get(i).kind == Kind.PENDING) out.add(0, opens.remove(i));
        return out;
    }

    /** The open requests of a kind, in the order they were accepted (a copy). */
    synchronized List<Open> opens(Kind kind) {
        List<Open> out = new ArrayList<Open>();
        for (Open open : opens) if (open.kind == kind) out.add(open);
        return out;
    }

    synchronized int count(Kind kind) {
        int n = 0;
        for (Open open : opens) if (open.kind == kind) n++;
        return n;
    }

    // --- the worker -------------------------------------------------------------------------------------------------------------------------

    /** True once no launch, admission, stop, or settlement callback is still in flight for this lifecycle. */
    synchronized boolean isSettled() {
        return (state == State.GONE || state == State.QUARANTINED) && !admitting && settlingOp == null && current == null;
    }

    /** Launch and stop run on the broker's executor; if that has been shut down (a late result after shutdown) on a thread of their own. */
    private void submit(Runnable task) {
        try {
            broker.executor.execute(task);
        } catch (RejectedExecutionException shut) {
            broker.runFallback("acp-life-" + id, task);
        }
    }

    /** What the writer thread of an adapter does with a stdin that is closed. */
    static void closeQuietly(OutputStream stdin) {
        try { stdin.close(); } catch (IOException ignored) { }
    }

}
