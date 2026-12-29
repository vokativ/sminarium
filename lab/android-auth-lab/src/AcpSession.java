package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

import static com.vokativ.phoneagent.authlab.AcpBroker.Reply;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.Conn;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.Kind;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.Open;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.Reason;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.StartFailure;
import static com.vokativ.phoneagent.authlab.AcpLifecycle.Waiter;

/**
 * One ACP session of the broker (docs/ACP.md): its durable log and state, and the state machine around them (queued, starting, idle,
 * running, requires_action, parked, failed). The adapter process, a launch in flight, the reservation of the slot and the device gate, the
 * one stop operation and the list of open requests are NOT here: they belong to the session's {@link AcpLifecycle} (docs/ACP.md 9.7),
 * and every change to them goes through it.
 *
 * Threads and locks. Every field is guarded by this object's monitor. Pollers wait on it (wait/notifyAll, so an event wakes
 * them at once). Per adapter there are three threads: a reader that parses stdout line by line and applies every frame under the
 * lock, a writer that drains a queue into stdin (so a full pipe never blocks a lock holder) and a stderr pump; while an adapter starts, the
 * lifecycle's worker runs initialize and session/new or revival and waits for each answer. The lock is never held across a call out of
 * this class that can block: the device gate, the launcher, a process stop. Those are made by the lifecycle's worker or by the caller
 * after it has released the lock. The lifecycle's own monitor is innermost: this monitor, then the lifecycle's, never the other way.
 *
 * Invariants the rest of the broker relies on:
 *  - A new adapter is started only when the lifecycle is gone and an admission (slot and gate) was granted; it ends only through
 *    AcpLifecycle.stop, which answers every open request once and elects the one stop operation. A stop that cannot confirm quarantines the
 *    session: failed/not_stopped, slot and gate kept (the Callbacks below).
 *  - The session holds the device gate in the states starting, running and requires_action (setState tells the lifecycle), while a stop of a
 *    gated adapter is under way and while quarantined; never while idle or parked.
 *  - A prompt is an open request of the lifecycle from its acceptance to its end; at most one at a time. A pending request or a settings call
 *    cannot outlive its adapter or its turn.
 *  - Every phone prompt and every set_mode / set_config_option request gets exactly one response event (the adapter's, or a synthesized
 *    one when its adapter ends; a restart reads the log before it synthesizes anything), and every turn ends with exactly one host turn_ended.
 *  - A prompt that arrives while a turn exists waits in sendNext (docs/ACP.md 6.4): not an open request of the lifecycle, so its one terminal answer
 *    is the session's own: it leaves the list only through promoteNext (after a normal end of the turn before it, on the same adapter, the gate kept) or
 *    dropOne (a synthesized cancelled response and queue_dropped); the turn's end, cancel, close, stall, expiry and a restart all end in one of the two.
 */
final class AcpSession {
    static final Pattern CLIENT = Pattern.compile("[A-Za-z0-9_-]{16,64}");
    private static final int RPC_IDS = 256;
    /** Per adapter: set_mode / set_config_option calls it has not answered (docs/ACP.md 6.2); the queue's own bounds are the connection's (AcpLifecycle.Conn). */
    private static final int MAX_SETTINGS = 16;
    private static final long DAY_MILLIS = 24L * 3600 * 1000;
    private static final int ERR_AUTH = -32000, ERR_METHOD = -32601, ERR_INVALID_PARAMS = -32602, ERR_INTERNAL = -32603;

    /** This turn showed that the provider answered (the context's `used` grew in a usage update): see finishPrompt. Lock held. */
    private boolean modelUsed;
    /** A mode the user chose while the session was parked, not yet confirmed by the adapter (review of #147): kept apart from an import's wishes. Lock held. */
    private Object parkedMode;
    /** The mode the adapter last confirmed, kept while parkedMode is pending (the snapshot shows the wish meanwhile): what a refused wish rolls back to. Lock held. */
    private Object parkedModeFrom;
    /** Config options changed while parked (D94): forced on revival even if the adapter omits configOptions from session/load or session/resume. */
    private Map<String, Object> parkedConfig = new LinkedHashMap<String, Object>();
    /** The last value the adapter confirmed for each option in parkedConfig (the snapshot shows the wish meanwhile): put back if the revival cannot apply the wish. Lock held. */
    private Map<String, Object> parkedConfirmed = new LinkedHashMap<String, Object>();
    /** The options this revival's adapter itself reported in a config_option_update since the setup began: their value is the adapter's own word, so a refused wish never rolls them back. Lock held. */
    private final Set<String> optionsReportedByUpdate = new HashSet<String>();
    /** True once this adapter itself reported its modes (a session/new, load or resume answer, or its own current_mode_update); false from the start of every
     * setup, so a mode list remembered from an earlier adapter never confirms Vibe's mode (review of #147). Not saved: a restarted host revives first. Lock held. */
    private boolean modesFresh;
    /** Marks a failed restore of a mode chosen while parked (applyConfig), so refuseTurn says "mode", not "model". */
    private static final String MODE_FAILURE = "mode: ";
    /** Vibe 3.2.9 replaced custom sandboxed.toml with an override of built-in accept-edits; older state.json files have schema 0 and are migrated once on load. */
    private static final int VIBE_MODE_SCHEMA_CURRENT = 2;
    private int vibeModeSchema;
    private long lastUsed, usedAtStart;

    /** True if {@code id} is one of the modes the agent listed (modes.availableModes). Lock held. */
    private boolean offeredMode(Object id) {
        List<Object> list = modes == null ? null : AcpJson.list(modes.get("availableModes"));
        if (list != null) for (Object each : list) { Map<String, Object> m = AcpJson.map(each); if (m != null && id != null && id.equals(m.get("id"))) return true; }
        return false;
    }

    /** The prompt answer counts tokens (agy reports them only there). */
    private static boolean answerHasTokens(Map<String, Object> result) {
        Map<String, Object> usage = result == null ? null : AcpJson.map(result.get("usage"));
        if (usage == null) return false;
        for (String key : new String[] {"outputTokens", "totalTokens", "inputTokens"}) {
            Long n = AcpJson.integer(usage.get(key));
            if (n != null && n > 0) return true;
        }
        return false;
    }

    private static final class Turn {
        long seq;
        double started;
        Object requestId; // the phone's JSON-RPC id
        Map<String, Object> params; // the phone's params, as sent (not redacted): forwarded to the adapter
        boolean sent;
    }

    /** A prompt that waits for the running turn (docs/ACP.md 6.4): the phone's id, its params as sent (forwarded when its turn starts), the seq of its client event and when it was accepted. */
    private static final class Queued {
        Object requestId;
        Map<String, Object> params;
        long seq;
        double since;
    }

    /** Whether the harness deleted its own copy of the conversation (docs/ACP.md 6.6): copy is deleted, kept, unsupported or none; reason in plain words, or null. */
    static final class HarnessCopy {
        final String copy, reason;

        HarnessCopy(String copy, String reason) { this.copy = copy; this.reason = reason; }
    }

    /** The turn ends after which the next queued prompt is sent (docs/ACP.md 6.4); every other end drops the queue. */
    private static final Set<String> NORMAL_STOPS = new HashSet<String>(java.util.Arrays.asList("end_turn", "max_tokens", "max_turn_requests", "refusal"));
    /** The delete request of a harness that implements it without advertising it (docs/ACP.md 6.6): read from its source, not run. */
    private static final Map<String, String> DELETE_EXTENSIONS = new java.util.HashMap<String, String>();
    static { DELETE_EXTENSIONS.put("vibe", "_session/delete"); }

    private static final class Pending {
        String id, kind, method;
        double since, expires;
        /** Asked in a turn the Claude app started: it is that app's to answer, not the phone's (docs/ACP.md 6.10). */
        boolean nativeOrigin;
        Object adapterId; // the adapter's own id, a Num or a String
        Map<String, Object> frame; // the request as logged: redacted, id replaced
        List<String> options = new ArrayList<String>();
    }

    private static final class Forwarded {
        final String method;
        final Object phoneId;
        final Object extra; // set_mode: the mode id; set_config_option: {configId, value}
        final long seq; // the phone's client event: a restart looks for the answer after it

        Forwarded(String method, Object phoneId, Object extra, long seq) { this.method = method; this.phoneId = phoneId; this.extra = extra; this.seq = seq; }
    }


    private static final class RpcRecord {
        final String hash;
        final long seq;
        final double t;

        RpcRecord(String hash, long seq, double t) { this.hash = hash; this.seq = seq; this.t = t; }
    }


    final AcpBroker broker;
    final String id, harness;
    final File dir, work, pad;
    private final AcpLog log;
    private final AcpLifecycle life;
    private boolean logOpened;
    /** The log was closed by a delete or a shutdown: a transition reported afterwards (a stop that ends after the bounded wait) changes state.json but writes no event. */
    private boolean logClosed;
    /**
     * Fork leases on this session as the source (docs/ACP.md 6.8): one per fork under way, plus one per fork whose adapter could not be confirmed stopped, until it is.
     * While it is above zero the session is not deleted and takes no new prompt: the fork's adapter reads this session's directory and the transcript copy
     * must still describe the same conversation. Guarded by this.
     */
    private int forks;

    private String title, state = "queued", queueReason;
    private double created, updated, parkedAt;
    private boolean hasParkedAt;
    private boolean elicitationForm = true, elicitationUrl = true, booleanOptions = true;
    private Map<String, Object> createConfig = new LinkedHashMap<String, Object>(), desiredConfig = new LinkedHashMap<String, Object>();
    /** Options a revival could not put back (only the model): the value the session wants, though the snapshot shows what the adapter runs on. Tried again at every revival. */
    private Map<String, Object> unrestored = new LinkedHashMap<String, Object>();
    private String acpSessionId;
    private Long protocolVersion;
    private Map<String, Object> agentCapabilities, agentInfo, modes, error, lastTurn, controller;
    private List<Object> authMethods, configOptions;
    private boolean contextReset;
    /** The session was made by an import (docs/ACP.md 6.7): the harness's own session it holds is "imported" in the harness's list. Saved. */
    private boolean imported;
    private boolean titleByUser; // the title is the user's first line because that prompt carried the preferences note; the harness's title never replaces it
    private long nextRequest = 1, cachedHead, cachedTail = 1, rawFromCache = 1;
    private final LinkedHashMap<String, RpcRecord> rpcIds = new LinkedHashMap<String, RpcRecord>();
    private final Map<String, Map<String, Object>> toolCalls = new LinkedHashMap<String, Map<String, Object>>();
    /** The newest message of the running turn, for the asks classifier (docs/ACP.md 8A); never saved. */
    private final AcpAsks.TurnText turnText = new AcpAsks.TurnText();
    private boolean queuedAnnounced;
    /** The prompts waiting for the running turn, in the order they are sent (docs/ACP.md 6.4). Each leaves only through promoteNext (sent) or dropOne (answered, never sent). */
    private final List<Queued> sendNext = new ArrayList<Queued>();
    /** The adapter takes `_session/steering` (its initialize said _meta.steering.supported, docs/ACP.md 6.5). */
    private boolean steering;
    /** A delete is under way (it asks the harness first): a second one is refused. */
    private boolean deleteClaimed;
    /** The current epoch's adapter has reported its config options (session/new, load, resume or a set answer). Options kept from the epoch before never count as that report. */
    private boolean optionsReported;
    private boolean cancelSent;
    private long idleSinceMillis, lastOutputMillis, cancelDeadlineMillis;
    private String cancelReason; // what a forced stop of the running turn is called: cancelled, adapter_stalled
    private String forcedPark; // parked why of a forced stop, or null

    // --- Continue in Claude (docs/ACP.md 6.10) ---------------------------------------------------------------------------------

    /** A /remote-control call in flight: the adapter it went to, whether it connects or disconnects, and the words the adapter answered with (kept here, never logged: they carry the session link). */
    private static final class RcOp {
        final Conn conn;
        final boolean connect;
        final String sessionId;
        final StringBuilder text = new StringBuilder();

        RcOp(Conn conn, boolean connect, String sessionId) { this.conn = conn; this.connect = connect; this.sessionId = sessionId; }

        void take(Map<String, Object> update) {
            Map<String, Object> content = AcpJson.map(update, "content");
            String words = content != null && "text".equals(AcpJson.str(content, "type")) ? AcpJson.str(content, "text") : null;
            if (words != null && text.length() < 4096) text.append(words);
        }
    }

    /** The task's setting (saved): connect the adapter's /remote-control so the Claude app can continue this session. Lock held for every rc and native field below. */
    private boolean rcWanted;
    /** Of the live adapter rcOwner only: idle (not connected), connecting, connected, failed (rcReason says why). A new adapter starts at idle. */
    private String rcState = "idle", rcReason;
    private Conn rcOwner;
    /** The live adapter advertised its own /remote-control (available_commands_update); the only thing that lets the host send it. */
    private boolean rcOffered;
    private RcOp rcOp;
    /** After a call the adapter could not take now (Claude working) or a failed disconnect: not again before this time. */
    private long rcRetryAfterMillis, lastTurnEndMillis, nativeEndedMillis;
    private int epochTurns;
    /** A turn the Claude app started runs on the live adapter: the phone only watches (writer "claude"). nativeQueued: a message typed there waits behind the phone's turn. */
    private boolean nativeTurn, nativeQueued, nativeCancelled, nativeStalled, nativeUsed, rcUnsure, nativeResultSeen;
    /** When a Stop (or the stall) was sent to a turn of the Claude app: past this, with the turn not confirmed over, the adapter is stopped for good. */
    private long nativeStopBy;
    private final Set<String> nativeTools = new HashSet<String>();
    /** After the adapter of a connection left live and before its stop is confirmed: the process may still take a message from the Claude app (retired, contained). */
    private boolean rcStopping;
    /** The streams (kind and message id, or tool call) that end inside a Claude session link or the start of one, with the characters that matter: a later piece of such a stream is cut where it continues the link. */
    private final Map<String, String> chunkTails = new java.util.LinkedHashMap<String, String>() {
        @Override protected boolean removeEldestEntry(Map.Entry<String, String> eldest) {
            if (size() <= 256) return false;
            if (lostTails.size() < 4096) lostTails.add(eldest.getKey()); else tailsSaturated = true;
            return true;
        }
    };
    private final Set<String> lostTails = new HashSet<String>();
    /** True once more streams were dropped than {@code lostTails} can name: from then on a stream without a tail is taken to end inside a link (a word lost, never a link). */
    private boolean tailsSaturated;
    private long transcriptHead = -1;
    /** The compacted log of the head it was made for; soft, so the garbage collector may take it (up to 8 MiB of parsed JSON per session). */
    private java.lang.ref.SoftReference<List<Map<String, Object>>> transcriptCache;

    private AcpSession(AcpBroker broker, String id, String harness, File dir) {
        this.broker = broker; this.id = id; this.harness = harness; this.dir = dir;
        work = new File(dir, "work");
        pad = new File(dir, "pad");
        log = new AcpLog(dir);
        life = new AcpLifecycle(broker, this, id, harness, work, new File(dir, "ownership.json"), new Callbacks());
    }

    // --- creation and recovery -----------------------------------------------------------------------------------

    static AcpSession create(AcpBroker broker, String id, String harness, String title, Map<String, Object> config, boolean elicitationForm,
                             boolean elicitationUrl, boolean booleanOptions, boolean continueNative, File dir) throws IOException {
        AcpSession s = new AcpSession(broker, id, harness, dir);
        synchronized (s) {
            s.title = AcpFrames.cleanTitle(title); s.createConfig = config; s.desiredConfig = new LinkedHashMap<String, Object>(config);
            if ("vibe".equals(harness)) s.vibeModeSchema = VIBE_MODE_SCHEMA_CURRENT;
            s.elicitationForm = elicitationForm; s.elicitationUrl = elicitationUrl; s.booleanOptions = booleanOptions;
            s.rcWanted = continueNative && AcpAdapters.continuesNative(harness);
            s.created = s.updated = broker.now();
            s.openLog();
            s.host("session_created");
            s.life.initOwnership();
            s.save();
        }
        return s;
    }

    // --- import and fork (docs/ACP.md 6.7 and 6.8) ---------------------------------------------------------------------------

    /** What a one-shot operation learned from the adapter about the session it made or brought: the adapter's own id, its capabilities (from initialize), its modes and options. */
    static final class Adopted {
        final String sessionId;
        final Long protocolVersion;
        final Map<String, Object> capabilities, agentInfo, modes;
        final List<Object> authMethods, configOptions;
        final boolean steering;

        /** init: the result of initialize; result: the result of the call that made the session live (load, resume), or null. */
        Adopted(Map<String, Object> init, Map<String, Object> result, String sessionId) {
            this.sessionId = sessionId;
            protocolVersion = AcpJson.integer(init.get("protocolVersion"));
            Map<String, Object> caps = AcpJson.map(init, "agentCapabilities");
            capabilities = AcpJson.map(AcpFrames.clean(caps == null ? new LinkedHashMap<String, Object>() : caps, "agentCapabilities", new boolean[1]));
            List<Object> methods = AcpJson.list(init.get("authMethods"));
            authMethods = methods == null ? new ArrayList<Object>() : AcpJson.list(AcpFrames.clean(methods, "authMethods", new boolean[1]));
            Map<String, Object> info = AcpJson.map(init, "agentInfo");
            agentInfo = info == null ? null : AcpJson.map(AcpFrames.clean(info, "agentInfo", new boolean[1]));
            Map<String, Object> steer = AcpJson.map(AcpJson.map(init, "_meta"), "steering");
            steering = steer != null && AcpJson.isTrue(steer.get("supported"));
            Map<String, Object> newModes = result == null ? null : AcpJson.map(result, "modes");
            modes = newModes == null ? null : AcpJson.map(AcpFrames.clean(newModes, "modes", new boolean[1]));
            List<Object> options = result == null ? null : AcpJson.list(result.get("configOptions"));
            configOptions = options == null ? null : AcpJson.list(AcpFrames.clean(options, "configOptions", new boolean[1]));
        }
    }

    /** One item of an import's replay: an update as the adapter sent it, or one user message (its text chunks joined). */
    private static final class Replayed {
        Map<String, Object> frame;
        boolean user, hasText;
        String messageId;
        StringBuilder text;
    }

    /**
     * The replay of a load in the order it will be written (docs/ACP.md 6.7): every update stays, except that the user_message_chunks of one message (the same
     * messageId, wherever they are, or adjacent ones that have none) become one item at the place of the first chunk. Only text blocks are joined; the other blocks of
     * a user message are dropped, and a user message with no text block at all is dropped whole. An update for another session than the one imported is dropped.
     */
    private static List<Replayed> replayed(List<Map<String, Object>> frames, String sessionId) {
        List<Replayed> out = new ArrayList<Replayed>();
        Map<String, Replayed> byMessage = new java.util.HashMap<String, Replayed>();
        Replayed last = null;
        for (Map<String, Object> frame : frames) {
            Map<String, Object> params = AcpJson.map(frame, "params"), update = AcpJson.map(params, "update");
            if (update == null) continue;
            String sid = AcpJson.str(params, "sessionId");
            if (sid != null && !sid.equals(sessionId)) continue;
            if (!"user_message_chunk".equals(AcpJson.str(update, "sessionUpdate"))) {
                Replayed one = new Replayed();
                one.frame = frame;
                out.add(one);
                last = null;
                continue;
            }
            String messageId = AcpJson.str(update, "messageId");
            Replayed group = messageId != null ? byMessage.get(messageId) : (last != null && last.messageId == null ? last : null);
            if (group == null) {
                group = new Replayed();
                group.user = true; group.messageId = messageId; group.text = new StringBuilder();
                out.add(group);
                if (messageId != null) byMessage.put(messageId, group);
            }
            last = group;
            Map<String, Object> content = AcpJson.map(update, "content");
            if (content != null && "text".equals(content.get("type")) && content.get("text") instanceof String) { group.text.append((String) content.get("text")); group.hasText = true; }
        }
        for (Iterator<Replayed> it = out.iterator(); it.hasNext(); ) { Replayed one = it.next(); if (one.user && !one.hasText) it.remove(); } // a user message with no text block has nothing to show
        return out;
    }

    /** Whether the adapter's initialize advertised session/list, session/fork (docs/ACP.md 6.7, 6.8): sessionCapabilities.list / .fork, an object or true. */
    static boolean canList(Map<String, Object> capabilities) { return sessionCapability(capabilities, "list"); }

    static boolean canFork(Map<String, Object> capabilities) { return sessionCapability(capabilities, "fork"); }

    private static boolean sessionCapability(Map<String, Object> capabilities, String name) {
        Map<String, Object> sessionCaps = AcpJson.map(capabilities, "sessionCapabilities");
        return sessionCaps != null && sessionCaps.get(name) != null && !Boolean.FALSE.equals(sessionCaps.get(name));
    }

    /**
     * A parked session made from one of the harness's own (docs/ACP.md 6.7). The log is session_created, a host imported {harness_session_id, cwd, events}, then the
     * replay: updates as the adapter sent them, marked _meta["phoneagent/imported"], and each replayed user message as one client event (imported:true, a synthetic
     * session/prompt "imp-<n>", the client "imported"). harnessCwd is the adapter's own cwd of the session (null if it was not found); harnessTitle its title, used when
     * the body gave none, then the last session_info_update of the replay. The log cap applies as the events are written.
     */
    static AcpSession createImported(AcpBroker broker, String id, String harness, String title, String harnessTitle, String harnessCwd, Adopted adopted,
                                     List<Map<String, Object>> frames, File dir, Map<String, Object> config) throws IOException {
        AcpSession s = new AcpSession(broker, id, harness, dir);
        List<Replayed> items = replayed(frames, adopted.sessionId);
        synchronized (s) {
            String named = title != null ? title : harnessTitle;
            if (named == null) for (Replayed item : items) {
                Map<String, Object> update = item.user ? null : AcpJson.map(AcpJson.map(item.frame, "params"), "update");
                String found = update != null && "session_info_update".equals(AcpJson.str(update, "sessionUpdate")) ? AcpJson.str(update, "title") : null;
                if (found != null && !found.isEmpty()) named = found;
            }
            s.title = AcpFrames.cleanTitle(named == null ? "" : named);
            s.imported = true;
            if ("vibe".equals(harness)) s.vibeModeSchema = VIBE_MODE_SCHEMA_CURRENT;
            s.adopt(adopted);
            s.desiredConfig.putAll(config); s.unrestored.putAll(config); // the wanted settings of an import: put back at the first revival
            s.parkedWithoutAdapter();
            s.life.initOwnership();
            s.openLog();
            s.host("session_created");
            s.host("imported", "harness_session_id", adopted.sessionId, "cwd", harnessCwd, "events", AcpJson.num(items.size()));
            int user = 0;
            for (Replayed item : items) {
                boolean[] cut = new boolean[1];
                if (item.user) {
                    Map<String, Object> block = AcpJson.object("type", "text", "text", item.text.toString());
                    Map<String, Object> frame = AcpJson.object("jsonrpc", "2.0", "id", "imp-" + (++user), "method", "session/prompt",
                        "params", AcpJson.object("prompt", new ArrayList<Object>(java.util.Collections.singletonList(block))));
                    Map<String, Object> clean = cleaned(frame, cut);
                    clean.put("id", "imp-" + user);
                    if (cut[0]) tag(clean, "phoneagent/truncated", Boolean.TRUE);
                    long seq = s.emit("client", "client", "imported", "msg", clean, "imported", Boolean.TRUE);
                    if (cut[0]) s.host("truncated", "seq", AcpJson.num(seq));
                    continue;
                }
                Map<String, Object> msg = cleaned(item.frame, cut);
                AcpOutputImages.spill(item.frame, msg, s.dir.toPath());
                long seq = s.log.nextSeq();
                tag(msg, "phoneagent/seq", AcpJson.num(seq));
                tag(msg, "phoneagent/imported", Boolean.TRUE);
                if (cut[0]) tag(msg, "phoneagent/truncated", Boolean.TRUE);
                s.emit("update", "msg", msg);
                if (cut[0]) s.host("truncated", "seq", AcpJson.num(seq));
            }
            s.save();
        }
        return s;
    }

    /** What a fork needs of its source, taken under the source's monitor in one go (docs/ACP.md 6.8): the checks, the settings, and a copy of the compacted transcript. */
    static final class ForkSource {
        /** Not null: the answer (the fork is refused, nothing else is set). */
        Reply refused;
        String id, title, acpSessionId;
        File work, dir; // dir: the source's session directory (its media directory holds the pictures the copied transcript names)
        Map<String, Object> capabilities, modes, createConfig, desiredConfig, unrestored;
        List<Object> configOptions;
        boolean elicitationForm, elicitationUrl, booleanOptions;
        int vibeModeSchema;
        long nextRequest, head;
        List<Map<String, Object>> transcript;
    }

    /**
     * The checks of a fork in the contract's order (the adapter must advertise fork: 400 unsupported; no turn: 409 turn_active; an adapter session id: 409 not_ready)
     * and, if they pass, the source's settings and its compacted transcript as of now.
     */
    synchronized ForkSource forkSource() {
        ForkSource out = new ForkSource();
        if (life.isDeleted() || life.isDeleting()) { out.refused = Reply.error(404, "not_found", "no such session"); return out; }
        // The same monitor as claimDelete: a fork and a delete of one session never both pass (the delete claims first, or the lease does, not both).
        if (deleteClaimed) { out.refused = Reply.error(409, "busy", "this session is being deleted"); return out; }
        if (agentCapabilities != null && !canFork(agentCapabilities)) { out.refused = Reply.error(400, "unsupported", "this agent cannot fork a session"); return out; }
        if (turn() != null) { out.refused = Reply.error(409, "turn_active", "a turn is running or waiting; stop it or wait before forking"); return out; }
        if (acpSessionId == null || agentCapabilities == null) { out.refused = Reply.error(409, "not_ready", "the session has no agent session yet; send a prompt first, or wait until it is ready"); return out; }
        try {
            openLog();
            out.transcript = new ArrayList<Map<String, Object>>();
            for (Map<String, Object> event : compacted()) out.transcript.add(AcpJson.map(AcpJson.copy(event)));
            out.head = log.head();
        } catch (IOException failed) {
            out.refused = Reply.error(500, "internal", "the session log cannot be read");
            return out;
        }
        out.id = id; out.title = title; out.acpSessionId = acpSessionId; out.work = work; out.dir = dir; out.capabilities = agentCapabilities;
        out.modes = AcpJson.map(AcpJson.copy(modes)); out.configOptions = AcpJson.list(AcpJson.copy(configOptions));
        out.createConfig = AcpJson.map(AcpJson.copy(createConfig)); out.desiredConfig = AcpJson.map(AcpJson.copy(desiredConfig)); out.unrestored = AcpJson.map(AcpJson.copy(unrestored));
        out.elicitationForm = elicitationForm; out.elicitationUrl = elicitationUrl; out.booleanOptions = booleanOptions; out.vibeModeSchema = vibeModeSchema; out.nextRequest = nextRequest;
        forks++; // the lease: the caller ends it (endFork) when the fork has settled
        return out;
    }

    /** Another lease on this session as a fork source (an unconfirmed fork adapter that may still read its directory). */
    synchronized void beginFork() { forks++; }

    /** A fork settled (or its adapter was confirmed stopped): one lease less. */
    synchronized void endFork() { if (forks > 0) forks--; }

    /**
     * The delete route claims the session before it asks the harness: null if it is claimed, else the refusal (409 busy: a delete of it is already under way,
     * or a fork holds it as its source, whose adapter reads its directory and loads the harness's copy). The lease and the claim are decided under this one monitor
     * with forkSource's check of the claim, so a fork and a delete cannot overlap.
     */
    synchronized Reply claimDelete() { return claimDelete(false); }

    /**
     * ifEmpty (issue #118, review round of PR #123): the delete is for an empty conversation the user left and wrote nothing in. It is claimed only while
     * the session is still empty (no turn, no finished turn, no waiting question, nothing queued), decided under this monitor, which is also the one a
     * prompt is accepted under: a message that got in first makes this 409 not_empty, and once the claim is made a prompt is refused (busy), so a message can
     * never be accepted into a conversation whose delete is under way.
     */
    synchronized Reply claimDelete(boolean ifEmpty) {
        if (ifEmpty && (turn() != null || nativeUsed || nativeTurn || rcEngaged() || rcOp != null || rcStopping || (rcWanted && life.state() != AcpLifecycle.State.GONE) || (lastTurn != null && !lastTurn.isEmpty()) || !sendNext.isEmpty() || !pendingList().isEmpty()))
            return Reply.error(409, "not_empty", "this conversation is not empty any more, so it was kept");
        if (forks > 0) return Reply.error(409, "busy", "a fork of this session is under way; delete it when the fork has settled");
        if (deleteClaimed || life.isDeleting() || life.isDeleted()) return Reply.error(409, "busy", "this session is already being deleted");
        deleteClaimed = true;
        return null;
    }

    /**
     * A parked session that is a fork of another (docs/ACP.md 6.8): the new adapter session, the source's remembered settings, and a log of session_created, a host
     * forked {from, at_seq}, then a copy of the source's compacted transcript, renumbered from here (the source's own session_created left out).
     */
    static AcpSession createForked(AcpBroker broker, String id, String harness, String title, Adopted adopted, ForkSource source, File dir) throws IOException {
        AcpSession s = new AcpSession(broker, id, harness, dir);
        synchronized (s) {
            s.title = AcpFrames.cleanTitle(title != null ? title : source.title);
            s.createConfig = source.createConfig == null ? new LinkedHashMap<String, Object>() : source.createConfig;
            s.desiredConfig = source.desiredConfig == null ? new LinkedHashMap<String, Object>() : source.desiredConfig;
            s.unrestored = source.unrestored == null ? new LinkedHashMap<String, Object>() : source.unrestored;
            s.elicitationForm = source.elicitationForm; s.elicitationUrl = source.elicitationUrl; s.booleanOptions = source.booleanOptions;
            s.vibeModeSchema = source.vibeModeSchema;
            s.modes = source.modes; s.configOptions = source.configOptions; // what the source runs on: a revival puts it back
            s.nextRequest = source.nextRequest; // the copied request events keep their ids; a new request must not reuse one
            long epoch = 0;
            for (Map<String, Object> event : source.transcript) { Long e = AcpJson.integer(event.get("epoch")); if (e != null) epoch = Math.max(epoch, e); }
            s.life.restoreEpoch((int) epoch); // the next adapter is a later epoch than every copied event
            s.adopt(adopted);
            s.parkedWithoutAdapter();
            s.life.initOwnership();
            s.openLog();
            s.host("session_created");
            s.host("forked", "from", source.id, "at_seq", AcpJson.num(source.head));
            for (Map<String, Object> event : source.transcript) {
                Map<String, Object> inner = AcpJson.map(event, "event");
                if ("host".equals(event.get("kind")) && inner != null && "session_created".equals(inner.get("type"))) continue;
                s.emitCopied(event, source.dir);
            }
            s.save();
        }
        return s;
    }

    /** Lock held. The adapter's own session and what initialize said (the same fields a start publishes). */
    private void adopt(Adopted adopted) {
        acpSessionId = adopted.sessionId; protocolVersion = adopted.protocolVersion; agentCapabilities = adopted.capabilities; authMethods = adopted.authMethods;
        agentInfo = adopted.agentInfo; steering = adopted.steering; contextReset = false;
        if (adopted.modes != null) modes = adopted.modes;
        if (adopted.configOptions != null) configOptions = adopted.configOptions;
    }

    /** Lock held. A session that was made without an adapter running is parked. */
    private void parkedWithoutAdapter() {
        created = updated = broker.now();
        state = "parked"; parkedAt = created; hasParkedAt = true;
    }

    /** Lock held. One event of another log, copied: the same body, the next seq of this log (and the seq stamped into an update's _meta). A spilled picture it names is copied from {@code sourceDir}'s media directory. */
    private void emitCopied(Map<String, Object> source, File sourceDir) throws IOException {
        long seq = log.nextSeq();
        Map<String, Object> event = new LinkedHashMap<String, Object>(); // the line must start {"seq":N,
        event.put("seq", AcpJson.num(seq));
        for (Map.Entry<String, Object> field : source.entrySet()) if (!field.getKey().equals("seq")) event.put(field.getKey(), field.getValue());
        Map<String, Object> update = AcpTranscript.update(event);
        if (update != null && sourceDir != null) AcpOutputImages.carry(update, sourceDir, dir.toPath()); // the transcript snapshot is already a copy: dropping a uri changes only the fork
        Map<String, Object> meta = update == null ? null : AcpJson.map(update.get("_meta"));
        if (meta != null && meta.containsKey("phoneagent/seq")) meta.put("phoneagent/seq", AcpJson.num(seq));
        if (meta != null) meta.remove("phoneagent/folded"); // it names seqs of the source's log
        log.append(seq, AcpJson.write(event));
        updated = broker.now();
        appended();
    }

    /** Whether this session was made by importing that session of that harness (docs/ACP.md 6.7). */
    synchronized boolean importedFrom(String harnessName, String adapterSessionId) {
        return imported && harness.equals(harnessName) && adapterSessionId.equals(acpSessionId);
    }

    /** The adapter's own session id of this session, or null before it has one (docs/ACP.md 6.7: what the importable count compares against). */
    synchronized String adapterSessionId() { return acpSessionId; }

    /** The adapter session id of this session if it is of that harness and still on the board (not deleted, not being deleted), else null. */
    String boardIdOf(String harnessName) {
        if (!harness.equals(harnessName) || life.isDeleting() || life.isDeleted()) return null;
        return adapterSessionId();
    }

    /**
     * Reads state.json. A session that was running gets host_restarted and turn_ended host_restarted, its pending requests
     * request_lost, and becomes parked; one that was only idle, starting or queued becomes parked. A session that was saved failed/not_stopped
     * stays quarantined until the startup containment says its processes are gone (startupContained), then it is parked (docs/ACP.md 9.7). The
     * log is opened (and indexed) only when there is something to write to it; otherwise on first use.
     */
    static AcpSession load(AcpBroker broker, File dir, boolean startupContained) throws IOException {
        Map<String, Object> saved = AcpJson.map(AcpJson.parse(new String(Files.readAllBytes(new File(dir, "state.json").toPath()), StandardCharsets.UTF_8)));
        if (saved == null) throw new IOException("state.json is not an object");
        String harness = AcpJson.str(saved, "harness");
        if (harness == null) throw new IOException("state.json has no harness");
        AcpSession s = new AcpSession(broker, dir.getName(), harness, dir);
        synchronized (s) {
            s.title = AcpFrames.cleanTitle(AcpJson.str(saved, "title")); // an older file may hold a title that was never redacted
            s.created = number(saved.get("created"), broker.now());
            s.updated = number(saved.get("updated"), s.created);
            s.state = AcpJson.str(saved, "state") == null ? "parked" : AcpJson.str(saved, "state");
            Long e = AcpJson.integer(saved.get("epoch"));
            s.life.restoreEpoch(e == null ? 0 : e.intValue());
            Map<String, Object> features = AcpJson.map(saved, "features");
            if (features != null) {
                s.elicitationForm = !Boolean.FALSE.equals(features.get("elicitation_form"));
                s.elicitationUrl = !Boolean.FALSE.equals(features.get("elicitation_url"));
                s.booleanOptions = !Boolean.FALSE.equals(features.get("boolean_options"));
            }
            Map<String, Object> remote = AcpJson.map(saved, "remote");
            s.rcWanted = remote != null && AcpJson.isTrue(remote.get("wanted")) && AcpAdapters.continuesNative(harness);
            s.nativeUsed = remote != null && AcpJson.isTrue(remote.get("used")) && AcpAdapters.continuesNative(harness);
            Map<String, Object> config = AcpJson.map(saved, "config"), desired = AcpJson.map(saved, "desired_config");
            if (config != null) s.createConfig = config;
            if (desired != null) s.desiredConfig = desired;
            if (AcpJson.map(saved, "unrestored") != null) s.unrestored = AcpJson.map(saved, "unrestored");
            s.parkedMode = saved.get("parked_mode") instanceof String ? saved.get("parked_mode") : null;
            s.parkedModeFrom = saved.get("parked_mode_from") instanceof String ? saved.get("parked_mode_from") : null;
            if (AcpJson.map(saved, "parked_config") != null) s.parkedConfig = AcpJson.map(saved, "parked_config");
            if (AcpJson.map(saved, "parked_confirmed") != null) s.parkedConfirmed = AcpJson.map(saved, "parked_confirmed");
            Map<String, Object> acp = AcpJson.map(saved, "acp");
            if (acp != null) {
                s.acpSessionId = AcpJson.str(acp, "session_id");
                s.protocolVersion = AcpJson.integer(acp.get("protocol_version"));
                s.agentCapabilities = AcpJson.map(acp, "agent_capabilities");
                s.authMethods = AcpJson.list(acp.get("auth_methods"));
                s.contextReset = AcpJson.isTrue(acp.get("context_reset"));
                s.steering = AcpJson.isTrue(acp.get("steering"));
            }
            s.imported = AcpJson.isTrue(saved.get("imported"));
            s.titleByUser = AcpJson.isTrue(saved.get("title_by_user"));
            s.agentInfo = AcpJson.map(saved, "agent_info");
            s.modes = AcpJson.map(saved, "modes");
            s.configOptions = AcpJson.list(saved.get("config_options"));
            s.controller = AcpJson.map(saved, "controller");
            s.lastTurn = AcpJson.map(saved, "last_turn");
            s.error = AcpJson.map(saved, "error");
            Object parked = saved.get("parked_at");
            if (parked != null) { s.parkedAt = number(parked, 0); s.hasParkedAt = true; }
            Long next = AcpJson.integer(saved.get("next_request"));
            s.nextRequest = next == null ? 1 : next;
            Long head = AcpJson.integer(saved.get("head")), tail = AcpJson.integer(saved.get("tail")), raw = AcpJson.integer(saved.get("raw_from"));
            s.cachedHead = head == null ? 0 : head; s.cachedTail = tail == null ? 1 : tail; s.rawFromCache = raw == null ? 1 : raw;
            List<Object> ids = AcpJson.list(saved.get("rpc_ids"));
            if (ids != null) for (Object item : ids) {
                Map<String, Object> record = AcpJson.map(item);
                if (record == null || AcpJson.str(record, "id") == null || AcpJson.str(record, "sha") == null) continue;
                Long seq = AcpJson.integer(record.get("seq"));
                double t = number(record.get("t"), 0);
                if (broker.now() - t < DAY_MILLIS / 1000.0) s.rpcIds.put(AcpJson.str(record, "id"), new RpcRecord(AcpJson.str(record, "sha"), seq == null ? 0 : seq, t));
            }
            Map<String, Object> savedTurn = AcpJson.map(saved, "turn");
            Long vibeSchema = AcpJson.integer(saved.get("vibe_mode_schema"));
            s.vibeModeSchema = vibeSchema == null ? 0 : vibeSchema.intValue();
            boolean vibeMigrated = false;
            if ("vibe".equals(harness) && s.vibeModeSchema < VIBE_MODE_SCHEMA_CURRENT) {
                s.migrateLegacyVibeModes();
                s.vibeModeSchema = VIBE_MODE_SCHEMA_CURRENT;
                vibeMigrated = true; // persist after recovery/quarantine so pending state is never overwritten before recover() reads it
            }
            List<Object> savedPending = AcpJson.list(saved.get("pending")), savedSettings = AcpJson.list(saved.get("settings_pending")), savedQueue = AcpJson.list(saved.get("send_next"));
            boolean wasTurn = savedTurn != null;
            boolean wasLive = !(s.state.equals("parked") || s.state.equals("failed"));
            boolean wasQuarantined = s.error != null && "not_stopped".equals(AcpJson.str(s.error, "code"));
            boolean savedState = false;
            if (wasTurn || (savedPending != null && !savedPending.isEmpty()) || (savedSettings != null && !savedSettings.isEmpty()) || (savedQueue != null && !savedQueue.isEmpty())) {
                s.openLog();
                s.recover(savedTurn, savedPending, savedSettings, savedQueue);
                s.save();
                savedState = true;
            }
            // Startup containment (docs/ACP.md 9.7), failing closed: a session whose write-ahead record says (or may say: missing, damaged, unrecognised) that it owns
            // something, or that was saved live or quarantined, is quarantined until the startup sweep confirms. With a confirmed sweep the record is cleared durably
            // (a clearing that fails keeps it quarantined). There is no legacy format: anything that is not exactly the current record is unknown.
            boolean mayOwn = s.life.loadOwnership();
            boolean unconfirmed = !startupContained && (wasLive || wasTurn) && !wasQuarantined;
            boolean quarantine = wasQuarantined || mayOwn || unconfirmed;
            if (quarantine) {
                if (wasQuarantined || !startupContained) {
                    s.state = "failed";
                    if (!wasQuarantined) {
                        s.error = AcpJson.object("code", "not_stopped", "message", "the adapter could not be confirmed stopped");
                        s.host("uncontained", "epoch", AcpJson.num(s.life.epoch()));
                        s.save();
                        savedState = true;
                    }
                }
                s.life.restoreQuarantine(s.life.epoch(), startupContained);
            }
            if ((wasLive || wasTurn) && !(quarantine && (wasQuarantined || !startupContained)) && s.life.state() != AcpLifecycle.State.QUARANTINED) {
                s.state = "parked";
                s.error = null;
                s.parkedAt = broker.now(); s.hasParkedAt = true;
                s.save();
                savedState = true;
            }
            if (vibeMigrated && !savedState) s.save();
        }
        return s;
    }

    /**
     * A restart found work in flight. state.json is written after the log, so the log may know more than it does: before anything is
     * synthesized the log after the saved turn and settings requests is read for their ends. A request that already has its response
     * event, a turn that already has its turn_ended and a pending request that already has its end are not answered or ended twice
     * (docs/ACP.md 5.3 rule 3a: exactly one response). Lock held, log open.
     */
    private void recover(Map<String, Object> savedTurn, List<Object> savedPending, List<Object> savedSettings, List<Object> savedQueue) throws IOException {
        long from = Long.MAX_VALUE;
        if (savedTurn != null && AcpJson.integer(savedTurn.get("seq")) != null) from = AcpJson.integer(savedTurn.get("seq"));
        if (savedSettings != null) for (Object item : savedSettings) {
            Long seq = AcpJson.integer(AcpJson.map(item) == null ? null : AcpJson.map(item).get("seq"));
            if (seq != null) from = Math.min(from, seq);
        }
        if (savedQueue != null) for (Object item : savedQueue) {
            Long seq = AcpJson.integer(AcpJson.map(item) == null ? null : AcpJson.map(item).get("seq"));
            if (seq != null) from = Math.min(from, seq);
        }
        if (from == Long.MAX_VALUE) from = 0;
        Set<String> answered = new HashSet<String>(), settled = new HashSet<String>(), started = new HashSet<String>();
        Map<String, Map<String, Object>> responses = new java.util.HashMap<String, Map<String, Object>>(), ended = new java.util.HashMap<String, Map<String, Object>>();
        Map<String, Double> endedAt = new java.util.HashMap<String, Double>(), startedAt = new java.util.HashMap<String, Double>();
        for (String line : log.page(from, Integer.MAX_VALUE, Long.MAX_VALUE)) {
            Map<String, Object> event = AcpJson.map(AcpJson.parse(line));
            if (event == null) continue;
            String kind = AcpJson.str(event, "kind");
            if ("response".equals(kind)) {
                Map<String, Object> msg = AcpJson.map(event, "msg");
                if (msg == null) continue;
                String key = AcpJson.write(msg.get("id"));
                answered.add(key);
                responses.put(key, msg);
            } else if ("host".equals(kind)) {
                Map<String, Object> info = AcpJson.map(event, "event");
                String type = AcpJson.str(info, "type");
                if (("turn_ended".equals(type) || "turn_started".equals(type)) && info.get("request_id") != null) {
                    String key = AcpJson.write(info.get("request_id"));
                    if ("turn_ended".equals(type)) { ended.put(key, info); endedAt.put(key, number(event.get("t"), broker.now())); }
                    else { started.add(key); startedAt.put(key, number(event.get("t"), broker.now())); }
                }
                else if (("request_lost".equals(type) || "request_resolved".equals(type) || "request_expired".equals(type)) && AcpJson.str(info, "request_id") != null) settled.add(AcpJson.str(info, "request_id"));
            }
        }
        // The queue goes first (docs/ACP.md 6.4): a prompt that waited and was never sent is answered and dropped, one that has its response already is not answered
        // twice. One whose turn the log shows started (the host stopped between turn_started and the save of state.json) is a turn of its own, recovered like the saved one.
        List<Map<String, Object>> turns = new ArrayList<Map<String, Object>>();
        if (savedTurn != null) turns.add(savedTurn);
        if (savedQueue != null) for (Object item : savedQueue) {
            Map<String, Object> record = AcpJson.map(item);
            if (record == null || record.get("request_id") == null) continue;
            String key = AcpJson.write(record.get("request_id"));
            if (started.contains(key)) {
                Long seq = AcpJson.integer(record.get("seq"));
                turns.add(AcpJson.object("seq", AcpJson.num(seq == null ? 0 : seq), "started", AcpJson.num(startedAt.get(key)), "request_id", record.get("request_id")));
            } else if (!answered.contains(key)) {
                Queued gone = new Queued();
                gone.requestId = record.get("request_id");
                dropOne(gone, "host_restarted", null);
            }
        }
        host("host_restarted");
        if (savedPending != null) for (Object item : savedPending) if (!settled.contains(String.valueOf(item))) host("request_lost", "request_id", String.valueOf(item));
        if (savedSettings != null) for (Object item : savedSettings) {
            Map<String, Object> record = AcpJson.map(item);
            if (record == null || !record.containsKey("id") || answered.contains(AcpJson.write(record.get("id")))) continue;
            response(record.get("id"), null, endedBeforeAnswer());
        }
        for (Map<String, Object> one : turns) recoverTurn(one, responses, ended, endedAt);
    }

    /** One turn that was in flight when the host stopped: ended once, from what the log already says of it. Lock held, log open. */
    private void recoverTurn(Map<String, Object> savedTurn, Map<String, Map<String, Object>> responses, Map<String, Map<String, Object>> endedBy, Map<String, Double> endedAt) {
        Object requestId = savedTurn.get("request_id");
        String turnKey = AcpJson.write(requestId);
        Map<String, Object> turnResponse = responses.get(turnKey), turnEnded = endedBy.get(turnKey);
        Map<String, Object> usage = null;
        if (turnEnded == null && turnResponse == null) {
            response(requestId, null, AcpJson.object("code", AcpJson.num(ERR_INTERNAL), "message", "the host restarted during this turn",
                "data", AcpJson.object("synthesized", Boolean.TRUE)));
            finishTurnRecord(requestId, savedTurn, "host_restarted", null, null);
            return;
        }
        Map<String, Object> result = turnResponse == null ? null : AcpJson.map(turnResponse, "result"), failure = turnResponse == null ? null : AcpJson.map(turnResponse, "error");
        if (result != null) usage = AcpJson.map(result.get("usage"));
        if (turnEnded == null) { // the response was logged and the host stopped before turn_ended
            Map<String, Object> data = failure == null ? null : AcpJson.map(failure, "data");
            // A response the host synthesized says in its data why the turn ended (adapter_stalled, adapter_exited, a start or config error): that is what turn_ended would have said.
            String stop = result != null && AcpJson.str(result, "stopReason") != null ? AcpJson.str(result, "stopReason")
                : failure == null ? "end_turn" : data != null && AcpJson.str(data, "stop_reason") != null ? AcpJson.str(data, "stop_reason") : "error";
            finishTurnRecord(requestId, savedTurn, stop, failure == null ? null : loggedErrorInfo(failure, data, stop), null);
        } else { // both were logged: only last_turn was missing
            double started = number(savedTurn.get("started"), updated);
            long seq = AcpJson.integer(savedTurn.get("seq")) != null ? AcpJson.integer(savedTurn.get("seq")) : 0;
            double endedTime = endedAt.get(turnKey) == null ? 0 : endedAt.get(turnKey);
            lastTurn = AcpJson.object("seq", AcpJson.num(seq), "stop_reason", turnEnded.get("stop_reason"), "started", AcpJson.num(started), "ended", AcpJson.num(endedTime),
                "seconds", AcpJson.num(Math.round((endedTime - started) * 10) / 10.0), "usage", null, "error", turnEnded.get("error"));
            if (turnEnded.containsKey("asks")) { lastTurn.put("asks", turnEnded.get("asks")); lastTurn.put("asks_signals", AcpJson.copy(turnEnded.get("asks_signals"))); } // written live with the flag: last_turn says what the event said
        }
        if (usage != null && lastTurn != null) lastTurn.put("usage", AcpJson.copy(usage));
    }

    /** The terminal answer of a setting the adapter never answered. */
    private static Map<String, Object> endedBeforeAnswer() {
        return AcpJson.object("code", AcpJson.num(ERR_INTERNAL), "message", "the adapter ended before it answered", "data", AcpJson.object("synthesized", Boolean.TRUE));
    }

    private static double number(Object value, double fallback) {
        if (value instanceof Number) return ((Number) value).doubleValue();
        return fallback;
    }

    private void openLog() throws IOException {
        if (logOpened) return;
        log.open(cachedHead, rawFromCache);
        logOpened = true;
        refreshCache();
    }

    private void refreshCache() { cachedHead = log.head(); cachedTail = log.tail(); rawFromCache = log.rawFrom(); }

    // --- small accessors -------------------------------------------------------------------------------------------

    synchronized String state() { return state; }
    synchronized double updated() { return updated; }
    synchronized String titleText() { return title; }
    AcpLifecycle lifecycle() { return life; }
    /** Whether the session's reservation holds the device gate (health says who has the device). */
    boolean hasGate() { return life.gateHeld(); }

    /** The error info a synthesized error response stands for (what finishTurnRecord was given when it was written): see endTurnByHost, fail and refuseTurn. */
    private static Map<String, Object> loggedErrorInfo(Map<String, Object> failure, Map<String, Object> data, String stop) {
        if (stop.equals("host_restarted")) return null; // shutdown ends the turn as a restart would, with no error info
        Object code = failure.get("code");
        Object message = failure.get("message");
        if (data != null && data.get("code") instanceof String) code = data.get("code"); // fail(): data.code is the session's error code
        else if (data != null && data.get("config_failed") != null) code = "config_failed";
        else if (stop.equals("adapter_stalled")) code = "adapter_stalled";
        else if (stop.equals("adapter_exited") && data != null && Boolean.TRUE.equals(data.get("synthesized"))) {
            if (("the agent ended the turn: " + stop).equals(message)) return null; // an exit with no protocol error ends the turn with no error info
            code = "protocol_error";
        }
        return AcpJson.object("code", code, "message", message);
    }

    private Turn turn() {
        Open open = life.prompt();
        return open == null ? null : (Turn) open.data;
    }

    /** Removes the prompt from the open requests: whoever gets it answers it (the one place a prompt is answered once). Null if it was answered already. */
    private Turn takeTurn() {
        Open open = life.takePrompt();
        return open == null ? null : (Turn) open.data;
    }

    private List<Pending> pendingList() {
        List<Pending> out = new ArrayList<Pending>();
        for (Open open : life.opens(Kind.PENDING)) out.add((Pending) open.data);
        return out;
    }

    // --- events ------------------------------------------------------------------------------------------------------

    private long emit(String kind, Object... pairs) {
        if (logClosed) return 0;
        try {
            openLog();
            long seq = log.nextSeq();
            double t = broker.now();
            Map<String, Object> event = new LinkedHashMap<String, Object>();
            event.put("seq", AcpJson.num(seq)); event.put("t", AcpJson.num(t)); event.put("epoch", AcpJson.num(life.epoch())); event.put("kind", kind);
            for (int i = 0; i + 1 < pairs.length; i += 2) event.put((String) pairs[i], pairs[i + 1]);
            log.append(seq, AcpJson.write(AcpNative.scrubbed(event))); // every event: a link in an error message or a host event's reason is as much a bearer as one in a message
            updated = t;
            appended();
            return seq;
        } catch (IOException failed) {
            throw new IllegalStateException("the session log cannot be written: " + failed.getMessage(), failed);
        }
    }

    /** After an event was appended: the cached head and tail, the waiting pollers, and the log cap (docs/ACP.md 5.5). */
    private void appended() throws IOException {
        refreshCache();
        transcriptCache = null;
        notifyAll();
        if (log.enforceCap(broker.cfg.logBytes)) { refreshCache(); transcriptCache = null; save(); }
    }

    private long host(String type, Object... pairs) {
        Map<String, Object> event = AcpJson.object("type", type);
        for (int i = 0; i + 1 < pairs.length; i += 2) event.put((String) pairs[i], pairs[i + 1]);
        return emit("host", "event", AcpFrames.clean(event, "event", new boolean[1]));
    }

    /**
     * A frame as logged: copied, every string leaf redacted and cut; cut[0] says whether anything was cut. A leaf that ends inside a
     * PEM private key marks the frame _meta["phoneagent/pem_open"]=true (like truncated: in params.update for a session/update).
     */
    private static Map<String, Object> cleaned(Map<String, Object> frame, boolean[] cut) {
        boolean[] flags = new boolean[2];
        Map<String, Object> clean = AcpJson.map(AcpFrames.clean(frame, null, flags));
        clean = AcpJson.map(AcpNative.scrubbed(clean)); // a Claude session link is a bearer of the owner's session: never in the log, wherever it came from (docs/ACP.md 6.10)
        cut[0] = flags[0];
        if (flags[1]) tag(clean, "phoneagent/pem_open", Boolean.TRUE);
        return clean;
    }

    /**
     * Lock held. A Claude session link that the adapter streams in pieces (chunks of one message, or deltas of one command's output) is cut in the later piece (AcpNative.stitch), before it is
     * logged or published: neither the log, the events a phone follows, nor the timeline that joins them ever holds the link whole (docs/ACP.md 6.10). The streams are those the timeline joins
     * by: kind and message id for text, the tool call for command output. What a stream ends with is read from the adapter's own frame ({@code frame}), not from the cleaned copy ({@code msg}),
     * in which a link that ended a piece is already gone. Only a stream that can still continue a link is remembered (it ends inside the start of one, or inside one); a stream whose memory was
     * dropped for want of room is treated as ending inside a link, so the miss costs words, never a link.
     */
    private void stitchLinks(Map<String, Object> frame, Map<String, Object> msg, String kind) {
        Map<String, Object> update = AcpJson.map(AcpJson.map(msg, "params"), "update"), raw = AcpJson.map(AcpJson.map(frame, "params"), "update");
        if (update == null || raw == null) return;
        Map<String, Object> content = AcpJson.map(update, "content"), rawContent = AcpJson.map(raw, "content");
        if (content != null && rawContent != null && "text".equals(AcpJson.str(content, "type")) && AcpJson.str(content, "text") != null && AcpJson.str(rawContent, "text") != null) {
            stitchPiece(content, "text", AcpJson.str(rawContent, "text"), kind + "|" + AcpJson.str(update, "messageId"));
        }
        Map<String, Object> meta = AcpJson.map(update.get("_meta")), rawMeta = AcpJson.map(raw.get("_meta"));
        if (meta == null || rawMeta == null) return;
        for (String name : new String[] {"terminal_output", "terminal_output_delta"}) { // a command's output arrives in deltas too, appended per tool call
            Map<String, Object> piece = AcpJson.map(meta.get(name)), rawPiece = AcpJson.map(rawMeta.get(name));
            if (piece != null && rawPiece != null && AcpJson.str(piece, "data") != null && AcpJson.str(rawPiece, "data") != null) stitchPiece(piece, "data", AcpJson.str(rawPiece, "data"), "tool|" + AcpJson.str(update, "toolCallId"));
        }
    }

    private void stitchPiece(Map<String, Object> holder, String field, String rawText, String key) {
        String text = AcpJson.str(holder, field), tail = chunkTails.remove(key);
        if (tail == null && (lostTails.remove(key) || tailsSaturated)) tail = AcpNative.OPEN; // dropped for want of room (or too many were to be named): assume the worst, that it ended inside a link
        String shown = AcpNative.stitch(tail, text);
        if (!shown.equals(text)) holder.put(field, shown);
        String next = AcpNative.carry(tail, rawText);
        if (next != null) chunkTails.put(key, next);
    }

    /** Adds a key to the frame's _meta: in params.update for a session/update, else in params, else in result. */
    private static void tag(Map<String, Object> msg, String key, Object value) {
        Map<String, Object> holder = null;
        Map<String, Object> params = AcpJson.map(msg, "params");
        if (params != null) {
            Map<String, Object> update = AcpJson.map(params, "update");
            holder = update != null && "session/update".equals(msg.get("method")) ? update : params;
        } else if (AcpJson.map(msg, "result") != null) holder = AcpJson.map(msg, "result");
        if (holder == null) return;
        Map<String, Object> meta = AcpJson.map(holder.get("_meta"));
        if (meta == null) { meta = new LinkedHashMap<String, Object>(); holder.put("_meta", meta); }
        meta.put(key, value);
    }

    /** A response event for the phone's request. result or error is the JSON-RPC member (a map); one of them is null. */
    private long response(Object phoneId, Object result, Map<String, Object> error) {
        Map<String, Object> msg = new LinkedHashMap<String, Object>();
        msg.put("jsonrpc", "2.0"); msg.put("id", phoneId);
        if (error != null) msg.put("error", error); else msg.put("result", result == null ? new LinkedHashMap<String, Object>() : result);
        boolean[] cut = new boolean[1];
        Map<String, Object> clean = cleaned(msg, cut);
        clean.put("id", phoneId);
        if (cut[0]) tag(clean, "phoneagent/truncated", Boolean.TRUE);
        long seq = emit("response", "msg", clean);
        if (cut[0]) host("truncated", "seq", AcpJson.num(seq));
        return seq;
    }

    // --- state -------------------------------------------------------------------------------------------------------

    private void setState(String next) {
        state = next;
        if (next.equals("idle")) idleSinceMillis = broker.nowMillis();
        if (!next.equals("queued")) { queuedAnnounced = false; queueReason = null; }
        // The device gate is the lifecycle's reservation: wanted while starting, running or waiting on a request, not while idle, parked or failed.
        if (next.equals("starting") || next.equals("running") || next.equals("requires_action")) life.setBusy(true);
        else if (next.equals("idle")) life.setBusy(continueHoldsDevice());
        else if (next.equals("parked") || next.equals("failed")) life.setBusy(false);
        notifyAll();
    }

    private String attention() {
        String found = "none";
        for (Pending p : pendingList()) { if (p.nativeOrigin) continue; if (p.kind.equals("permission")) return "permission"; found = p.kind; }
        return found;
    }

    private void save() {
        try {
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            out.put("v", AcpJson.num(1)); out.put("id", id); out.put("harness", harness); out.put("title", title);
            if ("vibe".equals(harness)) out.put("vibe_mode_schema", AcpJson.num(vibeModeSchema));
            out.put("created", AcpJson.num(created)); out.put("updated", AcpJson.num(updated)); out.put("state", state);
            out.put("epoch", AcpJson.num(life.epoch()));
            out.put("head", AcpJson.num(logOpened ? log.head() : cachedHead)); out.put("tail", AcpJson.num(logOpened ? log.tail() : cachedTail));
            out.put("raw_from", AcpJson.num(logOpened ? log.rawFrom() : rawFromCache));
            out.put("features", AcpJson.object("elicitation_form", elicitationForm, "elicitation_url", elicitationUrl, "boolean_options", booleanOptions));
            out.put("remote", AcpJson.object("wanted", rcWanted, "used", nativeUsed));
            out.put("config", createConfig); out.put("desired_config", desiredConfig); out.put("unrestored", unrestored); out.put("parked_mode", parkedMode); out.put("parked_mode_from", parkedModeFrom); out.put("parked_config", parkedConfig); out.put("parked_confirmed", parkedConfirmed);
            out.put("acp", AcpJson.object("session_id", acpSessionId, "protocol_version", protocolVersion == null ? null : AcpJson.num(protocolVersion),
                "agent_capabilities", agentCapabilities, "auth_methods", authMethods, "context_reset", contextReset, "steering", steering));
            out.put("agent_info", agentInfo); out.put("modes", modes); out.put("config_options", configOptions);
            out.put("imported", imported);
            out.put("title_by_user", titleByUser);
            out.put("controller", controller);
            Turn turn = turn();
            out.put("turn", turn == null ? null : AcpJson.object("seq", AcpJson.num(turn.seq), "started", AcpJson.num(turn.started), "request_id", turn.requestId));
            out.put("last_turn", lastTurn);
            List<Object> ids = new ArrayList<Object>();
            for (Pending p : pendingList()) ids.add(p.id);
            out.put("pending", ids);
            List<Object> settings = new ArrayList<Object>(); // set_mode and set_config_option the adapter has not answered: a restart answers them (recover)
            for (Open open : life.opens(Kind.SETTING)) settings.add(AcpJson.object("id", open.key, "seq", AcpJson.num(((Forwarded) open.data).seq)));
            out.put("settings_pending", settings);
            out.put("send_next", sendNextJson()); // the ids only: a restart drops the queue visibly (the prompt content is in the log, docs/ACP.md 6.4)
            out.put("next_request", AcpJson.num(nextRequest));
            List<Object> records = new ArrayList<Object>();
            for (Map.Entry<String, RpcRecord> entry : rpcIds.entrySet())
                records.add(AcpJson.object("id", entry.getKey(), "sha", entry.getValue().hash, "seq", AcpJson.num(entry.getValue().seq), "t", AcpJson.num(entry.getValue().t)));
            out.put("rpc_ids", records);
            out.put("error", error); out.put("parked_at", hasParkedAt ? AcpJson.num(parkedAt) : null);
            writeState(AcpJson.map(AcpNative.scrubbed(out))); // nor in the state file
        } catch (IOException failed) {
            throw new IllegalStateException("the session state cannot be written: " + failed.getMessage(), failed);
        }
    }

    private void writeState(Map<String, Object> out) throws IOException {
        File temp = new File(dir, "state.json.tmp");
        try (java.io.FileOutputStream stream = new java.io.FileOutputStream(temp)) {
            stream.write(AcpJson.bytes(AcpJson.write(out)));
            stream.getFD().sync();
        }
        Files.move(temp.toPath(), new File(dir, "state.json").toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    }

    // --- snapshot ----------------------------------------------------------------------------------------------------

    synchronized Map<String, Object> snapshot(boolean lite) {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("id", id); out.put("harness", harness); out.put("title", title);
        out.put("created", AcpJson.num(created)); out.put("updated", AcpJson.num(updated));
        out.put("state", state); out.put("attention", attention()); out.put("epoch", AcpJson.num(life.epoch()));
        out.put("head", AcpJson.num(logOpened ? log.head() : cachedHead)); out.put("tail", AcpJson.num(logOpened ? log.tail() : cachedTail));
        AcpAdapters.Entry entry = AcpAdapters.entry(harness);
        Map<String, Object> adapter = new LinkedHashMap<String, Object>();
        String name = AcpJson.str(agentInfo, "name");
        adapter.put("name", name != null ? name : entry == null ? harness : entry.adapter);
        adapter.put("version", AcpJson.str(agentInfo, "version"));
        Conn live = life.live();
        adapter.put("pid_alive", live != null && live.adapter.alive());
        if (!lite) adapter.put("deletes_harness_copy", deletesHarnessCopy(harness, agentCapabilities)); // docs/ACP.md 6.6: whether delete can reach the harness's own copy
        if (!lite) broker.putCanFlags(adapter, harness, agentCapabilities); // docs/ACP.md 6.7: can_import, can_fork, limit_note
        if (entry != null) entry.putProtection(adapter); // asks_permission, enforces_modes, protection_note (docs/ACP.md 13.2 rule 8)
        else adapter.put("asks_permission", true);
        out.put("adapter", adapter);
        if (!lite) {
            out.put("acp", AcpJson.object("session_id", acpSessionId, "protocol_version", protocolVersion == null ? null : AcpJson.num(protocolVersion),
                "agent_capabilities", agentCapabilities, "context_reset", contextReset, "steering", steering));
            out.put("modes", modes);
            out.put("config_options", configOptions);
            out.put("work_dir", work.getAbsolutePath()); // where the agent works and uploaded files land: a file in it is mentioned as file://<work_dir>/<name>
            if (broker.cfg.browser != null) {
                out.put("browser_available", Boolean.TRUE); // the phone can open the live view before the agent has a page
                AcpBrowserLive.State browser = broker.cfg.browser.state(id);
                if (browser != null) out.put("browser", AcpBroker.browserJson(browser));
            }
        }
        out.put("controller", controller);
        if (AcpAdapters.continuesNative(harness)) out.put("remote_control", remoteJson());
        Turn turn = turn();
        out.put("turn", turn == null ? null : AcpJson.object("seq", AcpJson.num(turn.seq), "started", AcpJson.num(turn.started), "request_id", turn.requestId));
        out.put("last_turn", lastTurn);
        List<Object> list = new ArrayList<Object>();
        for (Pending p : pendingList()) {
            Map<String, Object> item = AcpJson.object("request_id", p.id, "kind", p.kind, "since", AcpJson.num(p.since), "expires", AcpJson.num(p.expires));
            if (p.nativeOrigin) item.put("handed_off", Boolean.TRUE);
            if (!lite) item.put("frame", withToolCall(p.frame));
            list.add(item);
        }
        out.put("pending", list);
        out.put("send_next", sendNextJson());
        out.put("error", error);
        out.put("parked_at", hasParkedAt && (state.equals("parked")) ? AcpJson.num(parkedAt) : null);
        out.put("parked_mode", parkedMode); // a mode chosen while parked, not yet confirmed by the adapter (null when none)
        out.put("queue_reason", state.equals("queued") ? queueReason : null);
        return AcpJson.map(AcpNative.scrubbed(out)); // no Claude session link in any answer, wherever the adapter's words came from (docs/ACP.md 6.10)
    }

    /**
     * Vibe's permission request names the tool call by its id only (docs/ACP.md 13.2 rule 5): the copy given to the phone gets
     * the fields of that tool call's earlier tool_call event wherever the request has none. The logged frame is not changed.
     */
    private Map<String, Object> withToolCall(Map<String, Object> frame) {
        Map<String, Object> copy = AcpJson.map(AcpJson.copy(frame));
        Map<String, Object> toolCall = AcpJson.map(AcpJson.map(copy, "params"), "toolCall");
        String callId = toolCall == null ? null : AcpJson.str(toolCall, "toolCallId");
        Map<String, Object> known = callId == null ? null : toolCalls.get(callId);
        if (known != null) for (Map.Entry<String, Object> field : known.entrySet()) {
            String key = field.getKey();
            if (key.equals("sessionUpdate") || key.equals("_meta") || toolCall.containsKey(key)) continue;
            toolCall.put(key, AcpJson.copy(field.getValue()));
        }
        return copy;
    }

    // --- the log over HTTP ---------------------------------------------------------------------------------------------

    /** The long-poll of docs/ACP.md 5.2. */
    Reply events(long after, int limit, double waitSeconds) {
        long deadline = System.nanoTime() + (long) (waitSeconds * 1e9);
        boolean counted = false;
        try {
            synchronized (this) {
                while (true) {
                    if (life.isDeleted()) return Reply.error(404, "not_found", "no such session");
                    if (broker.isStopped()) return Reply.error(503, "shutting_down", "the host is shutting down");
                    openLog();
                    long head = log.head();
                    if (after > head) return Reply.error(400, "bad_cursor", "after is beyond the session's head (" + head + "); the session may have been recreated");
                    long gapFrom = Math.max(log.tail(), log.rawFrom());
                    boolean gap = after + 1 < gapFrom;
                    if (gap || head > after || waitSeconds <= 0 || System.nanoTime() >= deadline) {
                        List<Object> events = new ArrayList<Object>();
                        if (!gap) for (String line : log.page(after, limit, AcpBroker.PAGE_BYTES - 1024)) {
                            events.add(new AcpJson.Raw(AcpLog.pageLine(line)));
                        }
                        Map<String, Object> out = new LinkedHashMap<String, Object>();
                        out.put("head", AcpJson.num(head)); out.put("tail", AcpJson.num(log.tail())); out.put("gap", gap);
                        out.put("epoch", AcpJson.num(life.epoch())); out.put("state", state); out.put("events", events);
                        return Reply.ok(out);
                    }
                    if (!counted) {
                        if (!broker.enterPoll()) return Reply.busy();
                        counted = true;
                    }
                    long millis = Math.max(1, (deadline - System.nanoTime()) / 1_000_000);
                    wait(Math.min(millis, 1000)); // notifyAll wakes it at once; the bound only re-checks the deadline
                }
            }
        } catch (IOException failed) {
            return Reply.error(500, "internal", "the session log cannot be read");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return Reply.error(503, "busy", "interrupted");
        } finally {
            if (counted) broker.leavePoll();
        }
    }

    /** The compacted log of the head it is for (docs/ACP.md 5.4), from the soft cache or made. Lock held, log open. */
    private List<Map<String, Object>> compacted() throws IOException {
        long head = log.head();
        List<Map<String, Object>> all = transcriptCache == null || transcriptHead != head ? null : transcriptCache.get();
        if (all == null) {
            all = AcpTranscript.compact(log.events());
            transcriptCache = new java.lang.ref.SoftReference<List<Map<String, Object>>>(all);
            transcriptHead = head;
        }
        return all;
    }

    /** The transcript of docs/ACP.md 5.4: before is exclusive (null: the newest page). */
    synchronized Reply transcript(Long before, int limit) {
        try {
            openLog();
            long head = log.head();
            List<Map<String, Object>> all = compacted();
            int end = all.size();
            if (before != null) while (end > 0 && AcpTranscript.seq(all.get(end - 1)) >= before) end--;
            int start = end;
            long bytes = 1024; // the page's own fields; every event counts its UTF-8 bytes on the wire (not its characters) and its comma
            List<Object> page = new ArrayList<Object>();
            while (start > 0 && end - start < limit) {
                String line = AcpLog.pageLine(AcpJson.write(all.get(start - 1)));
                bytes += AcpJson.utf8Length(line) + 1;
                if (end - start >= 1 && bytes > AcpBroker.PAGE_BYTES) break;
                start--;
                page.add(0, new AcpJson.Raw(line));
            }
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            out.put("head", AcpJson.num(head)); out.put("tail", AcpJson.num(log.tail())); out.put("more", start > 0); out.put("events", page);
            return Reply.ok(out);
        } catch (IOException failed) {
            return Reply.error(500, "internal", "the session log cannot be read");
        }
    }

    // --- control -----------------------------------------------------------------------------------------------------------

    /** Orders browser mutations with attach. Never acquired with the session or adapter lifecycle monitor held. */
    final java.util.concurrent.locks.ReentrantLock browserControl = new java.util.concurrent.locks.ReentrantLock(true);

    private Reply notController(String client) {
        Reply reply = Reply.error(409, "not_controller", "another phone controls this session; attach to take over");
        reply.extra.put("controller", AcpJson.copy(controller));
        return reply;
    }

    private boolean mayControl(String client) {
        return controller == null || client.equals(AcpJson.str(controller, "client"));
    }

    /** Null if the client may control the session, else the 404 or the 409 not_controller to answer. */
    synchronized Reply controlCheck(String client) {
        if (life.isDeleted()) return Reply.error(404, "not_found", "no such session");
        return mayControl(client) ? null : notController(client);
    }

    synchronized boolean canRenewBrowser(String client) { return !life.isDeleted() && mayControl(client); }

    /** A phone took the agent's browser page (docs/BROWSER.md): the event names the phone, never what it does with the page. */
    synchronized void browserHeld(String client, String name) { host("browser_hold", "client", client, "name", name); }

    /** The page went back to the agent; {@code why}: user, lease, limit or ended. */
    synchronized void browserReleased(String why) { host("browser_release", "why", why); }

    synchronized boolean isDeleted() { return life.isDeleted(); }

    synchronized Reply attach(String client, String name) {
        if (life.isDeleted()) return Reply.error(404, "not_found", "no such session");
        String oldClient = AcpJson.str(controller, "client"), oldName = AcpJson.str(controller, "name");
        boolean changed = !client.equals(oldClient) || (name != null && !name.equals(oldName));
        if (changed || controller == null) {
            controller = AcpJson.object("client", client, "name", name != null ? name : (client.equals(oldClient) ? oldName : null), "since", AcpJson.num(broker.now()));
            host("controller_changed", "client", client, "name", controller.get("name"));
            save();
        }
        return Reply.ok(snapshot(false));
    }

    /** POST files: puts the phone's files into the work directory (docs/ACP.md section 6.3). Needs control; works while parked. */
    Reply uploadFiles(String client, byte[] raw) {
        Map<String, Object> body;
        try {
            body = AcpJson.map(AcpJson.parse(AcpBroker.decodeUtf8(raw)));
        } catch (IllegalArgumentException bad) {
            return Reply.error(400, "bad_request", bad.getMessage());
        }
        if (body == null) return Reply.error(400, "bad_request", "the body must be an object with a files map");
        Map<String, Object> files = AcpJson.map(body.get("files"));
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting()) return Reply.error(404, "not_found", "no such session");
            if (!mayControl(client)) return notController(client);
        }
        try {
            List<Object> stored = new ArrayList<Object>();
            for (AcpUploads.Stored one : AcpUploads.store(work, files, JobServer.ACP_MAX_BODY)) stored.add(one.toJson());
            return Reply.ok(AcpJson.object("files", stored));
        } catch (AcpUploads.Refused refused) {
            return Reply.error(refused.status, refused.code, refused.getMessage());
        }
    }

    // --- rpc ---------------------------------------------------------------------------------------------------------

    /** POST rpc: one frame from the phone (docs/ACP.md 6.2). The answer is 202 with the seq of the recorded event. */
    Reply rpc(String client, byte[] raw) {
        Map<String, Object> frame;
        try {
            frame = AcpJson.map(AcpJson.parse(AcpBroker.decodeUtf8(raw)));
        } catch (IllegalArgumentException bad) {
            return Reply.error(400, "bad_request", bad.getMessage());
        }
        if (frame == null) return Reply.error(400, "bad_request", "the body must be one JSON-RPC frame (an object)");
        if (!"2.0".equals(frame.get("jsonrpc"))) return Reply.error(400, "bad_request", "jsonrpc must be \"2.0\"");
        String method = AcpJson.str(frame, "method");
        Object id = frame.get("id");
        Reply reply;
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting()) return Reply.error(404, "not_found", "no such session");
            if (life.isShutdown() && ("session/prompt".equals(method) || "session/set_mode".equals(method) || "session/set_config_option".equals(method) || "_session/steering".equals(method)))
                return Reply.error(503, "shutting_down", "the host is shutting down"); // cancel, answers, close and delete stay open
            if (!mayControl(client)) return notController(client);
            if (method == null) reply = answer(client, frame);
            else {
                if (frame.containsKey("id") && id != null && !(id instanceof String) && AcpJson.integer(id) == null)
                    return Reply.error(400, "bad_request", "id must be a string or an integer");
                boolean request = frame.containsKey("id") && id != null;
                String hash = null, key = null;
                if (request) {
                    key = AcpJson.write(id);
                    hash = AcpBroker.sha256(AcpJson.write(frame));
                    pruneRpcIds();
                    RpcRecord known = rpcIds.get(key);
                    if (known != null) {
                        if (!known.hash.equals(hash)) return Reply.error(422, "id_reused", "that id was used for a different frame");
                        Reply replay = Reply.of(202, AcpJson.object("accepted", Boolean.TRUE, "seq", AcpJson.num(known.seq), "replayed", Boolean.TRUE));
                        return replay;
                    }
                }
                switch (method) {
                    case "session/prompt":
                        if (!request) return Reply.error(400, "bad_request", "session/prompt is a request and needs an id");
                        reply = prompt(client, frame, key, hash);
                        break;
                    case "session/cancel":
                        if (request) return Reply.error(400, "bad_request", "session/cancel is a notification: send it without an id");
                        reply = cancel(client, frame);
                        break;
                    case "session/set_mode":
                    case "session/set_config_option":
                        if (!request) return Reply.error(400, "bad_request", method + " is a request and needs an id");
                        reply = setting(client, frame, method, key, hash);
                        break;
                    case "_phoneagent/dequeue":
                        if (request) return Reply.error(400, "bad_request", "_phoneagent/dequeue is a notification: send it without an id");
                        reply = dequeue(client, frame);
                        break;
                    case "_phoneagent/remote_control":
                        if (request) return Reply.error(400, "bad_request", "_phoneagent/remote_control is a notification: send it without an id");
                        reply = remoteSetting(client, frame);
                        break;
                    case "_session/steering":
                        if (!request) return Reply.error(400, "bad_request", "_session/steering is a request and needs an id");
                        reply = steer(client, frame, key, hash);
                        break;
                    default:
                        return Reply.error(400, "unsupported_method", method + " is not forwarded to the agent");
                }
            }
        }
        if (reply.status == 202) pump(); // a prompt may start or send now; outside the lock because it calls the gate
        return reply;
    }

    private void pruneRpcIds() {
        double limit = broker.now() - DAY_MILLIS / 1000.0;
        for (Iterator<RpcRecord> it = rpcIds.values().iterator(); it.hasNext(); ) if (it.next().t < limit) it.remove();
    }

    private void rememberRpc(String key, String hash, long seq) {
        rpcIds.put(key, new RpcRecord(hash, seq, broker.now()));
        while (rpcIds.size() > RPC_IDS) {
            Iterator<String> eldest = rpcIds.keySet().iterator();
            eldest.next();
            eldest.remove();
        }
    }

    private Reply accepted(long seq) { return Reply.of(202, AcpJson.object("accepted", Boolean.TRUE, "seq", AcpJson.num(seq))); }

    /** The client event of a phone frame: the frame as sent, redacted; an image too large to read back is left out of it (AcpFrames.omitImageData). */
    private long clientEvent(String clientId, Map<String, Object> frame) { return clientEvent(clientId, frame, false); }

    /** queued: a prompt that waits for the running turn (docs/ACP.md 6.4): the event says so, and it starts no turn in the transcript. */
    private long clientEvent(String clientId, Map<String, Object> frame, boolean queued) {
        boolean[] cut = new boolean[1];
        Map<String, Object> clean = cleaned(AcpFrames.omitImageData(frame), cut);
        if (cut[0]) tag(clean, "phoneagent/truncated", Boolean.TRUE);
        long seq = queued ? emit("client", "client", clientId, "msg", clean, "queued", Boolean.TRUE) : emit("client", "client", clientId, "msg", clean);
        if (cut[0]) host("truncated", "seq", AcpJson.num(seq));
        return seq;
    }

    /** The content blocks of a prompt or a steering message against what the adapter accepts (docs/ACP.md 6.2); null if they are fine, else the 400. */
    private Reply checkBlocks(List<Object> blocks) {
        if (blocks == null || blocks.isEmpty()) return Reply.error(400, "bad_request", "params.prompt must be a non-empty list of content blocks");
        Map<String, Object> promptCaps = AcpJson.map(agentCapabilities, "promptCapabilities");
        for (Object item : blocks) {
            Map<String, Object> block = AcpJson.map(item);
            String type = block == null ? null : AcpJson.str(block, "type");
            if (type == null) return Reply.error(400, "bad_request", "every content block needs a type");
            if (type.equals("text")) { if (AcpJson.str(block, "text") == null) return Reply.error(400, "bad_request", "a text block needs text"); continue; }
            if (type.equals("resource_link")) continue;
            String need = type.equals("image") ? "image" : type.equals("audio") ? "audio" : type.equals("resource") ? "embeddedContext" : null;
            if (need == null) return Reply.error(400, "unsupported_content", "content type " + type + " is not supported");
            if (agentCapabilities != null && !(promptCaps != null && AcpJson.isTrue(promptCaps.get(need))))
                return Reply.error(400, "unsupported_content", "this agent does not accept " + type + " content");
        }
        return null;
    }

    /** The first line of the prompt's first text block that is not the phone's preferences note (Preferences.NOTE_KEY), cleaned like a title; null if none. */
    static boolean carriesNote(Map<String, Object> params) {
        List<Object> blocks = params == null ? null : AcpJson.list(params.get("prompt"));
        if (blocks != null) for (Object item : blocks) {
            Map<String, Object> meta = AcpJson.map(AcpJson.map(item) == null ? null : AcpJson.map(item).get("_meta"));
            if (meta != null && Boolean.TRUE.equals(meta.get("phoneagent/preferences"))) return true;
        }
        return false;
    }

    static String userTitle(Map<String, Object> params) {
        List<Object> blocks = params == null ? null : AcpJson.list(params.get("prompt"));
        if (blocks == null) return null;
        for (Object item : blocks) {
            Map<String, Object> block = AcpJson.map(item);
            if (block == null || !"text".equals(AcpJson.str(block, "type"))) continue;
            Map<String, Object> meta = AcpJson.map(block.get("_meta"));
            if (meta != null && Boolean.TRUE.equals(meta.get("phoneagent/preferences"))) continue;
            String text = AcpJson.str(block, "text");
            if (text == null) continue;
            for (String line : text.split("\n")) {
                String trimmed = line.trim();
                if (!trimmed.isEmpty()) return AcpFrames.cleanTitle(trimmed);
            }
        }
        return null;
    }

    private Reply prompt(String client, Map<String, Object> frame, String key, String hash) {
        if (deleteClaimed) return Reply.error(409, "busy", "this session is being deleted"); // a delete has claimed it: no message is accepted into it
        if (forks > 0) return Reply.error(409, "busy", "a fork of this session is under way; send the message when it has settled");
        if (life.state() == AcpLifecycle.State.QUARANTINED) return Reply.error(409, "not_stopped", "the agent's processes could not be confirmed stopped; close the session to try again");
        if (nativeActive()) return Reply.error(409, "handed_off", "the Claude app is working on this task: watch here, or press Stop"); // one writer at a time (docs/ACP.md 6.10)
        Map<String, Object> params = AcpJson.map(frame, "params");
        Reply refused = checkBlocks(params == null ? null : AcpJson.list(params.get("prompt")));
        if (refused == null && AcpAdapters.continuesNative(harness) && AcpNative.isCommand(AcpJson.list(params == null ? null : params.get("prompt"))))
            refused = Reply.error(400, "use_the_switch", "Continue in the Claude app is changed with its switch in the task, not with a message"); // one entry point, with its explanation and its state (docs/ACP.md 6.10)
        if (refused != null) return refused;
        if (turn() != null) return queuePrompt(client, frame, params, key, hash); // a turn exists (queued, starting, running, requires_action): this one waits for it (docs/ACP.md 6.4)
        long seq = clientEvent(client, frame);
        rememberRpc(key, hash, seq);
        if ((title == null || title.isEmpty()) && carriesNote(params)) { // with our preferences note in it, a harness titles the task by the note: the user's own words name it
            String own = userTitle(params);
            if (own != null) { title = own; titleByUser = true; host("title", "title", own); }
        }
        Turn t = new Turn();
        t.seq = seq; t.started = broker.now(); t.requestId = frame.get("id");
        t.params = AcpJson.map(AcpJson.copy(params));
        life.openPrompt(t.requestId, t);
        error = null; hasParkedAt = false;
        if (!state.equals("starting")) setState("queued"); // the dispatcher sends it (to an idle adapter at once) or starts one; a starting adapter sends it when ready
        save();
        return accepted(seq);
    }

    /** A prompt while a turn exists: accepted and kept, sent only after a normal end of that turn (docs/ACP.md 6.4). 409 queue_full beyond the bound, nothing recorded. */
    private Reply queuePrompt(String client, Map<String, Object> frame, Map<String, Object> params, String key, String hash) {
        if (sendNext.size() >= broker.cfg.sendNextMax) return Reply.error(409, "queue_full", "at most " + broker.cfg.sendNextMax + " messages can wait for the agent; wait or remove one");
        long seq = clientEvent(client, frame, true);
        rememberRpc(key, hash, seq);
        Queued q = new Queued();
        q.requestId = frame.get("id"); q.params = AcpJson.map(AcpJson.copy(params)); q.seq = seq; q.since = broker.now();
        sendNext.add(q);
        save();
        return Reply.of(202, AcpJson.object("accepted", Boolean.TRUE, "seq", AcpJson.num(seq), "queued", Boolean.TRUE, "position", AcpJson.num(sendNext.size())));
    }

    /** `_phoneagent/dequeue` {requestId}: removes one waiting prompt (docs/ACP.md 6.4). removed:false (unknown, already sent or dropped) changes nothing. */
    private Reply dequeue(String client, Map<String, Object> frame) {
        Map<String, Object> params = AcpJson.map(frame, "params");
        Object wanted = params == null ? null : params.get("requestId");
        if (!(wanted instanceof String) && AcpJson.integer(wanted) == null) return Reply.error(400, "bad_request", "params.requestId must be the id of a queued prompt");
        long seq = clientEvent(client, frame);
        String text = AcpJson.write(wanted);
        boolean removed = false;
        for (Iterator<Queued> it = sendNext.iterator(); it.hasNext(); ) {
            Queued q = it.next();
            if (!AcpJson.write(q.requestId).equals(text)) continue;
            it.remove();
            dropOne(q, "dequeued", null);
            removed = true;
            break;
        }
        save();
        return Reply.of(202, AcpJson.object("accepted", Boolean.TRUE, "seq", AcpJson.num(seq), "removed", removed));
    }

    /**
     * `_session/steering` (docs/ACP.md 6.5): a message into the running turn. Checks in the contract's order; forwarded as a settings call (one terminal answer),
     * with _meta.steering.idleBehavior "promptRequired" (the phone's own value is overwritten) so an adapter whose turn just ended answers promptRequired.
     */
    private Reply steer(String client, Map<String, Object> frame, String key, String hash) {
        if (nativeActive()) return Reply.error(409, "handed_off", "the Claude app is working on this task: watch here, or press Stop");
        if (!steering) return Reply.error(400, "unsupported", "this agent does not take steering messages");
        Map<String, Object> params = AcpJson.map(frame, "params");
        Reply refused = checkBlocks(params == null ? null : AcpJson.list(params.get("prompt")));
        if (refused != null) return refused;
        Turn t = turn();
        Conn conn = life.live();
        if (t == null || !t.sent || conn == null || !conn.ready || acpSessionId == null) return Reply.error(409, "not_running", "no turn is running: send the message as a prompt");
        if (life.count(Kind.SETTING) >= MAX_SETTINGS) return Reply.tooMany();
        long adapterId = conn.nextId;
        Map<String, Object> forwarded = AcpJson.map(AcpJson.copy(params));
        forwarded.put("sessionId", acpSessionId);
        Map<String, Object> meta = AcpJson.map(forwarded.get("_meta"));
        if (meta == null) { meta = new LinkedHashMap<String, Object>(); forwarded.put("_meta", meta); }
        Map<String, Object> steer = AcpJson.map(meta.get("steering"));
        if (steer == null) { steer = new LinkedHashMap<String, Object>(); meta.put("steering", steer); }
        steer.put("idleBehavior", "promptRequired");
        String line = AcpJson.write(request(adapterId, "_session/steering", forwarded));
        if (!conn.fits(line)) return Reply.tooMany();
        long seq = clientEvent(client, frame);
        rememberRpc(key, hash, seq);
        conn.nextId++;
        life.openSetting(conn, adapterId, frame.get("id"), new Forwarded("_session/steering", frame.get("id"), null, seq));
        conn.sendLine(line);
        save();
        return accepted(seq);
    }

    private Reply cancel(String client, Map<String, Object> frame) {
        long seq = clientEvent(client, frame);
        dropQueue("cancelled", null); // Stop means stop: the running turn and everything queued behind it (docs/ACP.md 6.4)
        Turn t = turn();
        if (t == null && nativeActive()) { // Stop reaches a turn the Claude app started too: the one thing the phone may do while it only watches
            answerPendingCancelled();
            if (!nativeCancelled) cancelNative(broker.nowMillis(), false); // the first Stop sets the one deadline; a repeat changes nothing
            save();
            return accepted(seq);
        }
        if (t == null) { save(); return accepted(seq); } // nothing to cancel: idle, parked or already over
        if (!t.sent) {
            dropTurn(); // the prompt never reached an adapter: it ends here as cancelled
            Conn live = life.live();
            if (live != null && live.ready && state.equals("queued")) setState("idle");
            else if (state.equals("queued")) setState("parked");
            save();
            return accepted(seq);
        }
        answerPendingCancelled();
        Conn live = life.live();
        if (live != null && live.ready) sendCancel();
        if (cancelDeadlineMillis == 0) cancelDeadlineMillis = broker.nowMillis() + broker.cfg.cancelGraceMillis;
        if (cancelReason == null) cancelReason = "cancelled";
        save();
        return accepted(seq);
    }

    /** The host's own Stop for a sign-out (AcpBroker.stopTasks): the same cancel the phone's Stop sends, whoever controls the session. Never throws. */
    synchronized void stopByHost() {
        if (life.isDeleted() || life.isDeleting() || acpSessionId == null && turn() == null) return;
        try {
            cancel("host", AcpJson.object("jsonrpc", "2.0", "method", "session/cancel", "params", AcpJson.object("sessionId", acpSessionId)));
        } catch (RuntimeException ignored) { /* the caller waits for the session to leave its task states and says so if it does not */ }
    }

    /** Lock held. One session/cancel per turn goes to the adapter: a phone that repeats it must not fill the queue (cancel is idempotent). */
    private void sendCancel() {
        Conn live = life.live();
        if (cancelSent || live == null) return;
        cancelSent = true;
        live.send(notification("session/cancel", AcpJson.object("sessionId", acpSessionId)));
    }

    private Reply setting(String client, Map<String, Object> frame, String method, String key, String hash) {
        if (nativeActive()) return Reply.error(409, "handed_off", "the Claude app is working on this task: watch here, or press Stop");
        Map<String, Object> params = AcpJson.map(frame, "params");
        if (params == null) return Reply.error(400, "bad_request", "params must be an object");
        boolean mode = method.equals("session/set_mode");
        if (mode ? (modes == null) : (configOptions == null || configOptions.isEmpty()))
            return Reply.error(400, "unsupported", "this agent does not offer " + (mode ? "modes" : "configuration options"));
        Object extra;
        if (mode) {
            if (AcpJson.str(params, "modeId") == null) return Reply.error(400, "bad_request", "params.modeId must be a string");
            extra = params.get("modeId");
        } else {
            if (AcpJson.str(params, "configId") == null || !params.containsKey("value")) return Reply.error(400, "bad_request", "params needs configId and value");
            extra = AcpJson.object("configId", params.get("configId"), "value", params.get("value"));
        }
        Conn conn = life.live();
        if (mode && state.equals("parked") && conn == null && modes != null && !offeredMode(extra))
            return Reply.error(400, "bad_request", "params.modeId is not a mode this agent offers"); // only a listed id is kept or shown (review of #147)
        if (mode && state.equals("parked") && conn == null && modes != null) {
            // A parked session takes a mode change as a wish: stored now, set by the revival before the next prompt is sent (review of #147: a user must be able
            // to switch Vibe to "ask first" before resuming, not only by sending a turn under the mode they want to leave). One response, as for any set_mode.
            long seq = clientEvent(client, frame);
            rememberRpc(key, hash, seq);
            desiredConfig.put("mode", extra);
            wishMode(extra); // must be set by the revival, else no prompt is sent until it is (applyConfig, ready, dispatchTurn)
            response(frame.get("id"), AcpJson.object(), null);
            Map<String, Object> update = AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", acpSessionId,
                "update", AcpJson.object("sessionUpdate", "current_mode_update", "currentModeId", extra)));
            tag(update, "phoneagent/seq", AcpJson.num(log.nextSeq()));
            tag(update, "phoneagent/synthesized", Boolean.TRUE);
            emit("update", "msg", update); // the phone's bar shows the stored mode at once
            save();
            return accepted(seq);
        }
        if (!mode && state.equals("parked") && conn == null && configOptions != null && !configOptions.isEmpty()) {
            String configId = AcpJson.str(params, "configId");
            Object value = params.get("value");
            Map<String, Object> option = optionNamed(configId);
            if (option == null) return Reply.error(400, "bad_request", "params.configId is not an option this agent offers");
            if ("boolean".equals(AcpJson.str(option, "type"))) {
                if (!(value instanceof Boolean)) return Reply.error(400, "bad_request", "params.value must be a boolean");
            } else {
                if (value == null || firstOffered(option, java.util.Collections.singletonList(value)) == null)
                    return Reply.error(400, "bad_request", "params.value is not a value this agent offers");
            }
            long seq = clientEvent(client, frame);
            rememberRpc(key, hash, seq);
            desiredConfig.put(configId, value);
            unrestored.remove(configId);
            if (!parkedConfig.containsKey(configId)) parkedConfirmed.put(configId, option.get("currentValue")); // the first wish keeps what the adapter last confirmed, even nothing (null)
            parkedConfig.put(configId, value);
            option.put("currentValue", value);
            if ("mode".equals(configId) && modes != null && value instanceof String && offeredMode(value)) wishMode(value);
            response(frame.get("id"), AcpJson.object("configOptions", AcpJson.copy(configOptions)), null);
            Map<String, Object> update = AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", acpSessionId,
                "update", AcpJson.object("sessionUpdate", "config_option_update", "configOptions", AcpJson.copy(configOptions))));
            tag(update, "phoneagent/seq", AcpJson.num(log.nextSeq()));
            tag(update, "phoneagent/synthesized", Boolean.TRUE);
            emit("update", "msg", update);
            save();
            return accepted(seq);
        }
        if (conn == null || !conn.ready || acpSessionId == null)
            return Reply.error(409, "not_ready", "the agent is not running: send a prompt first, or wait until the session is idle");
        if (life.count(Kind.SETTING) >= MAX_SETTINGS) return Reply.tooMany(); // before it is recorded: the phone retries
        long adapterId = conn.nextId;
        Map<String, Object> forwarded = AcpJson.map(AcpJson.copy(params));
        forwarded.put("sessionId", acpSessionId);
        String line = AcpJson.write(request(adapterId, method, forwarded));
        if (!conn.fits(line)) return Reply.tooMany(); // the real frame would take the queue past 256 frames or 4 MiB, even an empty one
        long seq = clientEvent(client, frame);
        rememberRpc(key, hash, seq);
        conn.nextId++;
        life.openSetting(conn, adapterId, frame.get("id"), new Forwarded(method, frame.get("id"), extra, seq));
        conn.sendLine(line);
        save();
        return accepted(seq);
    }

    /** The phone's answer to a pending agent request (docs/ACP.md 7): a response frame with the broker's id "a<n>". */
    private Reply answer(String client, Map<String, Object> frame) {
        Object id = frame.get("id");
        if (!(id instanceof String)) return Reply.error(400, "bad_request", "an answer carries the request id \"a<n>\" of the pending request");
        Object result = frame.get("result");
        Map<String, Object> resultMap = AcpJson.map(result);
        if (frame.get("error") != null || resultMap == null) return Reply.error(400, "bad_request", "an answer is a response with a result object");
        Open open = life.pending((String) id);
        Pending p = open == null ? null : (Pending) open.data;
        if (p == null) {
            String text = (String) id;
            boolean known = text.matches("a[0-9]{1,18}") && Long.parseLong(text.substring(1)) < nextRequest;
            return known ? Reply.error(409, "already_answered", "that request was already answered or is gone")
                : Reply.error(400, "bad_request", "no such request");
        }
        if (p.nativeOrigin) return Reply.error(409, "handed_off", "this question is waiting in the Claude app, which is working on this task");
        String outcome;
        if (p.kind.equals("permission")) {
            Map<String, Object> choice = AcpJson.map(resultMap, "outcome");
            String kind = AcpJson.str(choice, "outcome");
            if ("cancelled".equals(kind)) outcome = "cancelled";
            else if ("selected".equals(kind)) {
                String option = AcpJson.str(choice, "optionId");
                if (option == null || !p.options.contains(option)) return Reply.error(400, "bad_option", "optionId is not one of the request's options");
                outcome = option;
            } else return Reply.error(400, "bad_request", "result.outcome.outcome must be \"selected\" or \"cancelled\"");
        } else {
            String action = AcpJson.str(resultMap, "action");
            if (!("accept".equals(action) || "decline".equals(action) || "cancel".equals(action))) return Reply.error(400, "bad_request", "result.action must be accept, decline or cancel");
            outcome = action;
        }
        Conn live = life.live();
        if (live == null || life.takePending(p.id) == null) return Reply.error(409, "already_answered", "that request is gone with its adapter");
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("jsonrpc", "2.0"); out.put("id", p.adapterId); out.put("result", AcpJson.copy(resultMap));
        live.send(out);
        long seq = host("request_resolved", "request_id", p.id, "by", client, "outcome", outcome);
        if (life.count(Kind.PENDING) == 0 && state.equals("requires_action")) setState("running");
        lastOutputMillis = broker.nowMillis();
        save();
        return accepted(seq);
    }

    /** Spec: a cancel answers every pending permission request cancelled (and an elicitation cancel). */
    private void answerPendingCancelled() {
        Conn live = life.live();
        for (Open open : life.takePendings()) {
            Pending p = (Pending) open.data;
            Map<String, Object> result = p.kind.equals("permission")
                ? AcpJson.object("outcome", AcpJson.object("outcome", "cancelled")) : AcpJson.object("action", "cancel");
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            out.put("jsonrpc", "2.0"); out.put("id", p.adapterId); out.put("result", result);
            if (live != null) live.send(out);
            host("request_resolved", "request_id", p.id, "by", "host", "outcome", "cancelled");
        }
        if (state.equals("requires_action")) setState("running");
    }

    // --- close and delete ----------------------------------------------------------------------------------------------

    /**
     * Park now: cancel a running turn with the grace of section 9.5, stop the adapter, state parked. Idempotent. A session whose
     * adapter could not be confirmed stopped tries the stop again instead (in the background; the snapshot shows the outcome).
     */
    Reply close(String client) {
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting()) return Reply.error(404, "not_found", "no such session");
            if (!mayControl(client)) return notController(client);
            if (life.state() == AcpLifecycle.State.QUARANTINED) { life.stop(Reason.CLOSE); return Reply.ok(snapshot(false)); } // tries the stop again, in the background
            Turn t = turn();
            if (state.equals("parked") && t == null) return Reply.ok(snapshot(false)); // already parked: nothing to do
            dropQueue("closed", null); // close stops the turn and everything queued behind it
            Conn live = life.live();
            if (t != null && t.sent && live != null && live.ready) {
                // The turn gets the grace to end by itself; the tick parks the session when it has (or force-stops it).
                answerPendingCancelled();
                sendCancel();
                if (cancelDeadlineMillis == 0) cancelDeadlineMillis = broker.nowMillis() + broker.cfg.cancelGraceMillis;
                if (cancelReason == null) cancelReason = "cancelled";
                forcedPark = "closed";
                save();
                return Reply.ok(snapshot(false));
            }
            if (t != null) dropTurn(); // queued or starting with a prompt that was not sent: it is dropped
            parkLocked("closed");
            return Reply.ok(snapshot(false));
        }
    }

    /**
     * Delete: the lifecycle stops the adapter (joining a stop already under way, trying again after one that could not confirm; a launch in flight is
     * reaped when it returns) and answers every open request at once; the files go only when the lifecycle is gone, and the session is deleted only when
     * they are verifiably gone. Null when the session is gone; else the answer for the phone: 409 not_stopped when the lifecycle did not reach gone within
     * the bound or is quarantined (nothing is deleted, nothing is released), 409 busy for a second delete, or 500 internal when the files could not be
     * removed (an adapter's directory without permission, a full or failing disk): the session stays registered and whole, and the delete may be repeated.
     * The adapter's files (work/) go first and are verified before the session's own record and log are touched, so a failure leaves a session that still loads.
     */
    Reply destroy() {
        synchronized (this) {
            if (forks > 0) return Reply.error(409, "busy", "a fork of this session is under way; delete it when the fork has settled");
            if (!life.beginDelete()) return Reply.error(409, "busy", "this session is already being deleted");
            deleteBegun = true;
            cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
            if (!quarantinedError()) { setState("parked"); parkedAt = broker.now(); hasParkedAt = true; }
            save();
        }
        if (life.awaitGone(broker.cfg.deleteWaitMillis) != AcpLifecycle.Wait.GONE) {
            abortDelete();
            life.endDelete(false);
            return Reply.error(409, "not_stopped", "the agent's processes could not be confirmed stopped, so nothing was deleted; try again later");
        }
        if (!awaitPublishers()) {
            abortDelete();
            life.endDelete(false);
            return Reply.error(409, "busy", "a page is being kept for this session; try again in a moment");
        }
        if (!removeFiles()) {
            abortDelete();
            life.endDelete(false);
            return Reply.error(500, "internal", "the session's files could not be removed, so the session stays; try again later");
        }
        synchronized (this) {
            life.endDelete(true);
            log.close(); logClosed = true;
            notifyAll();
        }
        broker.syncReservation(life);
        return null;
    }

    // --- publication of a preview's media against a delete ----------------------------------------------------------------------

    private int publishing;
    private boolean deleteBegun;

    /**
     * A preview (GET .../preview) is about to write its pictures into this session's media folder: false once a delete has begun or the session is gone, so nothing is recreated
     * under a delete. Every true is paired with {@link #endPublish}; a delete waits for them before it removes the files, so it never meets a folder that fills while it is emptied.
     */
    synchronized boolean beginPublish() {
        if (deleteBegun || deleteClaimed || logClosed) return false;
        publishing++;
        return true;
    }

    synchronized void endPublish() {
        publishing--;
        notifyAll();
    }

    private synchronized void abortDelete() { deleteBegun = false; }

    /** True when no preview is writing into the session any more (they end by themselves, within seconds; one that does not in 10 s stops the delete, which can be asked again). */
    private synchronized boolean awaitPublishers() {
        long end = System.nanoTime() + 10_000_000_000L;
        while (publishing > 0) {
            long left = (end - System.nanoTime()) / 1_000_000L;
            if (left <= 0) return false;
            try { wait(left); } catch (InterruptedException stop) { Thread.currentThread().interrupt(); return false; }
        }
        return true;
    }

    // --- delete asks the harness (docs/ACP.md 6.6) ---------------------------------------------------------------------------

    synchronized void releaseDelete() { deleteClaimed = false; }

    /**
     * Asks the harness to delete its own copy of the conversation before the host's files go (docs/ACP.md 6.6). Never fails the delete: the answer says what
     * happened. keep: the body said so. none: the session never had an adapter session. unsupported: the adapter has no delete. A running adapter (idle or in a
     * turn) takes the call itself; otherwise a one-shot adapter operation does (parking idle adapters of other sessions first, never a running turn). Bounded by
     * harness_op_wait. Not called with this session's monitor held.
     */
    HarnessCopy deleteHarnessCopy(boolean keep) {
        String sid;
        Map<String, Object> caps;
        synchronized (this) { sid = acpSessionId; caps = agentCapabilities; }
        if (sid == null) return new HarnessCopy("none", "the session never had an adapter session"); // the order: none, keep, unsupported, then the call
        if (keep) return new HarnessCopy("kept", "keep requested");
        Map<String, Object> sessionCaps = AcpJson.map(caps, "sessionCapabilities");
        String method = sessionCaps != null && sessionCaps.get("delete") != null ? "session/delete" : DELETE_EXTENSIONS.get(harness);
        if (method == null) return new HarnessCopy("unsupported", "the adapter has no delete");
        long deadline = System.nanoTime() + broker.cfg.harnessOpWaitMillis * 1_000_000L;
        Conn live;
        synchronized (this) { // an adapter that is starting or stopping is waited for: the call goes to it once ready, else to a one-shot operation once it is gone
            while (true) {
                live = life.live();
                if (live != null && live.ready) break;
                AcpLifecycle.State now = life.state();
                if (now == AcpLifecycle.State.GONE) { live = null; break; }
                if (now == AcpLifecycle.State.QUARANTINED) return new HarnessCopy("kept", "the agent's processes could not be confirmed stopped");
                long left = (deadline - System.nanoTime()) / 1_000_000L;
                if (left <= 0) return new HarnessCopy("kept", now == AcpLifecycle.State.STARTING || live != null ? "the adapter was still starting" : "the device is busy");
                try { wait(Math.min(left, 100)); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return new HarnessCopy("kept", "interrupted"); }
            }
        }
        Map<String, Object> params = AcpJson.object("sessionId", sid);
        if (live != null) {
            try {
                Waiter waiter = exchange(live, method, params, 0, deadline);
                if (waiter.failure != null) return new HarnessCopy("kept", "the adapter ended before it answered");
                return copyAnswer(waiter.frame);
            } catch (StartFailure failed) {
                return new HarnessCopy("kept", failed.code.equals("adapter_start_timeout") ? "the adapter did not answer in time" : "the adapter ended before it answered");
            }
        }
        List<AcpBroker.Step> steps = new ArrayList<AcpBroker.Step>();
        steps.add(new AcpBroker.Step(method, params));
        AcpBroker.OneShot got = broker.oneShot(harness, work, steps, false, true, Math.max(0, (deadline - System.nanoTime()) / 1_000_000L));
        if (!got.ran) return new HarnessCopy("kept", AcpFrames.withRefusedRequest(got.failure == null ? "the adapter did not answer in time" : got.failure, got.requests));
        HarnessCopy copy = copyAnswer(got.answers.get(0));
        return copy.reason == null ? copy : new HarnessCopy(copy.copy, AcpFrames.withRefusedRequest(copy.reason, got.requests));
    }

    /** Whether a delete reaches the harness's own copy (docs/ACP.md 6.6): true if the adapter advertises sessionCapabilities.delete or the harness has a delete extension (vibe), false if not, null while the capabilities are unknown. */
    static Boolean deletesHarnessCopy(String harness, Map<String, Object> capabilities) {
        if (capabilities == null) return null;
        Map<String, Object> sessionCaps = AcpJson.map(capabilities, "sessionCapabilities");
        return (sessionCaps != null && sessionCaps.get("delete") != null) || DELETE_EXTENSIONS.containsKey(harness);
    }

    /** The adapter's answer to session/delete: success, or "not found" (the copy is gone), is deleted; any other error is kept, with its text. */
    private static HarnessCopy copyAnswer(Map<String, Object> frame) {
        if (frame == null) return new HarnessCopy("kept", "the adapter did not answer in time");
        Map<String, Object> error = AcpJson.map(frame.get("error"));
        if (error == null) return new HarnessCopy("deleted", null);
        Long code = AcpJson.integer(error.get("code"));
        String message = AcpFrames.cleanText(String.valueOf(error.get("message")), new boolean[1]);
        String lower = message.toLowerCase(java.util.Locale.ROOT);
        boolean gone = lower.contains("not found") || lower.contains("no such") || lower.contains("unknown session") || lower.contains("does not exist");
        if (code == null || code != -32601) { if ((code != null && code == -32002) || gone) return new HarnessCopy("deleted", null); }
        return new HarnessCopy("kept", AcpFrames.errorReason("the adapter refused: ", error, "no message"));
    }

    private boolean quarantinedError() { return error != null && "not_stopped".equals(AcpJson.str(error, "code")); }

    /**
     * The session's files, verified: the adapter's work/ first, then everything else but the record and the log, then those, then the directory. False
     * as soon as one step leaves something behind, so a failure stops while the record and the log are still whole.
     */
    private boolean removeFiles() {
        if (!removeTree(work)) return false;
        File state = new File(dir, "state.json"), logFile = new File(dir, "log.jsonl");
        File[] rest = dir.listFiles();
        if (rest == null) return false;
        for (File entry : rest) if (!entry.equals(state) && !entry.equals(logFile) && !removeTree(entry)) return false;
        return removeTree(state) && removeTree(logFile) && removeTree(dir);
    }

    /**
     * Removes the file and everything under it, and says whether nothing is left: a directory that cannot be listed, or an entry that cannot be
     * removed, is a failure (never skipped). A symbolic link is removed, never followed.
     */
    static boolean removeTree(File file) {
        boolean clean = true;
        if (file.isDirectory() && !Files.isSymbolicLink(file.toPath())) {
            file.setWritable(true); // the pad directory is read-only (0555): its file cannot be removed until the owner may write there again
            File[] children = file.listFiles();
            if (children == null) clean = false;
            else for (File child : children) if (!removeTree(child)) clean = false;
        }
        if (!file.delete() && Files.exists(file.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS)) clean = false;
        return clean;
    }

    /** Shutdown (broker.stop) begins: nothing new starts, every open request is answered, the stop runs (or the launch in flight is reaped when it returns). */
    void shutdownBegin() {
        synchronized (this) { life.beginShutdown(); notifyAll(); }
    }

    void awaitShutdown(long waitMillis) { life.awaitShutdown(waitMillis); }

    synchronized void closeLog() { log.close(); logClosed = true; }

    /** Shutdown waits (bounded) for the stop or the launch, then closes the log; the session stays on disk. */
    void shutdownEnd(long waitMillis) {
        awaitShutdown(waitMillis);
        closeLog();
    }

    // --- frames -----------------------------------------------------------------------------------------------------------

    private static Map<String, Object> request(long id, String method, Map<String, Object> params) {
        Map<String, Object> frame = new LinkedHashMap<String, Object>();
        frame.put("jsonrpc", "2.0"); frame.put("id", AcpJson.num(id)); frame.put("method", method); frame.put("params", params);
        return frame;
    }

    private static Map<String, Object> notification(String method, Map<String, Object> params) {
        Map<String, Object> frame = new LinkedHashMap<String, Object>();
        frame.put("jsonrpc", "2.0"); frame.put("method", method); frame.put("params", params);
        return frame;
    }

    // --- the dispatcher: starting adapters and sending turns -------------------------------------------------------------

    /**
     * Moves a queued session on: sends its turn to a ready adapter, or starts an adapter for it. Called without locks by the
     * broker's tick and after each accepted prompt; calls the gate and the broker's slot table, which may refuse, and then
     * the session stays queued (device_busy).
     */
    void pump() {
        boolean send = false, start = false;
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting() || !state.equals("queued") || rcOp != null || (rcUnsure && life.live() != null && life.live() == rcOwner)) return; // a /remote-control call is under way, or its outcome is unknown: the waiting prompt is not sent on that adapter (containUnconfirmed settles it when the disconnect cannot be told)
            Conn live = life.live();
            if (live != null && live.ready) { send = true; life.setBusy(true); } // the gate is wanted before it is asked for, so a give-back cannot slip in between
            else if (life.state() == AcpLifecycle.State.GONE && life.beginAdmission()) start = true; // one admission at a time
        }
        if (send) {
            if (!broker.ensureGate(life)) { releaseDispatch(); blocked(); return; }
            boolean overtaken = false;
            synchronized (this) {
                Conn live = life.live();
                if (life.isDeleted() || life.isDeleting() || !state.equals("queued") || live == null || !live.ready) overtaken = true;
                else {
                    Turn t = turn();
                    if (t != null && !t.sent) dispatchTurn(live, false); else setState("idle");
                    save();
                }
            }
            if (overtaken) releaseDispatch(); // a close or delete got in while the gate was being taken, or another dispatcher sent the prompt: give back only what the session no longer needs
            return;
        }
        if (!start) return;
        boolean launched = false;
        try {
            if (!broker.admit(life)) { blocked(); return; }
            synchronized (this) {
                if (!life.isDeleting() && state.equals("queued") && life.launch()) {
                    setState("starting");
                    lastOutputMillis = broker.nowMillis();
                    save();
                    launched = true;
                }
            }
        } finally {
            if (!launched) life.cancelAdmission(); // gives back what the admission took
        }
    }

    /** The state in which the session needs the device gate (docs/ACP.md 9.2). Lock held. */
    /** Lock held. While Continue in Claude is connecting, connected or uncertain the adapter holds the device (power): a turn typed in the Claude app needs nothing new. */
    private boolean continueHoldsDevice() { return rcEngaged() || rcOp != null || rcState.equals("connecting") || rcUnsure; }

    /** Continue in Claude is connected (or uncertain): the adapter finishes above a lowered number. */
    synchronized boolean connectedToClaude() { return rcEngaged() || rcUnsure; }

    private boolean gateWanted() { return state.equals("starting") || state.equals("running") || state.equals("requires_action") || continueHoldsDevice(); } // an adapter the Claude app is connected to holds the device (power) while it is connected: a turn typed there needs nothing new (D88 R4)

    /** A dispatcher that asked for the gate and finds its operation done by someone else (or overtaken) re-evaluates what the session needs: it never clears a demand another dispatcher's turn now has. */
    private void releaseDispatch() {
        synchronized (this) { life.setBusy(gateWanted()); }
        broker.syncReservation(life);
    }

    private synchronized void blocked() {
        if (!state.equals("queued")) return;
        String why = broker.waitReason(id);
        String reason = why != null ? why : "device_busy";
        if (queuedAnnounced && reason.equals(queueReason)) return; // told once per reason: a changed blocker (memory instead of the number) is shown
        queuedAnnounced = true;
        queueReason = reason;
        host("queued", "reason", queueReason);
        save();
    }

    /** Sends the stored prompt to the adapter. Lock held; the gate is held; the adapter is ready. */
    private void dispatchTurn(Conn conn, boolean fromQueue) {
        if (parkedMode != null) { refuseTurn(MODE_FAILURE + "the agent did not take it"); return; } // never a prompt under the mode the user asked to leave
        String unconfirmed = vibeModeUnconfirmed();
        if (unconfirmed != null) { refuseTurn(MODE_FAILURE + unconfirmed); return; } // a retry after a refused Vibe mode is refused too, never sent under another mode
        Turn t = turn();
        long adapterId = conn.nextId++;
        Map<String, Object> params = AcpJson.map(AcpJson.copy(t.params));
        params.put("sessionId", acpSessionId);
        life.markSent(life.prompt(), conn, adapterId);
        t.sent = true;
        setState("running");
        lastOutputMillis = broker.nowMillis();
        cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null; cancelSent = false;
        turnText.reset();
        modelUsed = false; usedAtStart = lastUsed; // a new turn: no evidence yet that it reached the provider
        if (fromQueue) host("turn_started", "request_id", t.requestId, "from_queue", Boolean.TRUE);
        else host("turn_started", "request_id", t.requestId);
        conn.send(request(adapterId, "session/prompt", params));
    }

    // --- the adapter's lifetime ---------------------------------------------------------------------------------------------

    /** Starts the three threads of an adopted adapter: the stdout reader, the stdin writer and the stderr pump. Lock held. */
    private void startThreads(final Conn conn) {
        Thread reader = new Thread(new Runnable() { @Override public void run() { readLoop(conn); } }, "acp-read-" + id);
        Thread writer = new Thread(new Runnable() { @Override public void run() { writeLoop(conn); } }, "acp-write-" + id);
        Thread errors = new Thread(new Runnable() { @Override public void run() { errorLoop(conn); } }, "acp-err-" + id);
        Thread watcher = new Thread(new Runnable() { @Override public void run() { watchExit(conn); } }, "acp-exit-" + id);
        reader.setDaemon(true); writer.setDaemon(true); errors.setDaemon(true); watcher.setDaemon(true);
        conn.reader = reader; conn.writer = writer; conn.errors = errors;
        reader.start(); writer.start(); errors.start(); watcher.start();
    }

    private void writeLoop(Conn conn) {
        OutputStream stdin = conn.adapter.stdin();
        try {
            while (true) {
                String line = conn.out.take();
                if (line == Conn.POISON) break;
                byte[] bytes = (line + "\n").getBytes(StandardCharsets.UTF_8);
                conn.queuedFrames.decrementAndGet();
                conn.queuedBytes.addAndGet(-(long) bytes.length); // the line and its newline, as sendLine counted them
                stdin.write(bytes);
                stdin.flush();
            }
        } catch (IOException | InterruptedException ended) { // the reader sees the adapter go
        }
        AcpLifecycle.closeQuietly(stdin);
    }

    /**
     * stderr goes to adapter.log, redacted and capped, never into the session's events. The cap counts what the file already holds; a new
     * epoch finds it rotated to adapter.log.1 (rotateAdapterLog), so the two files together never exceed twice the cap. The file is opened at the
     * first byte, and a pump whose adapter's stop is over (Conn.retired) writes nothing more: the stop joins this thread, so the next epoch never overlaps it.
     */
    private void errorLoop(Conn conn) {
        Redactor.Stream redactor = new Redactor.Stream();
        AcpNative.Stream links = new AcpNative.Stream();
        File file = new File(dir, "adapter.log");
        OutputStream out = null;
        long written = 0;
        try (InputStream in = conn.adapter.stderr()) {
            byte[] buffer = new byte[16384];
            int n;
            while ((n = in.read(buffer)) > 0) {
                synchronized (conn.logLock) { // the whole write is one critical section against the end of this epoch's stop (Conn.finish): after it, no byte reaches adapter.log
                    if (conn.retired) break;
                    broker.hooks.pumpWrite(conn.epoch);
                    byte[] clean = links.feed(redactor.feed(buffer, n)); // a Claude session link in the adapter's own log lines too (the SDK's Remote Control helper writes its failures to stderr)
                    if (clean.length == 0) continue;
                    if (out == null) { written = file.length(); out = new java.io.FileOutputStream(file, true); }
                    if (written + clean.length > AcpBroker.ADAPTER_LOG_BYTES) {
                        if (written < AcpBroker.ADAPTER_LOG_BYTES) out.write("\n[adapter.log is full; the rest of stderr is dropped]\n".getBytes(StandardCharsets.UTF_8));
                        written = AcpBroker.ADAPTER_LOG_BYTES + 1;
                        continue;
                    }
                    out.write(clean); written += clean.length;
                }
            }
            byte[] tail = redactor.finish(), fed = links.feed(tail), held = links.finish(), rest = new byte[fed.length + held.length];
            System.arraycopy(fed, 0, rest, 0, fed.length);
            System.arraycopy(held, 0, rest, fed.length, held.length);
            synchronized (conn.logLock) {
                if (!conn.retired && rest.length > 0) {
                    if (out == null) { written = file.length(); out = new java.io.FileOutputStream(file, true); }
                    if (written + rest.length <= AcpBroker.ADAPTER_LOG_BYTES) out.write(rest);
                }
            }
        } catch (IOException | RuntimeException ignored) {
        } finally {
            if (out != null) try { out.close(); } catch (IOException ignored) { }
        }
    }

    /** A new epoch starts a new stderr file: the old one is kept once, as adapter.log.1, replacing any older. Lock not needed (one launch at a time). */
    private void rotateAdapterLog() {
        File current = new File(dir, "adapter.log"), old = new File(dir, "adapter.log.1");
        if (!current.isFile() || current.length() == 0) return;
        old.delete();
        current.renameTo(old);
    }

    private void readLoop(Conn conn) {
        InputStream in = conn.adapter.stdout();
        int max = broker.cfg.maxFrameBytes;
        byte[] buffer = new byte[65536];
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        try {
            int n;
            while ((n = in.read(buffer)) > 0) {
                int start = 0;
                for (int i = 0; i < n; i++) {
                    if (buffer[i] != '\n') continue;
                    line.write(buffer, start, i - start);
                    start = i + 1;
                    if (line.size() > max) { protocolViolation(conn, "a frame over " + max + " bytes"); return; }
                    byte[] bytes = line.toByteArray();
                    line.reset();
                    handleBytes(conn, bytes);
                }
                if (start < n) {
                    line.write(buffer, start, n - start);
                    if (line.size() > max) { protocolViolation(conn, "a frame over " + max + " bytes"); return; }
                }
            }
        } catch (IOException closed) { // the pipe closed under us: the adapter is gone or being stopped
        }
        adapterGone(conn);
    }

    /**
     * The adapter's exit is noticed from the adapter itself, not only from the end of stdout: a tool that outlives the adapter and keeps writing holds the relay open (the keeper relays to
     * us for up to 60 s after the command is gone). The end of stdout is the proof that everything the adapter wrote was read, and settles normally in the reader; when it has not come within
     * exitDrainMillis of the exit, the exit (and its code, from the keeper's status file) is settled here with a transport_cut event: the words after the bound are cut, said and not hidden.
     */
    private void watchExit(Conn conn) {
        long exitSeen = 0;
        while (!conn.goneReported.get() && !conn.retired && !conn.discard) {
            try { Thread.sleep(50); } catch (InterruptedException interrupted) { return; }
            long now = System.nanoTime();
            if (exitSeen == 0) {
                if (conn.adapter.exitCode() == null) continue;
                exitSeen = now;
            }
            // The end of stdout is the proof that everything the adapter wrote was read (the keeper closes it after the relay is empty); that path settles normally. Only when it does not come within
            // the bound (a tool keeps writing into the relay) is the exit settled here, and it says so: the words after the bound are cut, said and not hidden.
            if (now - exitSeen >= broker.cfg.exitDrainMillis * 1_000_000L) { synchronized (this) { host("transport_cut", "waited_ms", AcpJson.num(broker.cfg.exitDrainMillis)); } adapterGone(conn); return; }
        }
    }

    private void handleBytes(Conn conn, byte[] bytes) {
        try {
            synchronized (this) {
                if (!life.accepts(conn)) return;
                handleLine(conn, new String(bytes, StandardCharsets.UTF_8));
            }
        } catch (RuntimeException broken) { // a bug here must end the adapter, not the reader thread silently
            System.err.println("acp session " + id + ": " + broken);
            protocolViolation(conn, "the broker could not process a frame");
        }
    }

    private synchronized void noise(Conn conn, String what) {
        conn.badRun++;
        if (conn.lastProtocolErrorLine < 0 || conn.lines - conn.lastProtocolErrorLine >= 100) {
            conn.lastProtocolErrorLine = conn.lines;
            host("protocol_error", "detail", what);
        }
        if (conn.badRun >= 3) protocolViolation(conn, "three lines in a row that are not JSON-RPC frames");
    }

    /** The adapter broke the protocol badly enough to end it (a frame over the limit, a flood of requests, three bad lines). */
    private void protocolViolation(Conn conn, String detail) {
        synchronized (this) {
            if (!life.accepts(conn)) return;
            host("protocol_error", "detail", detail);
            failedAdapter(conn, "protocol_error", detail, null);
        }
    }

    /** The adapter's stdout ended: it exited, or it is being stopped (then nothing is reported). */
    private void adapterGone(Conn conn) {
        if (!conn.goneReported.compareAndSet(false, true)) return; // the reader's end of stdout and the exit watcher: once
        if (conn.adapter.outputCut()) synchronized (this) { if (life.accepts(conn)) host("transport_cut", "by", "keeper"); } // stdout ended because the keeper cut it, not because it was drained: said
        Integer code = awaitExit(conn.adapter);
        synchronized (this) {
            if (!life.accepts(conn)) { failWaiters(conn, "the adapter stopped"); return; }
            failedAdapter(conn, null, null, code);
        }
    }

    private static Integer awaitExit(AcpAdapters.Adapter adapter) {
        long until = System.nanoTime() + 1_000_000_000L;
        while (adapter.alive() && adapter.exitCode() == null && System.nanoTime() < until) {
            try { Thread.sleep(20); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
        }
        return adapter.exitCode();
    }

    /**
     * The adapter ended (exit, or ended by us for a protocol error), not by a stop we asked for. Lock held. code is its exit
     * code if it exited; protocolCode/detail say why we ended it. The lifecycle's stop answers every open request now (a running turn
     * ends adapter_exited) and the session is parked (the next prompt revives it). While the adapter starts, the starter reports the
     * failure (its call fails) and ends the session through fail().
     */
    private void failedAdapter(Conn conn, String protocolCode, String detail, Integer code) {
        Turn t = turn();
        boolean duringTurn = t != null && t.sent;
        conn.ended = true;
        if (state.equals("starting")) {
            failWaiters(conn, protocolCode != null ? detail : "the adapter exited during start");
            return;
        }
        host("adapter_exited", "code", code == null ? null : AcpJson.num(code), "during_turn", duringTurn);
        Map<String, Object> error = protocolCode == null ? null : AcpJson.object("code", protocolCode, "message", detail);
        cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
        life.stop(Reason.exit(error));
        setState("parked");
        parkedAt = broker.now(); hasParkedAt = true;
        save();
    }


    private void failWaiters(Conn conn, String why) {
        for (Waiter waiter : conn.waiters.values()) {
            if (!waiter.done) { waiter.done = true; waiter.failure = why; }
        }
        notifyAll();
    }

    /** Parks an idle, unqueued session (docs/ACP.md 9.2: a job or sign-in needs the device). Returns false if it is not idle. */
    /** When this session last went idle (broker clock millis). */
    synchronized long idleSince() { return idleSinceMillis; }

    /** The user lowered the number: an idle adapter that Continue in Claude is not connected to is parked; a connected one finishes above the number. */
    boolean parkIfIdleForNumber() {
        synchronized (this) { return !continueHoldsDevice() && parkIfIdle("limit lowered"); } // one critical section: a connection cannot start between the check and the park
    }

    boolean parkIfIdle(String why) {
        synchronized (this) {
            Conn live = life.live();
            if (life.isDeleted() || life.isDeleting() || !state.equals("idle") || life.count(Kind.PENDING) > 0 || turn() != null || live == null || !live.ready || rcOp != null || nativeTurn) return false;
            parkLocked(why);
            return true;
        }
    }

    /** Lock held. Parks the session now: event, the lifecycle's stop (which answers what is still open), state. */
    private void parkLocked(String why) {
        host("parked", "why", why);
        cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
        life.stop(why.equals("closed") ? Reason.CLOSE : Reason.PARK);
        setState("parked");
        parkedAt = broker.now(); hasParkedAt = true;
        save();
    }

    // --- timers ---------------------------------------------------------------------------------------------------------------

    /** Called by the broker's tick: the retry of a quarantined stop, expiry of requests, the cancel grace, the stall, the idle park; then the dispatcher. */
    void tick(long now) {
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting()) return;
            life.retryDue(now); // every 60 s, five times; close and delete try on top of these
            Conn live = life.live();
            if (live != null && live.ready) {
                for (Pending p : pendingList()) {
                    if (broker.now() >= p.expires) expire(p);
                }
                Turn t = turn();
                boolean running = t != null && t.sent;
                if (running && cancelDeadlineMillis != 0 && now >= cancelDeadlineMillis) forceStop();
                else if (running && cancelDeadlineMillis == 0 && life.count(Kind.PENDING) == 0 && state.equals("running") && now - lastOutputMillis >= broker.cfg.stallMillis) {
                    host("stalled");
                    sendCancel();
                    cancelDeadlineMillis = now + broker.cfg.cancelGraceMillis;
                    cancelReason = "adapter_stalled";
                    dropQueue("cancelled", null); // a stall escalation cancels the turn, and so what waits behind it
                } else if (state.equals("idle") && t == null && rcOp == null && life.count(Kind.PENDING) == 0 && now - idleSinceMillis >= idleParkMillis()) parkLocked("idle");
                if (nativeActive()) nativeWatch(now);
                maybeRemoteOp();
            }
        }
        broker.syncIfNeeded(life);
        pump();
    }

    /** A pending request reached its time: answered cancelled; the turn gets the cancel grace to end, else the session parks. */
    private void expire(Pending p) {
        life.takePending(p.id);
        Map<String, Object> result = p.kind.equals("permission")
            ? AcpJson.object("outcome", AcpJson.object("outcome", "cancelled")) : AcpJson.object("action", "cancel");
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("jsonrpc", "2.0"); out.put("id", p.adapterId); out.put("result", result);
        Conn live = life.live();
        if (live != null) live.send(out);
        host("request_expired", "request_id", p.id);
        if (p.nativeOrigin) { save(); return; } // the Claude app's turn is not the phone's to cancel or park: it ends by itself (nativeWatch)
        if (life.count(Kind.PENDING) == 0 && state.equals("requires_action")) setState("running");
        if (life.count(Kind.PENDING) == 0 && cancelDeadlineMillis == 0) {
            cancelDeadlineMillis = broker.nowMillis() + broker.cfg.cancelGraceMillis;
            cancelReason = "cancelled";
            dropQueue("cancelled", null); // the expiry of a request cancels the turn, and so what waits behind it
            forcedPark = "expired";
        }
        save();
    }

    /** The grace ran out and the prompt is still not answered: SIGTERM the tree, end the turn, park. */
    private void forceStop() {
        String reason = cancelReason == null ? "cancelled" : cancelReason;
        host("cancel_forced");
        String why = forcedPark;
        cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
        life.stop(reason.equals("adapter_stalled") ? Reason.STALL : Reason.CANCEL_FORCED); // request_lost, the settings calls and the turn are answered now
        if (why != null) host("parked", "why", why);
        setState("parked");
        parkedAt = broker.now(); hasParkedAt = true;
        save();
    }

    // --- ending turns -----------------------------------------------------------------------------------------------------------

    /** The prompt never reached an adapter: it ends here as cancelled (its one response, then turn_ended). Lock held. */
    private void dropTurn() {
        Turn t = takeTurn();
        if (t != null) endTurnByHost(t, "cancelled", null, true);
    }

    private List<Object> sendNextJson() {
        List<Object> out = new ArrayList<Object>();
        for (Queued q : sendNext) out.add(AcpJson.object("request_id", q.requestId, "seq", AcpJson.num(q.seq), "since", AcpJson.num(q.since)));
        return out;
    }

    /** A queued prompt that will never be sent: its one synthesized response (a cancelled result that says why) and the host's queue_dropped. Lock held; it is out of sendNext already. */
    private void dropOne(Queued q, String why, String stopReason) {
        response(q.requestId, AcpJson.object("stopReason", "cancelled", "_meta", AcpJson.object("phoneagent/synthesized", Boolean.TRUE, "phoneagent/queue_dropped", why)), null);
        if (stopReason == null) host("queue_dropped", "request_id", q.requestId, "why", why);
        else host("queue_dropped", "request_id", q.requestId, "why", why, "stop_reason", stopReason);
    }

    /** Drops every queued prompt, in queue order (docs/ACP.md 6.4). Lock held. */
    private void dropQueue(String why, String stopReason) {
        while (!sendNext.isEmpty()) dropOne(sendNext.remove(0), why, stopReason);
    }

    /** The turn's adapter ended without an answer: what waits behind it is dropped for the reason the turn ended (the table of docs/ACP.md 6.4). Lock held. */
    private void dropQueueFor(Reason reason) {
        if (sendNext.isEmpty()) return;
        switch (reason.name) {
            case "close": case "delete": dropQueue("closed", null); break;
            case "cancel_forced": case "stall": dropQueue("cancelled", null); break;
            case "exit": dropQueue("turn_ended", "adapter_exited"); break;
            case "shutdown": dropQueue("host_restarted", null); break; // as a restart would drop it (the other backend does the same)
            case "fail": dropQueue("turn_ended", "error"); break;
            default: dropQueue("turn_ended", "cancelled");
        }
    }

    /**
     * The turn ended normally on a live adapter: the first queued prompt becomes the turn, on the same adapter, with the state staying running (the gate is kept,
     * no idle in between). host events: turn_ended (written already), then turn_started {from_queue:true}. Lock held; the adapter is ready.
     */
    private void promoteNext(Conn conn) {
        Queued q = sendNext.remove(0);
        Turn t = new Turn();
        t.seq = q.seq; t.started = broker.now(); t.requestId = q.requestId; t.params = q.params;
        life.openPrompt(t.requestId, t);
        error = null; hasParkedAt = false;
        dispatchTurn(conn, true);
    }

    /**
     * Ends the turn t (already taken from the open requests) without the adapter's answer: the phone's prompt gets a synthesized response
     * event (a cancelled result, or an error), then host turn_ended. Lock held.
     */
    private void endTurnByHost(Turn t, String stopReason, Map<String, Object> errorInfo, boolean cancelledResult) {
        if (cancelledResult) {
            response(t.requestId, AcpJson.object("stopReason", "cancelled", "_meta", AcpJson.object("phoneagent/synthesized", Boolean.TRUE)), null);
        } else {
            String message = errorInfo != null && errorInfo.get("message") != null ? String.valueOf(errorInfo.get("message")) : "the agent ended the turn: " + stopReason;
            response(t.requestId, null, AcpJson.object("code", AcpJson.num(ERR_INTERNAL), "message", message,
                "data", AcpJson.object("synthesized", Boolean.TRUE, "stop_reason", stopReason)));
        }
        finishTurnRecord(t.requestId, null, stopReason, errorInfo, t);
    }

    /** host turn_ended and last_turn. t may be null when only the saved request id is known (recovery). */
    private void finishTurnRecord(Object requestId, Map<String, Object> savedTurn, String stopReason, Map<String, Object> errorInfo, Turn t) {
        Map<String, Object> fields = new LinkedHashMap<String, Object>();
        fields.put("request_id", requestId); fields.put("stop_reason", stopReason);
        if (errorInfo != null) fields.put("error", errorInfo);
        // The asks flag (docs/ACP.md 8A): only a normal end of a turn this process ran is classified (a recovered one has lost its text). The event and
        // last_turn carry the tier and the names of the rules that fired, never any text.
        String text = turnText.take();
        AcpAsks.Result asks = "end_turn".equals(stopReason) && t != null ? AcpAsks.classify(text) : null;
        if (asks != null) { fields.put("asks", asks.asks); fields.put("asks_signals", asks.signalList()); }
        Object[] pairs = new Object[fields.size() * 2];
        int i = 0;
        for (Map.Entry<String, Object> entry : fields.entrySet()) { pairs[i++] = entry.getKey(); pairs[i++] = entry.getValue(); }
        host("turn_ended", pairs);
        double started = t != null ? t.started : savedTurn != null ? number(savedTurn.get("started"), updated) : updated;
        long seq = t != null ? t.seq : savedTurn != null && AcpJson.integer(savedTurn.get("seq")) != null ? AcpJson.integer(savedTurn.get("seq")) : 0;
        double ended = broker.now();
        lastTurn = AcpJson.object("seq", AcpJson.num(seq), "stop_reason", stopReason, "started", AcpJson.num(started), "ended", AcpJson.num(ended),
            "seconds", AcpJson.num(Math.round((ended - started) * 10) / 10.0), "usage", null, "error", errorInfo);
        if (asks != null) { lastTurn.put("asks", asks.asks); lastTurn.put("asks_signals", asks.signalList()); } // only a classified turn has the keys
    }

    // --- frames from the adapter ----------------------------------------------------------------------------------------------------

    /** One line from the adapter's stdout. Lock held. */
    private void handleLine(Conn conn, String text) {
        conn.lines++;
        if (text.trim().isEmpty()) return;
        Object parsed;
        try {
            parsed = AcpJson.parse(text);
        } catch (IllegalArgumentException notJson) {
            noise(conn, "a line of the agent's output is not JSON");
            return;
        }
        Map<String, Object> frame = AcpJson.map(parsed);
        if (frame == null) { noise(conn, "a line of the agent's output is not a JSON object"); return; }
        conn.badRun = 0;
        lastOutputMillis = broker.nowMillis();
        String method = AcpJson.str(frame, "method");
        Object id = frame.get("id");
        boolean hasId = frame.containsKey("id") && id != null;
        if (method != null && hasId) onAgentRequest(conn, frame, method, id);
        else if (method != null) onNotification(conn, frame, method);
        else if (hasId && (frame.containsKey("result") || frame.containsKey("error"))) onResponse(conn, frame, id);
        else protocolErrorEvent(conn, "a frame that is not a JSON-RPC request, notification or response");
    }

    private void protocolErrorEvent(Conn conn, String what) {
        if (conn.lastProtocolErrorLine < 0 || conn.lines - conn.lastProtocolErrorLine >= 100) {
            conn.lastProtocolErrorLine = conn.lines;
            host("protocol_error", "detail", what);
        }
    }

    private void reject(Conn conn, Object id, int code, String message) {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("jsonrpc", "2.0"); out.put("id", id);
        out.put("error", AcpJson.object("code", AcpJson.num(code), "message", message));
        conn.send(out);
    }

    private void onAgentRequest(Conn conn, Map<String, Object> frame, String method, Object id) {
        boolean permission = method.equals("session/request_permission"), elicitation = method.equals("elicitation/create");
        if (!permission && !elicitation) { reject(conn, id, ERR_METHOD, "method not found: " + method); return; }
        Map<String, Object> requestParams = AcpJson.map(frame, "params");
        if (requestParams == null) { reject(conn, id, ERR_METHOD, "method not supported by this client"); return; }
        // As agentd: only a mode the session advertised is taken (an unnegotiated or unknown mode is refused to the adapter, nothing is asked).
        if (elicitation) {
            String refusal = elicitationRefusal(requestParams);
            if (refusal != null) { reject(conn, id, ERR_INVALID_PARAMS, refusal); return; }
        }
        Turn running = turn();
        boolean nativeRequest = running == null && !conn.discard && conn == rcOwner && nativeActive(); // asked in a turn the Claude app started: held for that app (docs/ACP.md 6.10)
        if (!nativeRequest && (running == null || !running.sent || conn.discard)) {
            // A request outside a turn has nobody to ask; the spec's cancelled outcome ends it.
            Map<String, Object> result = permission ? AcpJson.object("outcome", AcpJson.object("outcome", "cancelled")) : AcpJson.object("action", "cancel");
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            out.put("jsonrpc", "2.0"); out.put("id", id); out.put("result", result);
            conn.send(out);
            protocolErrorEvent(conn, method + " outside a turn was answered cancelled");
            return;
        }
        if (life.count(Kind.PENDING) >= broker.cfg.maxPending) {
            protocolViolation(conn, "more than " + broker.cfg.maxPending + " requests pending");
            return;
        }
        Pending p = new Pending();
        p.id = "a" + (nextRequest++);
        p.kind = permission ? "permission" : "elicitation";
        p.method = method;
        p.nativeOrigin = nativeRequest;
        p.adapterId = id;
        p.since = broker.now();
        p.expires = p.since + broker.cfg.pendingTtlMillis / 1000.0;
        Map<String, Object> params = AcpJson.map(frame, "params");
        List<Object> options = params == null ? null : AcpJson.list(params.get("options"));
        if (permission && options != null) for (Object option : options) {
            String optionId = AcpJson.str(AcpJson.map(option), "optionId");
            if (optionId != null) p.options.add(optionId);
        }
        boolean[] cut = new boolean[1];
        Map<String, Object> msg = cleaned(frame, cut);
        msg.put("id", p.id);
        if (nativeRequest) tag(msg, "phoneagent/handed_off", Boolean.TRUE);
        if (cut[0]) tag(msg, "phoneagent/truncated", Boolean.TRUE);
        p.frame = msg;
        if (life.openPending(conn, p.id, p) == null) return; // the adapter is no longer live
        long seq = emit("request", "msg", msg);
        if (cut[0]) host("truncated", "seq", AcpJson.num(seq));
        if (!nativeRequest) setState("requires_action"); // a request held for the Claude app is not the phone's to answer: the state stays running, the board does not say "needs you"
        save();
    }

    /** Why an elicitation/create is refused to the adapter, or null when it is taken: a mode the session did not advertise, an unknown mode, or a URL request without a url and an id. */
    private String elicitationRefusal(Map<String, Object> requestParams) {
        String mode = AcpJson.str(requestParams, "mode");
        if ("form".equals(mode)) return elicitationForm ? null : "form elicitation is not supported";
        if ("url".equals(mode)) {
            if (!elicitationUrl) return "url elicitation is not supported";
            String url = AcpJson.str(requestParams, "url"), elicitationId = AcpJson.str(requestParams, "elicitationId");
            return url == null || url.isEmpty() || elicitationId == null || elicitationId.isEmpty() ? "url elicitation needs a url and an elicitationId" : null;
        }
        return "only form and url elicitation are supported";
    }

    private void onNotification(Conn conn, Map<String, Object> frame, String method) {
        if (conn.discard) return; // the replay of a session/load: the broker's own log is the display source
        if (method.equals("elicitation/complete")) { // the adapter's word that an out-of-band step finished; the request itself was answered or still pends
            host("elicitation_complete", "elicitation_id", AcpJson.str(AcpJson.map(frame, "params"), "elicitationId"));
            return;
        }
        if (method.equals("$/cancel_request")) { // the adapter withdraws a request it made (the Claude app answered it first): the held question goes with it
            Map<String, Object> asked = AcpJson.map(frame, "params");
            Object target = asked == null ? null : asked.get("requestId");
            boolean withdrawn = false;
            for (Pending p : pendingList()) {
                if (!p.nativeOrigin || target == null || !AcpJson.write(p.adapterId).equals(AcpJson.write(target))) continue;
                life.takePending(p.id);
                host("request_resolved", "request_id", p.id, "by", "agent", "outcome", "withdrawn");
                withdrawn = true;
            }
            if (withdrawn) { save(); return; }
        }
        Map<String, Object> params = AcpJson.map(frame, "params");
        if (method.equals("session/update") && params != null) {
            String sid = AcpJson.str(params, "sessionId");
            if (sid != null && sid.equals(conn.abandonedSession)) return; // the late replay of a load that was given up
            if (acpSessionId != null && sid != null && !sid.equals(acpSessionId)) { protocolErrorEvent(conn, "an update for another session"); return; }
        }
        String updateKind = null;
        Map<String, Object> updateBody = null;
        if (method.equals("session/update") && params != null) {
            updateBody = AcpJson.map(params, "update");
            updateKind = updateBody == null ? null : AcpJson.str(updateBody, "sessionUpdate");
        }
        if (rcOp != null && rcOp.conn == conn && "agent_message_chunk".equals(updateKind)) { rcOp.take(updateBody); return; } // the adapter's answer to /remote-control: read, never logged (it carries the session link)
        boolean[] cut = new boolean[1];
        Map<String, Object> msg = cleaned(frame, cut);
        if ("agent_message_chunk".equals(updateKind) || "agent_thought_chunk".equals(updateKind) || "user_message_chunk".equals(updateKind) || "tool_call".equals(updateKind) || "tool_call_update".equals(updateKind)) stitchLinks(frame, msg, updateKind);
        AcpOutputImages.spill(frame, msg, dir.toPath());
        long seq = log.nextSeq();
        if (method.equals("session/update")) tag(msg, "phoneagent/seq", AcpJson.num(seq));
        if (cut[0]) tag(msg, "phoneagent/truncated", Boolean.TRUE);
        if ("user_message_chunk".equals(updateKind) && conn == rcOwner && !conn.discard && rcEngaged() && rcOp == null) tag(msg, "phoneagent/native_user", Boolean.TRUE); // typed in the Claude app, also while a turn of the phone's runs (it waits behind it): the phone shows it as that app's message (docs/ACP.md 6.10)
        Map<String, Object> update = method.equals("session/update") ? AcpJson.map(AcpJson.map(msg, "params"), "update") : null;
        emit("update", "msg", msg);
        if (cut[0]) host("truncated", "seq", AcpJson.num(seq));
        if (update != null && applyUpdate(update)) save(); // a setting or title learned from the adapter is kept at once: a restart must not revive on older ones
        if (update != null) noteTurnText(update);
        if (update != null && "usage_update".equals(AcpJson.str(update, "sessionUpdate"))) { // the context grew in this turn: the provider answered
            Long used = AcpJson.integer(update.get("used"));
            if (used != null) { if (used > usedAtStart) modelUsed = true; lastUsed = used; }
        }
        if (updateKind != null) {
            if ("available_commands_update".equals(updateKind) && conn == rcOwner) { rcOffered = AcpNative.offers(updateBody); notifyAll(); }
            noteNativeActivity(conn, updateKind, updateBody);
        }
    }

    /** The redacted update feeds the text of the turn's newest message (what the asks classifier reads at its end). */
    private void noteTurnText(Map<String, Object> update) {
        String kind = AcpJson.str(update, "sessionUpdate");
        String chunk = null;
        if ("agent_message_chunk".equals(kind)) {
            Map<String, Object> content = AcpJson.map(update, "content");
            if (content != null && "text".equals(AcpJson.str(content, "type"))) chunk = AcpJson.str(content, "text");
        }
        turnText.note(kind, chunk);
    }

    /** What an update changes in the snapshot (the log gets every update unchanged either way). True if a saved setting or the title changed. */
    private boolean applyUpdate(Map<String, Object> update) {
        String kind = AcpJson.str(update, "sessionUpdate");
        if (kind == null) return false;
        boolean changed = false;
        switch (kind) {
            case "current_mode_update": {
                String mode = AcpJson.str(update, "currentModeId") != null ? AcpJson.str(update, "currentModeId") : AcpJson.str(update, "modeId");
                if (modes != null && mode != null) { modes.put("currentModeId", mode); syncModeOption(mode); modesFresh = true; changed = true; } // the adapter's own word
                break;
            }
            case "config_option_update": {
                List<Object> options = AcpJson.list(update.get("configOptions"));
                if (options != null) {
                    configOptions = options;
                    for (Object option : options) { String id = AcpJson.str(AcpJson.map(option), "id"); if (id != null) optionsReportedByUpdate.add(id); }
                    changed = true;
                }
                break;
            }
            case "session_info_update": {
                String name = AcpJson.str(update, "title");
                if (name != null && !name.isEmpty() && !titleByUser) { // never over the user's own title
                    name = AcpFrames.cleanTitle(name);
                    if (!name.equals(title)) { title = name; host("title", "title", name); changed = true; }
                }
                break;
            }
            case "tool_call":
            case "tool_call_update": {
                String callId = AcpJson.str(update, "toolCallId");
                if (callId == null) break;
                Map<String, Object> known = toolCalls.get(callId);
                if (known == null) {
                    known = new LinkedHashMap<String, Object>();
                    toolCalls.put(callId, known);
                    while (toolCalls.size() > 500) { Iterator<String> eldest = toolCalls.keySet().iterator(); eldest.next(); eldest.remove(); }
                }
                for (Map.Entry<String, Object> field : update.entrySet()) {
                    if (field.getKey().equals("sessionUpdate") || field.getKey().equals("_meta")) continue;
                    known.put(field.getKey(), AcpJson.copy(field.getValue()));
                }
                break;
            }
            default:
        }
        return changed;
    }

    private void onResponse(Conn conn, Map<String, Object> frame, Object id) {
        Long number = AcpJson.integer(id);
        Waiter waiter = number == null ? null : conn.waiters.get(number);
        if (waiter != null) {
            waiter.frame = frame; waiter.done = true;
            notifyAll();
            return;
        }
        if (number != null && conn.abandoned.remove(number)) return; // the late answer of a call the start gave up on (docs/ACP.md 9.3)
        Open open = number == null ? null : life.takeForwarded(conn, number);
        if (open == null) { protocolErrorEvent(conn, "a response to a request that was not made"); return; }
        Map<String, Object> result = AcpJson.map(frame.get("result")), error = AcpJson.map(frame.get("error"));
        if (error == null && result == null) result = new LinkedHashMap<String, Object>();
        boolean[] cut = new boolean[1];
        Map<String, Object> cleanError = error == null ? null : AcpJson.map(AcpFrames.clean(error, "error", cut));
        Map<String, Object> cleanResult = result == null ? null : AcpJson.map(AcpFrames.clean(result, "result", cut));
        long seq = response(open.key, cleanResult, cleanError);
        if (open.kind == Kind.PROMPT) {
            finishPrompt((Turn) open.data, result, error);
            return;
        }
        Forwarded f = (Forwarded) open.data;
        if (result != null && f.method.equals("session/set_mode") && modes != null && f.extra instanceof String) {
            modes.put("currentModeId", f.extra);
            syncModeOption(f.extra);
            parkedMode = null; // the adapter itself took a mode: nothing chosen while parked is pending any more
            desiredConfig.put("mode", f.extra);
        } else if (result != null && f.method.equals("session/set_config_option")) {
            List<Object> options = AcpJson.list(cleanResult.get("configOptions"));
            if (options != null) configOptions = options;
            Map<String, Object> what = AcpJson.map(f.extra);
            if (what != null && AcpJson.str(what, "configId") != null) {
                desiredConfig.put(AcpJson.str(what, "configId"), what.get("value"));
                parkedConfig.remove(AcpJson.str(what, "configId")); parkedConfirmed.remove(AcpJson.str(what, "configId"));
                if ("model".equals(what.get("configId"))) unrestored.remove("model"); // the phone chose a model: that is the one now
                Map<String, Object> reported = options == null ? null : optionNamed("mode");
                if ("mode".equals(what.get("configId")) && modes != null && what.get("value") instanceof String // the generic picker set the mode as an option:
                        && reported != null && sameValue(reported.get("currentValue"), what.get("value"))) { // only what the adapter reports it now has counts
                    modes.put("currentModeId", what.get("value"));
                    parkedMode = null;
                }
            }
        }
        save();
    }

    /** The adapter answered the prompt t (the open request is taken already: this is its one end). Lock held. */
    private void finishPrompt(Turn t, Map<String, Object> result, Map<String, Object> error) {
        String stop = result != null && AcpJson.str(result, "stopReason") != null ? AcpJson.str(result, "stopReason") : error != null ? "error" : "end_turn";
        Map<String, Object> errorInfo = null;
        if (error != null) {
            Object code = error.get("code");
            errorInfo = AcpJson.object("code", code, "message", AcpFrames.cleanText(String.valueOf(error.get("message")), new boolean[1]));
        }
        for (Open open : life.takePendings()) host("request_lost", "request_id", ((Pending) open.data).id);
        boolean stopping = cancelSent || cancelReason != null || forcedPark != null; // the phone or the host is stopping this turn: nothing behind it goes on
        String closing = forcedPark;
        finishTurnRecord(t.requestId, null, stop, errorInfo, t);
        epochTurns++; lastTurnEndMillis = broker.nowMillis();
        boolean behindNative = nativeQueued; // a message typed in the Claude app was waiting behind this turn
        nativeQueued = false;
        // The agent used its sign-in (#110; Antigravity can be confirmed no other way): a normal end AND evidence the provider answered, tokens in
        // the prompt answer (agy) or a usage update with tokens during the turn (the others). A local command (Vibe's /help) has neither (review of #147).
        boolean said = result != null && "end_turn".equals(AcpJson.str(result, "stopReason")); // the adapter's own word, not the fallback for a missing one
        if (error == null && said && (modelUsed || answerHasTokens(result))) broker.taskSucceeded(harness);
        modelUsed = false;
        if (result != null && lastTurn != null) {
            Map<String, Object> usage = AcpJson.map(result.get("usage"));
            if (usage != null) lastTurn.put("usage", AcpJson.copy(AcpFrames.clean(usage, "usage", new boolean[1])));
        }
        cancelDeadlineMillis = 0; cancelReason = null;
        Long code = error == null ? null : AcpJson.integer(error.get("code"));
        boolean auth = code != null && code == ERR_AUTH, promoted = false;
        if (behindNative && error == null && NORMAL_STOPS.contains(stop) && !stopping && rcEngaged() && !life.isShutdown() && !life.isDeleting() && !life.isDeleted()) {
            beginNative("queued_behind"); // it runs now, on the same adapter, and what the phone queued waits for it (startFromQueue)
            save();
            return;
        }
        if (!sendNext.isEmpty()) {
            Conn live = life.live();
            if (error == null && NORMAL_STOPS.contains(stop) && !stopping && live != null && live.ready && !life.isShutdown() && !life.isDeleting() && !life.isDeleted()) {
                promoteNext(live);
                promoted = true;
            } else if (stopping) dropQueue("closed".equals(closing) ? "closed" : "cancelled", null);
            else dropQueue("turn_ended", stop);
        }
        if (auth) {
            fail("auth_required", "sign in to " + harness + " first");
            return;
        }
        String park = forcedPark;
        forcedPark = null;
        if (park != null && life.live() != null) { parkLocked(park); return; }
        if (promoted) { save(); return; } // running to running: no idle, the gate stays
        setState("idle");
        save();
    }

    // --- Continue in Claude: the calls, the turns the Claude app starts, the one writer (docs/ACP.md 6.10) ------------------------------

    /** Lock held. The adapter is live, ready and quiet, so a /remote-control call may go: connect when the task wants it and the adapter offered the command, disconnect when the task no longer does. */
    private void maybeRemoteOp() {
        Conn live = life.live();
        Turn waitingTurn = turn();
        boolean unsentWaiting = rcUnsure && waitingTurn != null && !waitingTurn.sent && state.equals("queued"); // a prompt that waits must not go before the connection is known: the disconnect goes ahead of it
        if (!AcpAdapters.continuesNative(harness) || live == null || !live.ready || live != rcOwner || rcOp != null || nativeTurn || !(unsentWaiting || (waitingTurn == null && state.equals("idle"))) || deleteClaimed
            || life.count(Kind.PENDING) > 0 || acpSessionId == null || life.isDeleting() || life.isDeleted() || life.isShutdown() || broker.nowMillis() < rcRetryAfterMillis) return;
        if (rcUnsure) startRemoteOp(live, false); // a connect that never answered may have come up: ask the adapter to disconnect before anything else, so the phone's task is not left with a connection nobody knows
        else if (rcWanted && rcOffered && rcState.equals("idle")) startRemoteOp(live, true);
        else if (!rcWanted && rcState.equals("connected")) startRemoteOp(live, false);
    }

    /**
     * Lock held. Sends the adapter's own /remote-control (or "/remote-control off") as the one text block of a session/prompt, which the adapter answers without a model turn (docs/ACP.md 6.10).
     * Only after the adapter advertised the command (rcOffered): without that the words would be an ordinary prompt for the model. The call runs on its own thread; its answer is read in
     * finishRemoteOp. A prompt that arrives meanwhile waits (pump) and goes out when the call has ended.
     */
    private void startRemoteOp(Conn live, boolean connect) {
        final RcOp op = new RcOp(live, connect, acpSessionId);
        rcOp = op;
        if (connect) { rcState = "connecting"; rcReason = null; nativeUsed = true; } // from the first call the Claude app may write to this task: saved before the call goes, so not even a crash makes it an empty one
        host("remote_control", "state", connect ? "connecting" : "turning_off");
        if (connect) { life.setBusy(true); save(); } // the device is wanted before the call goes (runRemoteOp takes it)
        broker.runFallback("acp-rc-" + id, new Runnable() { @Override public void run() { runRemoteOp(op); } });
    }

    private void runRemoteOp(RcOp op) {
        Waiter waiter = null;
        String failure = null;
        try {
            if (op.connect) { // the device (power) first: no connection is offered to the Claude app unless the adapter holds it
                if (!broker.ensureGate(life)) throw new StartFailure("device_busy", "the device could not be held for the connection (or the number of tasks was lowered)"); // the check and the grant are one step throw new StartFailure("device_busy", "the device could not be held for the connection");
            }
            List<Object> blocks = new ArrayList<Object>();
            blocks.add(AcpJson.object("type", "text", "text", op.connect ? "/" + AcpNative.COMMAND : "/" + AcpNative.COMMAND + " off"));
            waiter = exchange(op.conn, "session/prompt", AcpJson.object("sessionId", op.sessionId, "prompt", blocks), broker.nowMillis() + broker.cfg.remoteOpMillis, 0);
            if (waiter.failure != null) failure = waiter.failure;
        } catch (StartFailure failed) {
            failure = failed.getMessage();
        }
        synchronized (this) { finishRemoteOp(op, waiter, failure); life.setBusy(gateWanted()); }
        pump();
        broker.syncIfNeeded(life);
    }

    /** Lock held. Reads the adapter's answer to a /remote-control call: a state, a host event, never the words themselves (they hold the session link). */
    private void finishRemoteOp(RcOp op, Waiter waiter, String failure) {
        if (rcOp != op) return; // the adapter ended meanwhile: the reset did the rest
        rcOp = null;
        nativeEndedMillis = broker.nowMillis(); // a word of the adapter's answer that comes after its response is the call's tail, not a turn of the app (the settle time of noteNativeActivity)
        Conn live = life.live();
        if (live == null || live != op.conn || op.conn.ended || life.isDeleted()) { notifyAll(); return; }
        String reason = null;
        boolean ok = false, later = false;
        Map<String, Object> error = waiter == null || waiter.frame == null ? null : AcpJson.map(waiter.frame.get("error"));
        if (failure != null) reason = failure.contains("in time") ? "Claude Code did not answer in time" : "the agent stopped before it answered";
        else if (error != null) {
            String message = AcpNative.reason(String.valueOf(error.get("message")), "Claude Code refused it");
            if (message.contains("while Claude is working") || message.contains("already being changed")) later = true; else reason = message;
        } else {
            AcpNative.Outcome outcome = AcpNative.parse(op.connect, op.text.toString());
            ok = outcome.ok;
            reason = outcome.reason;
        }
        long now = broker.nowMillis();
        if (later) {
            rcRetryAfterMillis = now + RC_RETRY_MILLIS;
            if (op.connect) rcState = "idle";
            else if (rcUnsure) containUnconfirmed(false); // the cleanup call was refused for now: retried, unless a prompt of the phone's waits behind it
        } else if (op.connect) {
            if (ok) { rcState = "connected"; rcReason = null; rcUnsure = false; host("remote_control", "state", "connected"); }
            else {
                rcState = "failed"; rcReason = reason;
                rcUnsure = failure != null && failure.contains("in time"); // no answer in time: Claude Code may still connect, so Off asks it to disconnect instead of saying off
                host("remote_control", "state", "not_connected", "reason", reason);
            }
        } else if (ok) {
            rcState = rcWanted ? "failed" : "idle"; // an Off that cleans up after an unanswered connect leaves the task "Not connected" (its reason stays); a user's Off leaves it off
            if (!rcWanted) rcReason = null;
            rcUnsure = false;
            host("remote_control", "state", "off");
        } else {
            rcReason = reason; rcRetryAfterMillis = now + 3 * RC_RETRY_MILLIS; // still connected: said, tried again later
            host("remote_control", "state", "turning_off_failed", "reason", reason);
            if (rcUnsure) containUnconfirmed(true);
        }
        save();
        notifyAll();
    }

    /**
     * Lock held. The outcome of a connect that never answered could not be learned (the disconnect was refused or unanswered). The adapter then stays the only place the connection can be, so it is
     * contained, never shared: a prompt of the phone's that waits is settled with an error that says it was not sent (the phone sends it again to a clean adapter), and an idle task is parked
     * ({@code idleToo}; a refusal for now is retried instead). The connection dies with its process (docs/ACP.md 6.10).
     */
    private void containUnconfirmed(boolean idleToo) {
        Turn waiting = turn();
        if (waiting != null && !waiting.sent && state.equals("queued")) {
            host("remote_control", "state", "adapter_stopped", "reason", "unconfirmed");
            life.stop(Reason.fail("remote_control_unconfirmed", "Continue in Claude could not be confirmed off, so the agent was restarted and this message was not sent. Send it again."));
            setState("parked"); // nothing is queued now: no adapter is started for it, the next prompt revives a clean one
            parkedAt = broker.now(); hasParkedAt = true;
        } else if (idleToo && waiting == null && state.equals("idle")) {
            parkLocked("remote_control");
        }
    }

    /** After a call the adapter could not take yet: how long before the next. */
    private static final long RC_RETRY_MILLIS = 10_000;
    /** The updates that show work going on: what a turn the Claude app started looks like from here, and what a turn of the phone's is made of. */
    private static final Set<String> ACTIVITY = new HashSet<String>(java.util.Arrays.asList("user_message_chunk", "agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan"));

    /**
     * Lock held. An update from the adapter while Continue in Claude is connected. With no phone turn running, work going on is a turn the Claude app started (a message typed there, or
     * work Claude Code began by itself): the session is running, so it is neither idle nor parked, and the phone only watches (docs/ACP.md 6.10). A message typed there while the
     * phone's turn runs waits behind it. The end of such a turn is the result's usage update (the only one that carries a cost), else nativeWatch.
     */
    private void noteNativeActivity(Conn conn, String kind, Map<String, Object> update) {
        if (conn.discard || conn != rcOwner || !rcEngaged() || rcOp != null || update == null) return;
        if (nativeTurn) {
            if ("tool_call".equals(kind) || "tool_call_update".equals(kind)) trackNativeTool(update);
            if ("usage_update".equals(kind) && update.get("cost") != null) nativeResultSeen = true; // the result: the turn is over once nothing more follows it (nativeWatch), not at the cost alone
            else if (ACTIVITY.contains(kind) && !closesTool(kind, update)) nativeResultSeen = false; // more work after a result: the same turn goes on (the adapter emits the result before it closes the tools still open: closing one is not more work)
            return;
        }
        if (!ACTIVITY.contains(kind)) return;
        boolean human = "user_message_chunk".equals(kind);
        if (turn() != null) { if (human) nativeQueued = true; return; } // a phone turn runs: this is queued behind it in Claude Code, or part of the turn
        if (!human && broker.nowMillis() - Math.max(nativeEndedMillis, lastTurnEndMillis) < broker.cfg.remoteSettleMillis) return; // the trailing words of a turn that just ended (the phone's or the app's)
        beginNative(human ? "app_message" : "activity");
        if ("tool_call".equals(kind) || "tool_call_update".equals(kind)) trackNativeTool(update);
    }

    private static boolean closesTool(String kind, Map<String, Object> update) {
        if (!"tool_call_update".equals(kind)) return false;
        String status = AcpJson.str(update, "status");
        return "completed".equals(status) || "failed".equals(status);
    }

    private void trackNativeTool(Map<String, Object> update) {
        String callId = AcpJson.str(update, "toolCallId"), status = AcpJson.str(update, "status");
        if (callId == null) return;
        if ("completed".equals(status) || "failed".equals(status)) nativeTools.remove(callId);
        else if (nativeTools.size() < 64) nativeTools.add(callId);
    }

    /** Lock held. A turn the Claude app started begins: running, so never idle and never parked, the gate wanted; the phone's Send, steering, settings and answers are refused (handed_off). */
    private void beginNative(String how) {
        nativeTurn = true; nativeUsed = true; nativeCancelled = false; nativeStalled = false; nativeResultSeen = false; nativeStopBy = 0; cancelSent = false; nativeTools.clear();
        host("native_turn_started", "how", how);
        setState("running");
        save();
    }

    /** Lock held. The turn the Claude app started has ended: what it still asked is answered cancelled, and the session is the phone's again (idle, or the prompt it queued goes next). */
    private void endNative(String why) {
        if (!nativeTurn) return;
        nativeTurn = false; nativeCancelled = false; nativeStalled = false; nativeResultSeen = false; nativeStopBy = 0; nativeTools.clear(); nativeEndedMillis = broker.nowMillis();
        answerPendingCancelled();
        host("native_turn_ended", "why", why);
        if (turn() == null) {
            if (!sendNext.isEmpty()) startFromQueue();
            else setState("idle");
        }
        save();
    }

    /** Lock held. The first prompt the phone queued while the Claude app had the turn becomes the turn; the next tick's dispatcher sends it. */
    private void startFromQueue() {
        Queued q = sendNext.remove(0);
        Turn t = new Turn();
        t.seq = q.seq; t.started = broker.now(); t.requestId = q.requestId; t.params = q.params;
        life.openPrompt(t.requestId, t);
        error = null; hasParkedAt = false;
        setState("queued");
    }

    /** Lock held, once a tick while a turn of the Claude app runs: quiet long enough with no tool running and nothing asked, or silent for the stall time, ends it. */
    private void nativeWatch(long now) {
        boolean asked = life.count(Kind.PENDING) > 0;
        long silent = now - lastOutputMillis;
        if (nativeResultSeen && nativeTools.isEmpty() && silent >= broker.cfg.remoteSettleMillis) endNative("turn_result"); // the result, and nothing more after it (a question still held belongs to the turn that has ended: it is cancelled with it): a result with more work behind it, a background follow-up, is not the end
        else if (nativeCancelled) { // Stop or the stall sent session/cancel: only the turn's result says it is over; without it the adapter is stopped for good when the grace is out, never left to run on
            if (now >= nativeStopBy) forceNative();
        } else if (!asked && nativeTools.isEmpty() && silent >= broker.cfg.nativeQuietMillis) endNative("quiet");
        else if (!asked && silent >= broker.cfg.stallMillis) {
            host("stalled");
            cancelNative(now, true);
        }
    }

    /** Lock held. The one way a turn of the Claude app is asked to stop (the phone's Stop, the stall): one deadline, and only a result that comes after it ends the turn, never one seen before. */
    private void cancelNative(long now, boolean stalled) {
        sendCancel();
        nativeCancelled = true;
        nativeStalled = stalled;
        nativeResultSeen = false;
        nativeStopBy = now + broker.cfg.cancelGraceMillis;
    }

    /** Lock held. The turn of the Claude app did not stop when asked to: the adapter's whole process tree is stopped and confirmed (the lifecycle's stop, as for a turn of the phone's that ignores its cancel), and the task rests parked. */
    private void forceNative() {
        String why = nativeStalled ? "stalled" : "cancelled";
        host("cancel_forced");
        life.stop(nativeStalled ? Reason.STALL : Reason.CANCEL_FORCED); // what it asked is lost, what the phone queued is dropped (retired)
        host("parked", "why", why);
        setState("parked");
        parkedAt = broker.now(); hasParkedAt = true;
        save();
    }

    /** `_phoneagent/remote_control {enabled}` (docs/ACP.md 6.10): the task's setting. Turning it on after a failure tries again; the call itself goes when the session is quiet. */
    private Reply remoteSetting(String client, Map<String, Object> frame) {
        if (!AcpAdapters.continuesNative(harness)) return Reply.error(400, "unsupported", "this agent cannot continue in its own app");
        Map<String, Object> params = AcpJson.map(frame, "params");
        Object enabled = params == null ? null : params.get("enabled");
        if (!(enabled instanceof Boolean)) return Reply.error(400, "bad_request", "params.enabled must be true or false");
        long seq = clientEvent(client, frame);
        boolean want = (Boolean) enabled;
        if (want != rcWanted) host("remote_control", "wanted", want);
        rcWanted = want;
        if (want && rcState.equals("failed")) { rcState = "idle"; rcReason = null; }
        rcRetryAfterMillis = 0;
        maybeRemoteOp();
        save();
        return accepted(seq);
    }

    /** Lock held. The state of Continue in Claude as the snapshot shows it (docs/ACP.md 6.10). */
    private Map<String, Object> remoteJson() {
        Conn live = life.live();
        boolean mine = live != null && live == rcOwner;
        String state, reason = null;
        if (!rcWanted) { state = rcConnected() || rcStopping || (mine && (rcUnsure || rcOp != null)) ? "turning_off" : "off"; if (state.equals("turning_off")) reason = rcReason; } // not "off" while a call is in flight, an unconfirmed connection may be live, or the adapter's stop is not confirmed: only when the adapter has said so
        else if (rcConnected()) state = "connected";
        else if (rcOp != null && rcOp.connect) state = "connecting";
        else if (mine && rcState.equals("failed")) { state = "not_connected"; reason = rcReason; }
        else if (mine && !rcOffered && epochTurns > 0 && broker.nowMillis() - lastTurnEndMillis >= broker.cfg.remoteSettleMillis) state = "unavailable"; // the adapter never offered it, even after a turn
        else state = "waiting";
        return AcpJson.object("wanted", rcWanted, "state", state, "reason", reason, "writer", nativeActive() ? "claude" : "phone", "used", nativeUsed);
    }

    /** Lock held. */
    private boolean rcConnected() {
        Conn live = life.live();
        return rcState.equals("connected") && live != null && live.ready && live == rcOwner;
    }

    /**
     * Lock held. The Claude app may be writing in this task: the connection is up, or a connect that never answered may still come up. The turns of the app are recognised, and the
     * phone does not write, from the first call until the host knows the outcome (or the adapter is gone).
     */
    private boolean rcEngaged() {
        Conn live = life.live();
        return rcConnected() || (rcUnsure && live != null && live.ready && live == rcOwner);
    }

    /** Lock held. A turn the Claude app started runs on the live adapter. */
    private boolean nativeActive() { return nativeTurn && life.live() != null && life.live() == rcOwner; }

    /** Lock held. A session connected to the Claude app waits longer before it parks idle: the app can only continue what is live (docs/ACP.md 6.10). */
    private long idleParkMillis() { return rcConnected() ? Math.max(broker.cfg.idleParkMillis, broker.cfg.remoteIdleParkMillis) : broker.cfg.idleParkMillis; }

    /** Lock held. A new adapter: nothing of the old one's connection holds. */
    private void remoteReset() {
        rcState = "idle"; rcReason = null; rcOffered = false; rcOp = null; rcRetryAfterMillis = 0; epochTurns = 0; lastTurnEndMillis = 0; rcUnsure = false;
        nativeTurn = false; nativeQueued = false; nativeCancelled = false; nativeStalled = false; nativeResultSeen = false; nativeStopBy = 0; nativeEndedMillis = 0; nativeTools.clear();
        notifyAll();
    }

    /** Called by the starter before ready(): a task that wants Continue in Claude gives the adapter a moment to advertise its command, so the connection comes before the first turn. */
    private void awaitOffer(Conn target) {
        long until = System.nanoTime() + broker.cfg.remoteOfferWaitMillis * 1_000_000L;
        synchronized (this) {
            if (!rcWanted || !AcpAdapters.continuesNative(harness)) return;
            try {
                while (!rcOffered && life.accepts(target) && System.nanoTime() < until) wait(50);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    // --- start ---------------------------------------------------------------------------------------------------------------------

    /** Lock held. The session cannot go on: failed with an error the phone can show; the lifecycle's stop answers what is open (the prompt gets this error) and ends the adapter. */
    private void fail(String code, String message) {
        error = AcpJson.object("code", code, "message", message);
        cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
        life.stop(Reason.fail(code, message));
        setState("failed");
        save();
    }

    /** The handshake of the start, on the lifecycle's worker once the adapter is adopted: initialize, session/new or the revival, the config, then ready. */
    private void handshake(Conn started) {
        try {
            long deadline = broker.nowMillis() + broker.cfg.startTimeoutMillis;
            Map<String, Object> init = call(started, "initialize", initializeParams(elicitationForm, elicitationUrl, booleanOptions), deadline);
            Long version = AcpJson.integer(init.get("protocolVersion"));
            if (version == null || version != 1) throw new StartFailure("unsupported_protocol", "the adapter speaks ACP version " + init.get("protocolVersion") + ", the broker speaks 1");
            publishInitialize(started, init, version);
            life.markLoaded(); // the handshake is answered: the broker may admit the next start
            long initialized = System.nanoTime(); // the revival time of docs/ACP.md 9.3 starts here
            String modelFailure = setup(started, deadline, initialized);
            awaitOffer(started);
            ready(started, modelFailure);
        } catch (StartFailure failure) {
            failStart(started, failure.code, failure.getMessage());
        } catch (Throwable broken) {
            System.err.println("acp session " + id + " start: " + broken);
            failStart(started, "adapter_error", "the broker could not start the adapter");
        }
    }

    /** The client capabilities the broker advertises (docs/ACP.md 6.2): no fs, no terminal, forms, URL elicitation and boolean options as the session's features say. */
    static Map<String, Object> initializeParams(boolean elicitationForm, boolean elicitationUrl, boolean booleanOptions) {
        Map<String, Object> capabilities = new LinkedHashMap<String, Object>();
        capabilities.put("terminal", Boolean.FALSE);
        capabilities.put("auth", AcpJson.object("terminal", Boolean.FALSE));
        if (elicitationForm || elicitationUrl) {
            Map<String, Object> elicitation = new LinkedHashMap<String, Object>();
            if (elicitationForm) elicitation.put("form", new LinkedHashMap<String, Object>());
            if (elicitationUrl) elicitation.put("url", new LinkedHashMap<String, Object>());
            capabilities.put("elicitation", elicitation);
        }
        Map<String, Object> session = new LinkedHashMap<String, Object>();
        if (booleanOptions) session.put("configOptions", AcpJson.object("boolean", new LinkedHashMap<String, Object>()));
        session.put("notices", new LinkedHashMap<String, Object>());
        session.put("compaction", new LinkedHashMap<String, Object>());
        capabilities.put("session", session);
        return AcpJson.object("protocolVersion", AcpJson.num(1), "clientCapabilities", capabilities,
            "clientInfo", AcpJson.object("name", "phoneagent-broker", "version", AcpBroker.VERSION));
    }


    /** Sends a request to the adapter and waits for its result; throws StartFailure for an error answer, a timeout or an exit. */
    private Map<String, Object> call(Conn target, String method, Map<String, Object> params, long deadlineMillis) throws StartFailure { return call(target, method, params, deadlineMillis, 0); }

    /** boundNanos (System.nanoTime, 0: none) is a second, real-time bound inside deadlineMillis: a revival call's own (docs/ACP.md 9.3). */
    private Map<String, Object> call(Conn target, String method, Map<String, Object> params, long deadlineMillis, long boundNanos) throws StartFailure {
        Waiter waiter = exchange(target, method, params, deadlineMillis, boundNanos);
        broker.hooks.handshakeResult(target.epoch, method);
        synchronized (this) { life.accept(target); } // the answer is published only under the token that is still current
        if (waiter.failure != null) throw new StartFailure("adapter_exited", waiter.failure);
        Map<String, Object> error = AcpJson.map(waiter.frame.get("error"));
        if (error != null) {
            Long code = AcpJson.integer(error.get("code"));
            String message = AcpFrames.cleanText(String.valueOf(error.get("message")), new boolean[1]);
            if (code != null && code == ERR_AUTH) throw new StartFailure("auth_required", message);
            throw new StartFailure("adapter_error", AcpFrames.errorReason(method + " failed: ", error, "no message"));
        }
        Map<String, Object> result = AcpJson.map(waiter.frame.get("result"));
        return result == null ? new LinkedHashMap<String, Object>() : result;
    }

    /**
     * Sends a request to the adapter and waits for its answer: the Waiter holds the frame, or the failure when the adapter went away first. Throws StartFailure
     * when the adapter was already stopped or the time ran out: at deadlineMillis of the broker's clock (if not 0) or at deadlineNanos (System.nanoTime, if not 0), whichever comes first.
     */
    private Waiter exchange(Conn target, String method, Map<String, Object> params, long deadlineMillis, long deadlineNanos) throws StartFailure {
        Waiter waiter = new Waiter();
        long callId;
        synchronized (this) {
            if (!life.accepts(target) || target.ended) throw new StartFailure("adapter_exited", "the adapter stopped");
            callId = target.nextId++;
            target.waiters.put(callId, waiter);
            target.send(request(callId, method, params));
        }
        synchronized (this) {
            try {
                while (!waiter.done) {
                    long left = Long.MAX_VALUE;
                    if (deadlineMillis != 0) left = deadlineMillis - broker.nowMillis();
                    if (deadlineNanos != 0) left = Math.min(left, (deadlineNanos - System.nanoTime()) / 1_000_000L);
                    if (left <= 0) { target.abandoned.add(callId); throw new StartFailure("adapter_start_timeout", "the adapter did not answer " + method + " in time"); }
                    long wake = Math.min(left, 500);
                    wait(wake);
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new StartFailure("adapter_start_timeout", "interrupted");
            } finally {
                target.waiters.remove(callId);
            }
        }
        return waiter;
    }

    /** The pad directory as ACP additionalDirectories (a harness in AcpBroker.padHarnesses whose pad exists), else null. */
    List<Object> additionalDirectories() {
        if (!AcpBroker.padHarnesses.contains(harness) || !pad.isDirectory()) return null;
        List<Object> out = new ArrayList<Object>();
        out.add(pad.getAbsolutePath());
        return out;
    }

    /** The parameters every session/new, session/resume and session/load carries: cwd, no MCP servers, and the pad directory when there is one (a revival rebuilds the system prompt from what it is given, docs/ACP.md 6.9). */
    private Map<String, Object> sessionParams() {
        Map<String, Object> params = AcpJson.object("cwd", work.getAbsolutePath(), "mcpServers", new ArrayList<Object>());
        List<Object> extra = additionalDirectories();
        if (extra != null) params.put("additionalDirectories", extra);
        return params;
    }

    /** session/new, or the revival of section 9.3 when this session has had an adapter before. */
    private String setup(Conn target, long deadline, long initialized) throws StartFailure {
        String[] seen = new String[1];
        Map<String, Object> last = beginSetup(target, seen); // read before the adapter's answers replace modes and configOptions
        String known = seen[0];
        Map<String, Object> cwd = sessionParams();
        if (known == null) {
            newSession(target, deadline, null);
            return applyConfig(target, deadline, snapshotOf(createConfig), false); // a permission mode the phone asked for that does not take holds the first prompt back
        }
        Map<String, Object> caps;
        synchronized (this) { caps = agentCapabilities; }
        Map<String, Object> sessionCaps = AcpJson.map(caps, "sessionCapabilities");
        boolean canLoad = caps != null && AcpJson.isTrue(caps.get("loadSession")), canResume = sessionCaps != null && sessionCaps.get("resume") != null;
        // docs/ACP.md 9.3: resume (no replay), else load (the replay is discarded), else a new session; a failed call falls to the next. reviveFirst "load" is the old order.
        String[] order = "load".equals(broker.cfg.reviveFirst) ? new String[] {"load", "resume"} : new String[] {"resume", "load"};
        String how = null;
        double seconds = 0;
        // Each revival call has its own bound, reviveWait, inside the start budget; one that does not answer is a failed call like an error (docs/ACP.md 9.3). Only
        // auth_required, an adapter exit and the start budget itself end the start. why: revive_timeout if any call timed out, else revive_failed, else not_offered.
        String why = "not_offered";
        for (String method : order) {
            if (how != null || !(method.equals("load") ? canLoad : canResume)) continue;
            if (!"revive_timeout".equals(why)) why = "revive_failed";
            boolean replays = method.equals("load");
            if (replays) synchronized (this) { target.discard = true; }
            try {
                Map<String, Object> params = new LinkedHashMap<String, Object>(cwd);
                params.put("sessionId", known);
                Map<String, Object> result = call(target, "session/" + method, params, deadline, System.nanoTime() + broker.cfg.reviveWaitMillis * 1_000_000L);
                adopt(target, result);
                if (method.equals("load")) publishWorkspaceTrust(target, result, "load"); // a resume answer carries no _meta (Vibe 3.0.4)
                synchronized (this) { target.abandonedSession = null; } // the session was recovered (a timed-out call, then a successful one): its updates are the live ones now
                how = method;
                seconds = secondsSince(initialized);
            } catch (StartFailure failed) {
                if (failed.code.equals("auth_required") || failed.code.equals("adapter_exited")) throw failed;
                if (failed.code.equals("adapter_start_timeout")) {
                    if (broker.nowMillis() >= deadline) throw failed; // the start's own budget, not this call's
                    why = "revive_timeout";
                    if (method.equals("load")) synchronized (this) { target.abandonedSession = known; } // the replay of a load that was given up may still arrive (a resume has none)
                }
            } finally {
                if (replays) synchronized (this) { target.discard = false; }
            }
        }
        String modelFailure;
        if (how == null) {
            newSession(target, deadline, why);
            seconds = secondsSince(initialized);
            modelFailure = applyConfig(target, deadline, last, true); // a new session starts on the adapter's defaults: put back what the session had
            publishRevived(target, "new", seconds);
        } else {
            publishRevived(target, how, seconds);
            modelFailure = applyConfig(target, deadline, last, true); // after load or resume, before the waiting prompt goes out: only what differs (docs/ACP.md 9.3)
        }
        return modelFailure;
    }

    /** Seconds (two decimals) of real time since the end of initialize: the time the user waited for the old conversation (host event revived). */
    private static double secondsSince(long initialized) { return Math.round((System.nanoTime() - initialized) / 1e7) / 100.0; }

    /** Starter-side publications. Each one is made under the session's monitor and starts with the lifecycle's fence: a completion issued under a retired token changes nothing. */
    private void publishInitialize(Conn target, Map<String, Object> init, Long version) throws StartFailure {
        synchronized (this) {
            life.accept(target);
            protocolVersion = version;
            agentCapabilities = AcpJson.map(AcpFrames.clean(AcpJson.map(init, "agentCapabilities") == null ? new LinkedHashMap<String, Object>() : AcpJson.map(init, "agentCapabilities"), "agentCapabilities", new boolean[1]));
            List<Object> methods = AcpJson.list(init.get("authMethods"));
            authMethods = methods == null ? new ArrayList<Object>() : AcpJson.list(AcpFrames.clean(methods, "authMethods", new boolean[1]));
            Map<String, Object> info = AcpJson.map(init, "agentInfo");
            agentInfo = info == null ? null : AcpJson.map(AcpFrames.clean(info, "agentInfo", new boolean[1]));
            Map<String, Object> steer = AcpJson.map(AcpJson.map(init, "_meta"), "steering"); // docs/ACP.md 6.5: the adapter takes _session/steering
            steering = steer != null && AcpJson.isTrue(steer.get("supported"));
            broker.learned(harness, version, agentCapabilities, authMethods, agentInfo);
        }
    }

    /** Reads what the revival needs (the known session id; the remembered settings) and resets the reporting flag of this epoch. */
    private Map<String, Object> beginSetup(Conn target, String[] known) throws StartFailure {
        broker.hooks.setupStarting(target.epoch);
        synchronized (this) {
            life.accept(target);
            known[0] = acpSessionId;
            Map<String, Object> last = lastKnown();
            last.putAll(unrestored);
            last.putAll(parkedConfig);
            if (parkedMode != null) last.put("mode", parkedMode); // the user's newer choice wins over an import's older wish
            else if ("vibe".equals(harness) && desiredConfig.get("mode") != null && !unrestored.containsKey("mode")) last.put("mode", desiredConfig.get("mode")); // Vibe: the user's mode, set again, not the one the old adapter was left in
            optionsReported = false;
            optionsReportedByUpdate.clear();
            modesFresh = false;
            return last;
        }
    }

    private void publishRevived(Conn target, String how, double seconds) throws StartFailure {
        synchronized (this) { life.accept(target); host("revived", "how", how, "seconds", AcpJson.num(seconds)); }
    }

    /** resetWhy: null for a first session; else the session/new that replaces a conversation the adapter could not bring back, and why (revive_timeout, revive_failed, not_offered). */
    private void publishSession(Conn target, String sid, String resetWhy) throws StartFailure {
        synchronized (this) {
            life.accept(target);
            acpSessionId = sid;
            if (resetWhy != null) { contextReset = true; host("context_reset", "why", resetWhy); }
            modes = null; configOptions = null; modesFresh = false;
        }
    }

    /** host workspace_trust {status, method}: Vibe's verdict on the folder, _meta.workspace_trust.status of its session/new and session/load answers (docs/ACP.md 6.9). Nothing when the adapter sends none. */
    private void publishWorkspaceTrust(Conn target, Map<String, Object> result, String method) throws StartFailure {
        String status = AcpJson.str(AcpJson.map(AcpJson.map(result, "_meta"), "workspace_trust"), "status");
        if (!"trusted".equals(status) && !"session".equals(status) && !"untrusted".equals(status)) return; // a fixed vocabulary: an adapter's own string never becomes a host event
        synchronized (this) { life.accept(target); host("workspace_trust", "status", status, "method", method); }
    }

    private void publishSessionDone(Conn target, boolean reset) throws StartFailure {
        synchronized (this) {
            life.accept(target);
            if (!reset && modes != null && modes.get("currentModeId") != null) broker.learnedMode(harness, String.valueOf(modes.get("currentModeId")));
            save();
        }
    }

    /** Lock held. A mode chosen while parked: shown at once, set by the revival; the first wish remembers the mode the adapter confirmed, for a rollback. */
    private void wishMode(Object mode) {
        if (parkedMode == null) parkedModeFrom = modes.get("currentModeId");
        parkedMode = mode;
        modes.put("currentModeId", mode);
    }

    /** After a failed parked-mode set: the snapshot shows the adapter's own mode again, only under the current token (a retired adapter changes nothing). */
    private void rollbackMode(Conn target, Object from) throws StartFailure {
        synchronized (this) { life.accept(target); restoreConfirmedMode(from); }
    }

    /** Lock held. A parked mode wish that did not take: the published modes show the adapter's confirmed mode again and the clients are told. A pending wish (parkedMode) stays, so no prompt goes out. */
    private void restoreConfirmedMode(Object from) {
        if (modes == null || from == null || sameValue(modes.get("currentModeId"), from)) return;
        modes.put("currentModeId", from);
        Map<String, Object> update = AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", acpSessionId,
            "update", AcpJson.object("sessionUpdate", "current_mode_update", "currentModeId", from)));
        tag(update, "phoneagent/seq", AcpJson.num(log.nextSeq()));
        tag(update, "phoneagent/synthesized", Boolean.TRUE);
        emit("update", "msg", update);
    }

    private void publishConfigFailed(Conn target, String key, String why) throws StartFailure {
        synchronized (this) { life.accept(target); host("config_failed", "id", key, "error", why); restoreConfirmed(key); }
    }

    /**
     * Lock held. A parked wish the revival could not apply is not the option's value: while the adapter reported no options of its own (the snapshot still
     * holds the wish), put the last confirmed value back and tell the clients, so a refused value is never shown as current or skipped later as already set.
     */
    private void restoreConfirmed(String key) {
        Object confirmed = parkedConfirmed.get(key);
        Map<String, Object> option = optionNamed(key);
        if (!parkedConfirmed.containsKey(key) || option == null || optionsReported || optionsReportedByUpdate.contains(key) || !parkedConfig.containsKey(key) || !sameValue(option.get("currentValue"), parkedConfig.get(key))) return;
        option.put("currentValue", confirmed);
        Map<String, Object> update = AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", acpSessionId,
            "update", AcpJson.object("sessionUpdate", "config_option_update", "configOptions", AcpJson.copy(configOptions))));
        tag(update, "phoneagent/seq", AcpJson.num(log.nextSeq()));
        tag(update, "phoneagent/synthesized", Boolean.TRUE);
        emit("update", "msg", update);
    }

    private void publishUnrestored(Conn target, String modelFailure, Map<String, Object> wanted) throws StartFailure {
        synchronized (this) {
            life.accept(target);
            if (modelFailure != null) {
                unrestored.keySet().retainAll(java.util.Collections.singleton("model"));
                unrestored.put("model", wanted.get("model"));
                parkedConfig.keySet().retainAll(java.util.Collections.singleton("model"));
                parkedConfirmed.keySet().retainAll(parkedConfig.keySet());
            } else {
                unrestored.clear(); // an import's wanted settings (docs/ACP.md 6.7) are tried once; only the model is kept
                parkedConfig.clear(); parkedConfirmed.clear();
            }
        }
    }

    /** The result of a set_mode or set_config_option of the start: published (and judged for a restore) only under the current token. Returns why a model restore failed, or null. */
    private String publishConfigResult(Conn target, String method, Map<String, Object> params, Map<String, Object> result, boolean onlyDifferent, String key, Object value, Object from, boolean fatal) throws StartFailure {
        String modelFailure = null;
        synchronized (this) {
            life.accept(target);
            if (method.equals("session/set_mode")) { if (modes != null) modes.put("currentModeId", params.get("modeId")); syncModeOption(params.get("modeId")); if (sameValue(parkedMode, params.get("modeId"))) parkedMode = null; }
            else {
                List<Object> options = AcpJson.list(result.get("configOptions"));
                if (options != null) { configOptions = AcpJson.list(AcpFrames.clean(options, "configOptions", new boolean[1])); optionsReported = true; }
            }
            if (onlyDifferent) {
                // Restored only when the adapter reports the wanted value (set_mode has no report to read: its answer is the confirmation).
                Map<String, Object> after = optionNamed(key);
                boolean took = method.equals("session/set_mode") || (optionsReported && after != null && sameValue(after.get("currentValue"), value));
                String why = optionsReported ? "the adapter did not take the value" : "the adapter did not report its model";
                if (took) host("config_restored", "id", key, "from", from, "to", value);
                else {
                    host("config_failed", "id", key, "error", why);
                    restoreConfirmed(key);
                    if (fatal) modelFailure = why;
                }
            }
        }
        return modelFailure;
    }

    /**
     * Migrates a pre-3.2.9 Vibe session (vibe_mode_schema &lt; 2) to Vibe 3.2.9's policy IDs without dropping old wide tasks or broadening old edit-only grants:
     *   - legacy "sandboxed" (old bounded wide profile) -> "accept-edits" (new bounded wide override)
     *   - legacy "accept-edits" (old stock edit-only policy) -> "ask" (never silently broadened to shell/tool auto-approval)
     * Runs once on load; the caller sets vibeModeSchema = VIBE_MODE_SCHEMA_CURRENT and persists state.json immediately so a second restart never remaps again.
     */
    private void migrateLegacyVibeModes() {
        boolean migratedStockAcceptEdits = "accept-edits".equals(modes == null ? null : modes.get("currentModeId"));
        migrateModeEntry(createConfig, "mode");
        migrateModeEntry(desiredConfig, "mode");
        migrateModeEntry(unrestored, "mode");
        migrateModeEntry(parkedConfig, "mode");
        migrateModeEntry(parkedConfirmed, "mode");
        if (parkedMode != null) parkedMode = migrateLegacyVibeMode(parkedMode);
        if (parkedModeFrom != null) parkedModeFrom = migrateLegacyVibeMode(parkedModeFrom);
        if (modes != null) {
            if (modes.get("currentModeId") != null) modes.put("currentModeId", migrateLegacyVibeMode(modes.get("currentModeId")));
            List<Object> available = AcpJson.list(modes.get("availableModes"));
            if (available != null) modes.put("availableModes", migrateVibeModeChoices(available, "id"));
        }
        Map<String, Object> modeOption = optionNamed("mode");
        if (modeOption != null) {
            if (modeOption.get("currentValue") != null) modeOption.put("currentValue", migrateLegacyVibeMode(modeOption.get("currentValue")));
            List<Object> choices = AcpJson.list(modeOption.get("options"));
            if (choices != null) modeOption.put("options", migrateVibeModeChoices(choices, "value"));
        }
        if (migratedStockAcceptEdits && parkedMode == null && !unrestored.containsKey("mode") && desiredConfig.get("mode") == null) {
            desiredConfig.put("mode", "ask"); // force set_mode("ask") on revival because Vibe 3.2.9 defaults to the overridden wide accept-edits
        }
    }

    private static Object migrateLegacyVibeMode(Object value) {
        if ("sandboxed".equals(value)) return "accept-edits";
        if ("accept-edits".equals(value)) return "ask";
        return value;
    }

    private static void migrateModeEntry(Map<String, Object> map, String key) {
        if (map != null && map.get(key) != null) map.put(key, migrateLegacyVibeMode(map.get(key)));
    }

    private static List<Object> migrateVibeModeChoices(List<Object> choices, String idKey) {
        List<Object> out = new ArrayList<Object>();
        Set<String> seen = new HashSet<String>();
        boolean hasSandboxed = false;
        for (Object item : choices) {
            Map<String, Object> map = AcpJson.map(item);
            if (map != null && "sandboxed".equals(map.get(idKey))) { hasSandboxed = true; break; }
        }
        for (Object item : choices) {
            Map<String, Object> map = AcpJson.map(item);
            if (map == null) { out.add(item); continue; }
            Object rawId = map.get(idKey);
            if ("sandboxed".equals(rawId)) {
                Map<String, Object> replaced = AcpJson.map(AcpJson.copy(map));
                replaced.put(idKey, "accept-edits");
                replaced.put("name", "Work in this task");
                replaced.put("description", "Runs tools without asking; refuses anything outside the task folder");
                if (seen.add("accept-edits")) out.add(replaced);
            } else if ("accept-edits".equals(rawId) && hasSandboxed) {
                continue; // old stock edit-only policy was replaced by the sandboxed->accept-edits wide entry
            } else if (rawId instanceof String) {
                if ("accept-edits".equals(rawId)) {
                    Map<String, Object> replaced = AcpJson.map(AcpJson.copy(map));
                    replaced.put("name", "Work in this task");
                    replaced.put("description", "Runs tools without asking; refuses anything outside the task folder");
                    if (seen.add("accept-edits")) out.add(replaced);
                } else if (seen.add((String) rawId)) {
                    out.add(map);
                }
            } else {
                out.add(map);
            }
        }
        return out;
    }

    /** Test seam (tests/AcpLifecycleCheck): the state no snapshot shows (the reporting flag, the remembered settings), for the digest that proves a stale completion changed nothing. */
    synchronized String hiddenState() {
        return optionsReported + "|" + AcpJson.write(desiredConfig) + "|" + AcpJson.write(unrestored) + "|" + acpSessionId + "|" + contextReset + "|" + AcpJson.write(error) + "|" + nextRequest;
    }

    /** Test seam (tests/AcpLifecycleCheck): every kind of completion of an old token (starter-side under an old adapter record, the session's callbacks under an old operation), delivered with synthetic results. Each must be dropped by the fence. */
    void deliverStale(Conn old, AcpLifecycle.Op oldOp) {
        Map<String, Object> synthetic = AcpJson.object("sessionId", "stale", "modes", AcpJson.object("currentModeId", "stale", "availableModes", new ArrayList<Object>()), "configOptions", new ArrayList<Object>());
        Map<String, Object> wanted = AcpJson.object("model", "stale");
        try { publishInitialize(old, AcpJson.object("protocolVersion", AcpJson.num(1), "agentInfo", AcpJson.object("name", "stale")), 1L); } catch (StartFailure fenced) { }
        try { beginSetup(old, new String[1]); } catch (StartFailure fenced) { }
        try { adopt(old, synthetic); } catch (StartFailure fenced) { }
        try { publishSession(old, "stale", "revive_failed"); } catch (StartFailure fenced) { }
        try { publishSessionDone(old, true); } catch (StartFailure fenced) { }
        try { publishRevived(old, "load", 0.0); } catch (StartFailure fenced) { }
        try { publishConfigResult(old, "session/set_config_option", AcpJson.object("configId", "model"), synthetic, true, "model", "stale", "x", true); } catch (StartFailure fenced) { }
        try { publishConfigFailed(old, "model", "stale"); } catch (StartFailure fenced) { }
        try { publishUnrestored(old, "stale", wanted); } catch (StartFailure fenced) { }
        if (oldOp != null) {
            Callbacks callbacks = new Callbacks();
            callbacks.launchFailed(oldOp, new StartFailure("stale_failure", "a launch failure of an old operation"));
            callbacks.quarantined(oldOp);
            callbacks.contained(oldOp);
        }
    }

    /** modes and configOptions out of a session/new, load or resume result. Lock not held. */
    private void adopt(Conn target, Map<String, Object> result) throws StartFailure {
        synchronized (this) {
            life.accept(target);
            Map<String, Object> newModes = AcpJson.map(result, "modes");
            if (newModes != null) { modes = AcpJson.map(AcpFrames.clean(newModes, "modes", new boolean[1])); modesFresh = true; }
            List<Object> options = AcpJson.list(result.get("configOptions"));
            if (options != null) { configOptions = AcpJson.list(AcpFrames.clean(options, "configOptions", new boolean[1])); optionsReported = true; }
        }
    }

    private void newSession(Conn target, long deadline, String resetWhy) throws StartFailure {
        Map<String, Object> params = sessionParams();
        Map<String, Object> result = call(target, "session/new", params, deadline);
        String sid = AcpJson.str(result, "sessionId");
        if (sid == null || sid.isEmpty()) throw new StartFailure("adapter_error", "session/new answered without a sessionId");
        publishSession(target, sid, resetWhy);
        adopt(target, result);
        publishWorkspaceTrust(target, result, "new");
        publishSessionDone(target, resetWhy != null);
    }

    /**
     * Applies the session's configuration right after session/new: the create body's config at first, later the values the
     * phone set (only where the adapter's current value differs, after a load or resume). A refused option is a host
     * config_failed event, not a failure.
     */
    private synchronized Map<String, Object> snapshotOf(Map<String, Object> config) { return new LinkedHashMap<String, Object>(config); }

    private Map<String, Object> optionNamed(String key) {
        if (configOptions != null) for (Object option : configOptions) {
            Map<String, Object> found = AcpJson.map(option);
            if (found != null && key.equals(found.get("id"))) return found;
        }
        return null;
    }

    /** The first of the wanted values that the select option lists (flat or in groups), or null (also for no such option). */
    private static Object firstOffered(Map<String, Object> option, List<Object> wanted) {
        if (option == null) return null;
        for (Object value : wanted) {
            List<Object> entries = AcpJson.list(option.get("options"));
            if (entries != null) for (Object entry : entries) {
                Map<String, Object> item = AcpJson.map(entry);
                if (item == null) continue;
                List<Object> inner = AcpJson.list(item.get("options")); // a group of options
                if (inner == null) { if (sameValue(item.get("value"), value)) return value; continue; }
                for (Object member : inner) { Map<String, Object> m = AcpJson.map(member); if (m != null && sameValue(m.get("value"), value)) return value; }
            }
        }
        return null;
    }

    /** Lock held. A confirmed set_mode also moves a "mode" option (Vibe lists both; its option update comes in a separate message), so a revival never restores the older value. */
    private void syncModeOption(Object modeId) {
        Map<String, Object> option = optionNamed("mode");
        if (option != null && modeId != null) option.put("currentValue", modeId);
    }

    /**
     * The last known value of every config option and of the mode, from the snapshot (it follows set_* answers, the agent's own
     * updates and the create body): what a revived adapter has to be put back to. The mode is keyed "mode" unless an option has that id.
     */
    private Map<String, Object> lastKnown() {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        if (configOptions != null) for (Object option : configOptions) {
            Map<String, Object> entry = AcpJson.map(option);
            if (entry != null && entry.get("id") instanceof String && entry.get("currentValue") != null) out.put((String) entry.get("id"), entry.get("currentValue"));
        }
        if (modes != null && modes.get("currentModeId") != null && !out.containsKey("mode")) out.put("mode", modes.get("currentModeId"));
        return out;
    }

    /**
     * Returns why the model could not be restored, or null. Only a revival (onlyDifferent) can fail it: then the model is the one option
     * the prompt must not run without (D11: an adapter's own default can be another provider's), so ready() does not send the waiting prompt.
     * The reasons are the words agentd uses. Every other option that cannot be set is a config_failed event and nothing more.
     */
    private String applyConfig(Conn target, long deadline, Map<String, Object> wanted, boolean onlyDifferent) throws StartFailure {
        if (wanted.isEmpty()) return null;
        String modelFailure = null;
        // In the order of the adapter's configOptions; what it does not list (the "mode" fallback, unknown keys) after them.
        List<String> order = new ArrayList<String>();
        synchronized (this) {
            if (configOptions != null) for (Object option : configOptions) {
                Object optionId = AcpJson.map(option) == null ? null : AcpJson.map(option).get("id");
                if (optionId instanceof String && wanted.containsKey(optionId)) order.add((String) optionId);
            }
        }
        for (String key : wanted.keySet()) if (!order.contains(key)) order.add(key);
        boolean modeMust; // a mode the user chose while the session was parked: it must be set (never skipped as "the same"), or the prompt is not sent
        synchronized (this) { modeMust = onlyDifferent && parkedMode != null; }
        for (String key : order) {
            Object value = wanted.get(key);
            // Mistral Vibe's mode is a permission promise (D71): a new task's mode, a confirmed one on revival and a parked one must all be in force, or no prompt goes out.
            boolean importOnly; // an import's wished mode (docs/ACP.md 6.7) is tried once and stays a config_failed if it does not take
            synchronized (this) { importOnly = unrestored.containsKey("mode") && parkedMode == null; }
            boolean fatal = (onlyDifferent && key.equals("model")) || (key.equals("mode") && (modeMust || ("vibe".equals(harness) && !importOnly))); // "vibe": the host's harness id (AcpVibeMode.HARNESS is client-side)
            boolean vibeStrict = key.equals("mode") && "vibe".equals(harness) && !importOnly;
            Map<String, Object> params = new LinkedHashMap<String, Object>();
            String method = null;
            Object from = null; // what the revived adapter came back with, for config_restored
            synchronized (this) {
                life.accept(target);
                Map<String, Object> option = optionNamed(key);
                if (value instanceof List) { // a recommendation that is an ordered list (docs/ACP.md section 4): the first value this session's own option list offers
                    value = firstOffered(option, AcpJson.list(value));
                    if (value == null) { // none offered: the adapter keeps its own default, as for a value it refuses
                        createConfig.remove(key); desiredConfig.remove(key);
                        host("config_failed", "id", key, "error", option == null ? "the agent has no such option" : "the agent offers none of the recommended values");
                        continue;
                    }
                    createConfig.put(key, value); desiredConfig.put(key, value); // what the session wants is the one value, never the list
                }
                dropImportedVibeMode(key, importOnly); // an import's wish is tried once and binds nothing later, taken or not
                if (vibeStrict && (modes == null || !modesFresh)) {
                    // Vibe's mode is checked against the list this adapter reported now, never the one remembered from the last adapter: a revival
                    // that does not report its modes cannot confirm the user's mode, so no prompt goes out (review of #147).
                    String why = "the agent did not report its modes";
                    host("config_failed", "id", key, "error", why);
                    if (parkedMode != null && parkedModeFrom != null) restoreConfirmedMode(parkedModeFrom); // the wish is not shown as the mode; it stays pending (parkedMode), which keeps the prompt out
                    restoreConfirmed(key);
                    modelFailure = MODE_FAILURE + why;
                    continue;
                }
                if (key.equals("mode") && modes != null && !offeredMode(value)) {
                    // An unlisted mode is never sent: Vibe answers set_mode for an id it does not list with an empty result and keeps its mode, which
                    // would read as a confirmation (review of #147). The snapshot keeps what the adapter has; a parked choice stays pending.
                    String why = "the agent does not offer this mode";
                    host("config_failed", "id", key, "error", why);
                    if (fatal) modelFailure = MODE_FAILURE + why;
                    continue;
                } else if (key.equals("mode") && modes != null) {
                    // The mode goes through session/set_mode even when the adapter also lists a "mode" option (Vibe 3.1.2 does): only set_mode
                    // moves the modes' currentModeId the phone shows and clears a parked choice (tablet, 21 November 2026: the bar said
                    // "Asks before some actions" after the create's mode was set through the option).
                    from = !modesFresh && parkedMode != null && parkedModeFrom != null ? parkedModeFrom : modes.get("currentModeId"); // a revival that never reported its modes still shows the wish: roll back to what the adapter confirmed
                    if (onlyDifferent && sameValue(from, value) && !modeMust) continue;
                    method = "session/set_mode";
                    params.put("sessionId", acpSessionId); params.put("modeId", value);
                } else if (option != null) {
                    from = option.get("currentValue");
                    boolean mustApply = (fatal && !optionsReported) || parkedConfig.containsKey(key);
                    if (onlyDifferent && sameValue(from, value) && !mustApply) continue; // the model is only "the same" if this adapter said so; a parked wish always applies
                    method = "session/set_config_option";
                    params.put("sessionId", acpSessionId); params.put("configId", key);
                    if (value instanceof Boolean) params.put("type", "boolean");
                    params.put("value", value);
                } else {
                    String why = fatal ? (optionsReported ? "the option is no longer offered" : "the adapter did not report its model") : "the agent has no such option";
                    host("config_failed", "id", key, "error", why);
                    if (fatal) modelFailure = key.equals("mode") ? MODE_FAILURE + why : why;
                    continue;
                }
            }
            try {
                Map<String, Object> result = call(target, method, params, deadline);
                String failedWhy = publishConfigResult(target, method, params, result, onlyDifferent, key, value, from, fatal);
                if (failedWhy != null) modelFailure = failedWhy;
            } catch (StartFailure failed) {
                if (failed.code.equals("adapter_exited") || failed.code.equals("adapter_start_timeout") || failed.code.equals("auth_required") || failed.code.equals("aborted")) throw failed;
                String why = fatal ? "the adapter refused it" : failed.getMessage();
                publishConfigFailed(target, key, why);
                if (fatal && key.equals("mode")) rollbackMode(target, from); // the snapshot shows what the adapter has, not the wish
                if (fatal) modelFailure = key.equals("mode") ? MODE_FAILURE + why : why;
            }
        }
        if (onlyDifferent) publishUnrestored(target, modelFailure, wanted);
        return modelFailure;
    }

    /** Lock held. An import's wished Vibe mode is not the user's choice: it leaves what the session wants, so it never holds a later prompt back (dispatchTurn). */
    private void dropImportedVibeMode(String key, boolean importOnly) {
        if (importOnly && key.equals("mode") && "vibe".equals(harness)) desiredConfig.remove("mode");
    }

    /**
     * Lock held. Why a prompt must not go to Mistral Vibe now, or null: the mode the user chose (desiredConfig, D71's permission promise) is not the one this
     * adapter reported it is in, or the adapter has not reported its modes since it started (review of #147: a refused or unconfirmed mode is never retried
     * into a prompt; the user switches the mode, or the next revival sets it).
     */
    private String vibeModeUnconfirmed() {
        if (!"vibe".equals(harness)) return null;
        Object want = desiredConfig.get("mode");
        if (want == null) return null;
        if (modes == null || !modesFresh) return "the agent did not report its modes";
        return sameValue(modes.get("currentModeId"), want) ? null : "the agent is not in that mode";
    }

    private static boolean sameValue(Object current, Object wanted) {
        return current == null ? wanted == null : current.equals(wanted) || String.valueOf(current).equals(String.valueOf(wanted));
    }

    /** The adapter is ready: idle, the waiting prompt goes out, or (the model could not be restored) the prompt is refused and nothing is sent. */
    private void ready(Conn target, String modelFailure) {
        synchronized (this) {
            if (life.isDeleted() || life.isDeleting() || !life.accepts(target)) return;
            if (target.ended) { failStart(target, "adapter_exited", "the adapter exited during start"); return; }
            target.ready = true;
            host("session_ready");
            Turn t = turn();
            boolean connectFirst = rcWanted && rcOffered && target == rcOwner && rcOp == null && !deleteClaimed && AcpAdapters.continuesNative(harness) && modelFailure == null; // the Claude app sees the first turn from its first word
            if (t != null && !t.sent && modelFailure != null) refuseTurn(modelFailure);
            else if (connectFirst) { setState(t != null && !t.sent ? "queued" : "idle"); startRemoteOp(target, true); } // the waiting prompt goes when the call has ended (pump)
            else if (t != null && !t.sent) dispatchTurn(target, false);
            else setState("idle");
            save();
        }
    }

    /**
     * Lock held. The session's model could not be put back, so the waiting prompt would run on the adapter's own default route: it is not
     * sent. The phone gets its one (synthesized) response, the turn ends with the stop reason of a host-ended turn, and the session is idle
     * with the adapter running, so the phone can choose a model and send again.
     */
    private void refuseTurn(String reason) {
        Turn t = takeTurn();
        if (t == null) return;
        boolean mode = reason.startsWith(MODE_FAILURE);
        String message = mode ? "the mode you chose could not be set: " + reason.substring(MODE_FAILURE.length()) : "the model could not be restored: " + reason;
        response(t.requestId, null, AcpJson.object("code", AcpJson.num(ERR_INTERNAL), "message", message,
            "data", AcpJson.object("synthesized", Boolean.TRUE, "stop_reason", "error", "config_failed", mode ? "mode" : "model")));
        finishTurnRecord(t.requestId, null, "error", AcpJson.object("code", "config_failed", "message", message), t);
        dropQueue("turn_ended", "error"); // the turn ended in error: what waited behind it is dropped
        setState("idle");
    }

    /** The handshake failed: the session fails with its code, unless it was stopped or retired meanwhile (a close, a delete, a newer epoch): then there is nothing to report. */
    private void failStart(Conn target, String code, String message) {
        broker.hooks.starterReport(target.epoch);
        synchronized (this) {
            if (!life.accepts(target) || !state.equals("starting")) return;
            fail(code, message);
        }
    }

    // --- what the lifecycle asks of the session -------------------------------------------------------------------------------

    /** Called by the lifecycle (docs/ACP.md 9.7) without its monitor; each method takes the session's. */
    private final class Callbacks implements AcpLifecycle.Owner {
        @Override public void beforeLaunch() { rotateAdapterLog(); }

        @Override public void adopted(Conn conn) {
            synchronized (AcpSession.this) {
                if (!life.accepts(conn)) return;
                remoteReset(); rcStopping = false; rcOwner = conn;
                // program and version only: no arguments and no environment, which can hold paths and tokens; enough to diagnose "which adapter ran"
                host("adapter_started", "epoch", AcpJson.num(conn.epoch), "pid_alive", conn.adapter.alive(), "program", conn.adapter.program(), "version", broker.launcher.version(harness));
                save();
                startThreads(conn);
            }
        }

        @Override public void handshake(Conn conn) { AcpSession.this.handshake(conn); }

        @Override public void answer(Open open, Reason reason) {
            synchronized (AcpSession.this) {
                switch (open.kind) {
                    case PENDING: host("request_lost", "request_id", ((Pending) open.data).id); break;
                    case SETTING: response(open.key, null, endedBeforeAnswer()); break;
                    default: endTurn((Turn) open.data, reason);
                }
            }
        }

        @Override public void retired(Conn conn, Reason reason) {
            synchronized (AcpSession.this) {
                failWaiters(conn, "the adapter stopped");
                if (conn != rcOwner) return;
                boolean app = nativeTurn, engaged = rcState.equals("connected") || rcUnsure || rcOp != null || nativeTurn; // by the state, not by live(): the lifecycle has left live already
                remoteReset();
                rcStopping = engaged; // the adapter has left live, but its process runs until the stop is confirmed (contained): Off is not "off" and nothing deletes the task as empty before then
                if (engaged) { nativeUsed = true; save(); } // the Claude app may have written to it while it left, and that is never seen: the task is never taken for an empty one
                if (app) { // a turn of the Claude app had no open request to answer: what the phone queued behind it is settled here, as for a turn of the phone's (docs/ACP.md 6.4)
                    host("native_turn_ended", "why", "adapter_stopped");
                    dropQueueFor(reason);
                }
            }
        }

        @Override public void launchFailed(AcpLifecycle.Op op, StartFailure failure) {
            synchronized (AcpSession.this) {
                // Only the failure of the epoch being published is settled (the lifecycle admits no replacement meanwhile); whatever was accepted since the
                // lifecycle went gone is open too and is answered here, under the monitor that accepts requests (R2-APP-03, APP-FIX-01).
                if (!life.accepts(op)) return;
                Reason reason = Reason.fail(failure.code, failure.getMessage());
                for (Open open : life.takeAll()) answer(open, reason);
                if (life.isDeleted() || life.isShutdown() || !(state.equals("starting") || state.equals("queued"))) return;
                error = AcpJson.object("code", failure.code, "message", failure.getMessage());
                cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
                setState("failed");
                save();
            }
        }

        @Override public void quarantined(AcpLifecycle.Op op) {
            synchronized (AcpSession.this) {
                if (!life.accepts(op) || life.isDeleted()) return;
                // Whatever is still open (a prompt accepted while the stop ran, or a launch that could not clear its record) is answered now: a quarantined session holds no request.
                Reason reason = Reason.fail("not_stopped", "the adapter could not be confirmed stopped");
                for (Open open : life.takeAll()) answer(open, reason);
                boolean first = !quarantinedError();
                error = AcpJson.object("code", "not_stopped", "message", "the adapter could not be confirmed stopped");
                if (first) host("uncontained", "epoch", AcpJson.num(op.epoch));
                cancelDeadlineMillis = 0; cancelReason = null; forcedPark = null;
                setState("failed");
                save();
            }
        }

        @Override public void contained(AcpLifecycle.Op op) {
            synchronized (AcpSession.this) {
                rcStopping = false; // the adapter's stop is confirmed: nothing of the connection can still be live
                if (!life.accepts(op) || life.isDeleted() || life.isShutdown() || !quarantinedError()) return;
                error = null;
                setState("parked");
                parkedAt = broker.now(); hasParkedAt = true;
                host("contained", "epoch", AcpJson.num(op.epoch));
                save();
            }
        }
    }

    /** What the phone's prompt is answered with when its adapter ends (the table of docs/ACP.md 9.7). Lock held; the turn was taken from the open requests. */
    private void endTurn(Turn t, Reason reason) {
        endTurnFor(t, reason);
        dropQueueFor(reason);
    }

    private void endTurnFor(Turn t, Reason reason) {
        switch (reason.name) {
            case "exit": endTurnByHost(t, "adapter_exited", reason.error, false); break;
            case "shutdown": { // the host stops: the turn ends as a restart would end it (docs/ACP.md 5.5), so last_turn does not depend on whether the stop or the crash came first
                response(t.requestId, null, AcpJson.object("code", AcpJson.num(ERR_INTERNAL), "message", "the host restarted during this turn",
                    "data", AcpJson.object("synthesized", Boolean.TRUE, "stop_reason", "host_restarted")));
                finishTurnRecord(t.requestId, null, "host_restarted", null, t);
                break;
            }
            case "stall": endTurnByHost(t, "adapter_stalled", AcpJson.object("code", reason.code, "message", reason.message), false); break;
            case "fail": {
                response(t.requestId, null, AcpJson.object("code", AcpJson.num(reason.code.equals("auth_required") ? ERR_AUTH : ERR_INTERNAL), "message", reason.message,
                    "data", AcpJson.object("synthesized", Boolean.TRUE, "code", reason.code)));
                finishTurnRecord(t.requestId, null, "error", AcpJson.object("code", reason.code, "message", reason.message), t);
                break;
            }
            default: endTurnByHost(t, "cancelled", null, true); // park, close, delete, shutdown, a forced cancel
        }
    }

}
