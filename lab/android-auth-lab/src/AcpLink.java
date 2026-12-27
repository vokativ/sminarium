package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The phone's calls to one backend's ACP routes (docs/ACP.md section 4), over a {@link Transport} that is the pinned-TLS
 * {@link PhoneLink} in the app (one request per connection, every call finds the device again) and a stub in the workstation tests.
 * The backend decides only the path prefix: {@code /v1} for the app, {@code /vm/v1} for Linux mode (section 12).
 *
 * What it does and does not own: it makes requests and turns the answers into maps and {@link Failure}s. The long-poll loop, its
 * reconnect backoff and the cursor belong to {@link AcpFollower}, which is the one reconnect owner of a session's stream; the connection
 * state of the link belongs to {@link PhoneLink}. Plain Java (the repo's {@link Json}, not org.json, so the workstation tests run it).
 */
final class AcpLink {
    static final int WAIT_MAX_SECONDS = 25;
    static final String APP = "app", VM = "vm";

    /** What the link needs from the connection: {@link Link} in the app. */
    interface Transport {
        PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException;

        int download(String path, OutputStream sink) throws IOException;
    }

    /** The device answered with an error status: {@code {"error": text, "code": code}} (docs/ACP.md section 11). */
    static class Failure extends IOException {
        private static final long serialVersionUID = 1L;
        final int status;
        final String code;
        final double retryAfter;
        final transient Map<String, Object> body;

        Failure(int status, String code, String message, double retryAfter, Map<String, Object> body) {
            super(message);
            this.status = status; this.code = code; this.retryAfter = retryAfter; this.body = body;
        }

        /** True for what a retry can cure: the host is busy, restarting or not reachable through the relay. */
        boolean transientFailure() { return status >= 500 && status != 501 || status == 429; }
    }

    /** 409 not_controller: another phone controls the session. {@link #controller} is {client, name, since} as the host gave it. */
    static final class NotController extends Failure {
        private static final long serialVersionUID = 1L;
        final transient Map<String, Object> controller;

        NotController(String message, Map<String, Object> controller, Map<String, Object> body) {
            super(409, "not_controller", message, 0, body);
            this.controller = controller;
        }
    }

    /** An answer to the events or transcript routes. */
    static final class Page {
        final long head, tail, epoch;
        final boolean gap, more;
        final String state;
        final double now; // the host's clock, 0 when the host did not say
        final List<Map<String, Object>> events;

        Page(Map<String, Object> body) {
            head = AcpValues.lng(body, "head", 0); tail = AcpValues.lng(body, "tail", 0); epoch = AcpValues.lng(body, "epoch", 0);
            gap = AcpValues.bool(body, "gap", false); more = AcpValues.bool(body, "more", false);
            state = AcpValues.str(body, "state");
            now = AcpValues.dbl(body, "now", 0);
            events = AcpValues.maps(body.get("events"));
        }
    }

    private static final SecureRandom RANDOM = new SecureRandom();
    private static final String URL_SAFE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-";

    final String backend;
    private final Transport transport;
    private final String prefix;
    private final String clientId;

    AcpLink(Transport transport, String backend, String clientId) {
        if (!clientId.matches("[A-Za-z0-9_-]{16,64}")) throw new IllegalArgumentException("a client id is 16 to 64 characters of A-Z, a-z, 0-9, _ and -");
        this.transport = transport;
        this.backend = backend;
        this.prefix = VM.equals(backend) ? "/vm/v1/acp" : "/v1/acp";
        this.clientId = clientId;
    }

    String clientId() { return clientId; }

    /** The phone is no longer paired with the device a call was meant for: nothing was sent, and no repeat can cure it. */
    static final class DestinationChanged extends IOException {
        private static final long serialVersionUID = 1L;

        DestinationChanged() { super("the phone is paired with another device now"); }
    }

    /**
     * The same calls, each one sent only while {@code destination} still holds (checked right before every request, a repeat after a failure
     * included, never once for a whole sequence): otherwise {@link DestinationChanged} and nothing goes out. The transport finds the pairing
     * anew for every call, so this is what keeps a request made for one device from being repeated to another one the phone was paired with
     * in the meantime.
     */
    AcpLink bound(final Fence destination) {
        final Transport inner = transport;
        return new AcpLink(new Transport() {
            @Override public PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
                if (!destination.holds()) throw new DestinationChanged();
                return inner.call(method, path, body, idempotencyKey);
            }

            @Override public int download(String path, OutputStream sink) throws IOException {
                if (!destination.holds()) throw new DestinationChanged();
                return inner.download(path, sink);
            }
        }, backend, clientId);
    }

    /** A random token of {@code length} URL-safe characters, for idempotency keys and JSON-RPC ids. */
    static String token(int length) {
        StringBuilder out = new StringBuilder(length);
        for (int i = 0; i < length; i++) out.append(URL_SAFE.charAt(RANDOM.nextInt(URL_SAFE.length())));
        return out.toString();
    }

    /** A new client id: made once by the app and kept (docs/ACP.md section 3). */
    static String newClientId() { return "c-" + token(30); }

    // --- the routes ----------------------------------------------------------------------------------------------------

    /**
     * Linux mode's sign-in check of one agent (docs/ACP.md "Sign-in check"): the device runs that agent's own status command and answers
     * {@code {harness, state: signed_in|signed_out|unknown, checked_at, how}}. Only on a user's tap; it takes seconds.
     */
    Map<String, Object> checkSignIn(String harness) throws IOException {
        return post("/signins/check", AcpValues.object("harness", harness), null);
    }

    Map<String, Object> harnesses(boolean refresh) throws IOException { return get("/harnesses" + (refresh ? "?refresh=1" : "")); }

    /**
     * The agent list without starting any adapter ({@code ?probe=0}: only capabilities already cached), for New task's chooser (issue #118, R2-22). A host
     * that does not know the key (an older app, agentd) refuses it with 400 or 404: then the ordinary list.
     */
    Map<String, Object> harnessesQuick() throws IOException {
        try {
            return get("/harnesses?probe=0");
        } catch (Failure refused) {
            if (refused.status == 400 || refused.status == 404) return harnesses(false);
            throw refused;
        }
    }

    /** The snapshot-lites of the sessions, newest first. */
    List<Map<String, Object>> sessions(int limit) throws IOException {
        return AcpValues.maps(get("/sessions?limit=" + limit).get("sessions"));
    }

    Map<String, Object> sessionsAnswer(int limit) throws IOException { return get("/sessions?limit=" + limit); }

    Map<String, Object> snapshot(String id) throws IOException { return get("/sessions/" + id); }

    /** One cursor long-poll. {@code wait} is clamped to {@link #WAIT_MAX_SECONDS}. */
    Page events(String id, long after, int wait, int limit) throws IOException {
        int w = Math.max(0, Math.min(wait, WAIT_MAX_SECONDS));
        return new Page(get("/sessions/" + id + "/events?after=" + after + (w > 0 ? "&wait=" + w : "") + (limit > 0 ? "&limit=" + limit : "")));
    }

    /** The compacted log, the newest page, or the page before {@code before} (0: the newest). */
    Page transcript(String id, long before, int limit) throws IOException {
        String query = (before > 0 ? "before=" + before : "") + (limit > 0 ? (before > 0 ? "&" : "") + "limit=" + limit : "");
        return new Page(get("/sessions/" + id + "/transcript" + (query.isEmpty() ? "" : "?" + query)));
    }

    /** Takes control of the session (latest wins) and returns its snapshot. */
    Map<String, Object> attach(String id, String name) throws IOException {
        Map<String, Object> body = AcpValues.object("client", clientId);
        if (name != null && !name.isEmpty()) body.put("name", name);
        return post("/sessions/" + id + "/attach", body, null);
    }

    /**
     * Deletes a session as this phone. Without {@code takeOver} the delete is tried as it is: the host refuses it with not_controller when
     * another phone controls the session, and the caller asks the user. With it (the user chose Take over) this phone attaches first.
     */
    Map<String, Object> deleteSession(String id, boolean keepHarnessCopy, boolean takeOver, String phoneName) throws IOException {
        if (takeOver) attach(id, phoneName);
        return delete(id, keepHarnessCopy);
    }

    /**
     * Creates a session. The same {@code key} and the same body again answer {@code {id, replayed: true}}, so a retry after a lost answer
     * makes no second session. Callers keep the key until they have the id. {@code files} (name to base64, null for none) is written into the
     * session's fresh work directory before the agent starts.
     */
    Map<String, Object> create(String harness, String title, Map<String, Object> config, Map<String, Object> features, Map<String, Object> files, String key) throws IOException {
        Map<String, Object> body = AcpValues.object("harness", harness);
        if (title != null && !title.isEmpty()) body.put("title", title);
        if (config != null && !config.isEmpty()) body.put("config", config);
        if (features != null && !features.isEmpty()) body.put("features", features);
        if (files != null && !files.isEmpty()) body.put("files", files);
        return post("/sessions", body, key);
    }

    /** Sends one JSON-RPC frame; the answer is {@code {accepted, seq[, replayed]}} and the JSON-RPC answer comes later as a response event. */
    Map<String, Object> rpc(String id, Map<String, Object> frame) throws IOException {
        return post("/sessions/" + id + "/rpc?client=" + clientId, frame, null);
    }

    /**
     * {@link #rpc} that repeats the same frame after a failure that may have landed (no answer, or 5xx), up to {@code attempts} tries with
     * {@code clock} pauses. The host keys requests by their JSON-RPC id, so a repeat is "replayed", never done twice; a notification
     * (cancel) repeated is harmless. Anything a retry cannot change (4xx) is thrown at once.
     */
    Map<String, Object> rpcRepeating(String id, Map<String, Object> frame, int attempts, PhoneLink.Clock clock) throws IOException {
        return rpcRepeating(id, frame, attempts, clock, null);
    }

    /** Says whether a repeat is still what the user asked for (checked before every repeat, never before the first try). */
    interface Fence {
        boolean holds();
    }

    Map<String, Object> rpcRepeating(String id, Map<String, Object> frame, int attempts, PhoneLink.Clock clock, Fence fence) throws IOException {
        IOException last = null;
        for (int i = 0; i < attempts; i++) {
            if (i > 0 && fence != null && !fence.holds()) throw last;
            try {
                return rpc(id, frame);
            } catch (PhoneLink.NotPairedException unpaired) {
                throw unpaired;
            } catch (DestinationChanged moved) {
                throw moved;
            } catch (Failure refused) {
                if (!refused.transientFailure()) throw refused;
                last = refused;
            } catch (IOException noAnswer) {
                last = noAnswer;
            }
            if (i + 1 < attempts) pause(clock, 1000L << Math.min(i, 3));
        }
        throw last;
    }

    private static Map<String, Object> promptFrame(String id, String rpcId, List<Object> blocks) {
        return request(rpcId, "session/prompt", AcpValues.object("sessionId", id, "prompt", blocks));
    }

    /** The size of the request body that {@link #prompt} sends for these blocks: the UTF-8 bytes of its JSON, which is what the limits count. */
    static long promptBytes(String id, String rpcId, List<Object> blocks) { return frameBytes(promptFrame(id, rpcId, blocks)); }

    private static long frameBytes(Map<String, Object> frame) { return Json.write(frame).getBytes(StandardCharsets.UTF_8).length; }

    /** The assembled prompt is larger than the device takes: nothing was sent. {@link #bytes} is what it would have been, {@link #limit} what the device takes. */
    static final class TooBig extends IOException {
        private static final long serialVersionUID = 1L;
        final long bytes, limit;

        TooBig(long bytes, long limit) { super("the message is " + bytes + " bytes, the device takes " + limit); this.bytes = bytes; this.limit = limit; }
    }

    /** The prompt with the largest body the phone sends at all ({@link PhoneLink#MAX_REQUEST}): the first message of a new task, a queued one. */
    Map<String, Object> prompt(String id, String rpcId, List<Object> blocks, PhoneLink.Clock clock) throws IOException {
        return prompt(id, rpcId, blocks, clock, PhoneLink.MAX_REQUEST);
    }

    /**
     * Sends the prompt, unless its body (measured as {@link #promptBytes}, the bytes that would go out) is larger than {@code bodyLimit}: then
     * {@link TooBig} and not one request is made, so a message the device would refuse is never uploaded to be refused.
     */
    Map<String, Object> prompt(String id, String rpcId, List<Object> blocks, PhoneLink.Clock clock, long bodyLimit) throws IOException {
        Map<String, Object> frame = promptFrame(id, rpcId, blocks);
        long bytes = frameBytes(frame);
        if (bytes > bodyLimit) throw new TooBig(bytes, bodyLimit);
        return rpcRepeating(id, frame, 3, clock);
    }

    /**
     * The cancel names no turn (the host cancels whichever is current), so a repeat after a lost answer could cancel a later turn: it is
     * sent again only while {@code sameTurn} still holds, i.e. the turn the user asked to stop is still the one running.
     */
    Map<String, Object> cancel(String id, PhoneLink.Clock clock, Fence sameTurn) throws IOException {
        Map<String, Object> frame = AcpValues.object("jsonrpc", "2.0", "method", "session/cancel", "params", AcpValues.object("sessionId", id));
        return rpcRepeating(id, frame, 3, clock, sameTurn);
    }

    Map<String, Object> setMode(String id, String modeId, PhoneLink.Clock clock) throws IOException {
        return rpcRepeating(id, request("m-" + token(12), "session/set_mode", AcpValues.object("sessionId", id, "modeId", modeId)), 3, clock);
    }

    /** A boolean value is sent as {@code {type: boolean, value}}, anything else as the option's value id (docs/ACP.md section 6.2). */
    Map<String, Object> setConfigOption(String id, String configId, Object value, PhoneLink.Clock clock) throws IOException {
        Map<String, Object> params = AcpValues.object("sessionId", id, "configId", configId);
        if (value instanceof Boolean) params.put("type", "boolean");
        params.put("value", value);
        return rpcRepeating(id, request("c-" + token(12), "session/set_config_option", params), 3, clock);
    }

    /**
     * Answers a pending agent request with {@code result} (a permission outcome or an elicitation action; docs/ACP.md section 7). A second
     * answer is 409 already_answered: the caller shows "answered elsewhere". A repeat after a try that may have landed and now meets
     * already_answered is reported as {@code {accepted: null, already_answered: true}}, since that answer was most likely ours.
     */
    Map<String, Object> answer(String id, String requestId, Map<String, Object> result, PhoneLink.Clock clock) throws IOException {
        Map<String, Object> frame = AcpValues.object("jsonrpc", "2.0", "id", requestId, "result", result);
        boolean uncertain = false;
        IOException last = null;
        for (int i = 0; i < 3; i++) {
            try {
                return rpc(id, frame);
            } catch (PhoneLink.NotPairedException unpaired) {
                throw unpaired;
            } catch (DestinationChanged moved) {
                throw moved;
            } catch (Failure refused) {
                if ("already_answered".equals(refused.code) && uncertain) return AcpValues.object("accepted", null, "already_answered", true);
                if (!refused.transientFailure()) throw refused;
                uncertain = true;
                last = refused;
            } catch (IOException noAnswer) {
                uncertain = true;
                last = noAnswer;
            }
            if (i + 1 < 3) pause(clock, 1000L << i);
        }
        throw last;
    }

    /** False for the "may have landed" result of {@link #answer}: the device did not say that this answer was the one it applied. */
    static boolean answerConfirmed(Map<String, Object> reply) { return !(reply.containsKey("accepted") && reply.get("accepted") == null); }

    /** The permission answer: the option the user tapped, or "cancelled". */
    static Map<String, Object> selectedOutcome(String optionId) {
        return AcpValues.object("outcome", AcpValues.object("outcome", "selected", "optionId", optionId));
    }

    Map<String, Object> close(String id) throws IOException { return post("/sessions/" + id + "/close?client=" + clientId, AcpValues.object(), null); }

    // --- the agent's browser page: the live view and the user's turn at it (docs/BROWSER.md "Live view and taking the page over") -------------------
    // A device without the routes (Linux mode, an older app) answers 404: the caller then never shows the panel. A frame is an ordinary call: its answer is a
    // JPEG as base64 and stays under PhoneLink.MAX_REPLY (the host's pictures are 780 px wide).

    /**
     * The page as it is now; {@code since} is the version of the picture the phone shows (0 for none). An answer with {@code unchanged: true} has no picture.
     * {@code client} is this phone's id while it holds the page (its frames then keep the hold alive), else null.
     */
    Map<String, Object> browserFrame(String sessionId, long since, String client) throws IOException {
        return get("/sessions/" + sessionId + "/browser/frame?since=" + Math.max(0, since) + (client == null || client.isEmpty() ? "" : "&client=" + client));
    }

    /** Takes the page for this phone, named {@code name} to the others. The host waits for an agent call under way (up to 20 s); 409 {@code held}, 504 {@code busy_agent}, 404 {@code no_page} are {@link Failure}s. */
    Map<String, Object> browserHold(String sessionId, String client, String name) throws IOException {
        return post("/sessions/" + sessionId + "/browser/hold?client=" + client, AcpValues.object("name", name == null ? "" : name), null);
    }

    /** Gives the page back to the agent; the host takes it as it is if this phone did not hold it. */
    Map<String, Object> browserRelease(String sessionId, String client) throws IOException {
        return post("/sessions/" + sessionId + "/browser/release?client=" + client, AcpValues.object(), null);
    }

    /** One tap, scroll, text or key on the page (the body of docs/BROWSER.md); 409 {@code not_held} when this phone no longer holds it. The text of an input is never put in a message or a log here. */
    Map<String, Object> browserInput(String sessionId, String client, Map<String, Object> input) throws IOException {
        return post("/sessions/" + sessionId + "/browser/input?client=" + client, input, null);
    }

    /**
     * What a delete asks for: the agent's own copy goes only when the user was shown that choice (the host said it can, {@code offered}) and left
     * it ticked. A choice that was never shown (the dialog was confirmed before the capability arrived, the lookup failed, or the capability is not
     * known) is {@code keep}: nothing the user was not told about is deleted (review round 3, CLIENT-01).
     */
    static boolean keepHarnessCopy(boolean offered, boolean ticked) { return !offered || !ticked; }

    /**
     * Deletes the session. {@code keepHarnessCopy} asks the host not to ask the agent to delete its own copy (docs/ACP.md section 6.6). The answer's
     * {@code harness_copy} says what happened to the agent's copy: deleted, kept, unsupported or none ({@code harness_copy_reason} says why in words).
     */
    Map<String, Object> delete(String id, boolean keepHarnessCopy) throws IOException {
        return post("/sessions/" + id + "/delete?client=" + clientId, AcpValues.object("harness_copy", keepHarnessCopy ? "keep" : "delete"), null);
    }

    /**
     * Deletes the session only if it is still empty (issue #118, review round of PR #123): the host decides under the lock a prompt is accepted under,
     * so a message that got in first keeps the conversation (409 {@code not_empty}, thrown as a {@link Failure}; the caller keeps the session and drops its
     * blank record). Both hosts (the app's broker and agentd) check {@code if_empty=1}; the answer is as {@link #delete}'s.
     */
    Map<String, Object> deleteIfEmpty(String id) throws IOException {
        return post("/sessions/" + id + "/delete?client=" + clientId + "&if_empty=1", AcpValues.object("harness_copy", "delete"), null);
    }

    /** Takes a waiting prompt out of the send-next queue (docs/ACP.md section 6.4): a notification, so the answer only says whether it was still waiting. */
    Map<String, Object> dequeue(String id, String requestId, PhoneLink.Clock clock) throws IOException {
        Map<String, Object> frame = AcpValues.object("jsonrpc", "2.0", "method", "_phoneagent/dequeue", "params", AcpValues.object("requestId", requestId));
        return rpcRepeating(id, frame, 3, clock);
    }

    /** The task's "Continue in the Claude app" setting (docs/ACP.md 6.10): a notification, so the answer only says it was taken; the host connects or disconnects when the task is quiet, and the snapshot's remote_control says how it went. */
    Map<String, Object> continueNative(String id, boolean on, PhoneLink.Clock clock) throws IOException {
        Map<String, Object> frame = AcpValues.object("jsonrpc", "2.0", "method", "_phoneagent/remote_control", "params", AcpValues.object("enabled", on));
        return rpcRepeating(id, frame, 3, clock);
    }

    /** Sends a message into the running turn (docs/ACP.md section 6.5); the adapter's outcome comes later as a response event. */
    Map<String, Object> steer(String id, String rpcId, List<Object> blocks, PhoneLink.Clock clock) throws IOException {
        return rpcRepeating(id, request(rpcId, "_session/steering", AcpValues.object("sessionId", id, "prompt", blocks)), 3, clock);
    }

    /** One page of the agent's own saved sessions (docs/ACP.md section 6.7). {@code cursor} may be empty. */
    Map<String, Object> harnessSessions(String harness, String cursor) throws IOException {
        return get("/harness-sessions?harness=" + queryValue(harness) + (cursor == null || cursor.isEmpty() ? "" : "&cursor=" + queryValue(cursor)));
    }

    /**
     * How many of the agents' own conversations are not on the board yet (docs/ACP.md section 6.7, {@code GET /importable}): answered from the host's memory at
     * once, it never starts an adapter. A host without the route answers 404 ({@link Failure}).
     */
    Map<String, Object> importable() throws IOException { return get("/importable"); }

    private static final String QUERY_PLAIN = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~@:,/-";

    /**
     * A query value in the form the phone's front door takes (PhoneListener's grammar, review round 3 CLIENT-06): the plain characters and "/" as they are,
     * any other printable ASCII character except "%" as a percent-escape, so the host's one decoding gives the value back. {@code URLEncoder} would write
     * "/" as "%2F", which the door refuses. A "%", a control or a non-ASCII character cannot be carried: a refusal in words, nothing is sent.
     */
    static String queryValue(String value) throws Failure {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (QUERY_PLAIN.indexOf(c) >= 0) out.append(c);
            else if (c >= ' ' && c <= '~' && c != '%') out.append('%').append(String.format(java.util.Locale.ROOT, "%02X", (int) c));
            else throw new Failure(400, "bad_request", "this phone cannot send that value to the device", 0, new java.util.LinkedHashMap<String, Object>());
        }
        return out.toString();
    }

    /** Makes a parked session from one of the agent's own sessions, with its history. One try: the host does it in one operation. */
    Map<String, Object> importSession(String harness, String harnessSessionId, String title) throws IOException {
        Map<String, Object> body = AcpValues.object("harness", harness, "session_id", harnessSessionId);
        if (title != null && !title.isEmpty()) body.put("title", title);
        return post("/sessions/import", body, null);
    }

    /** Branches the session (unstable ACP, docs/ACP.md section 6.8): a new parked session with the conversation so far. */
    Map<String, Object> fork(String id, String title) throws IOException {
        Map<String, Object> body = AcpValues.object();
        if (title != null && !title.isEmpty()) body.put("title", title);
        return post("/sessions/" + id + "/fork?client=" + clientId, body, null);
    }

    /**
     * Uploads files into the session's work directory (docs/ACP.md section 6.3) and returns where the host stored them. One try, no repeat:
     * a repeat after an answer that was lost would store the file twice (under the next free name), so the caller decides.
     */
    List<AcpDocs.Stored> upload(String id, Map<String, byte[]> files) throws IOException {
        Map<String, Object> encoded = new java.util.LinkedHashMap<>();
        for (Map.Entry<String, byte[]> file : files.entrySet()) encoded.put(file.getKey(), java.util.Base64.getEncoder().encodeToString(file.getValue()));
        return AcpDocs.parseStored(post("/sessions/" + id + "/files?client=" + clientId, AcpValues.object("files", encoded), null));
    }

    /** Streams the session's work directory (a tar) to {@code sink}; returns the HTTP status. */
    int files(String id, OutputStream sink) throws IOException { return transport.download(prefix + "/sessions/" + id + "/files", sink); }

    /** {@link #listFiles(String, Double, boolean)} without the generated folders. */
    Map<String, Object> listFiles(String id, Double changedSince) throws IOException { return listFiles(id, changedSince, false); }

    /**
     * The regular files of the session's work directory with sizes and times (docs/ACP.md section 4, {@code GET /sessions/<id>/ls}). {@code changedSince} is in the
     * host's seconds (the "now" of an earlier reply), null for no mark; {@code generated} also lists what is under node_modules, build and the like. A host without
     * the route (Linux mode) or a deleted session answers 404 ({@link Failure}).
     */
    Map<String, Object> listFiles(String id, Double changedSince, boolean generated) throws IOException {
        StringBuilder tail = new StringBuilder("/sessions/").append(id).append("/ls");
        char join = '?';
        if (changedSince != null) {
            double seconds = Double.isNaN(changedSince) || changedSince < 0 ? 0 : changedSince;
            tail.append(join).append("changed_since=").append(String.format(java.util.Locale.ROOT, "%.3f", seconds));
            join = '&';
        }
        if (generated) tail.append(join).append("generated=1");
        return get(tail.toString());
    }

    /**
     * One file of the work directory, by its path relative to it (any Unicode name), streamed to {@code sink} (docs/ACP.md section 4, {@code GET /sessions/<id>/file}).
     * Returns the HTTP status: 200 with the exact bytes written, or 404 (every refusal: gone, hidden, a link, not a file, an old host) and 503 (busy) with nothing written.
     */
    int fetchFile(String id, String relativePath, OutputStream sink) throws IOException {
        String canonical = AcpUri.relativePath(relativePath); // the one spelling of the path: what the list was asked for, and what the host's route accepts
        if (canonical == null) throw cannotSend();
        return transport.download(prefix + "/sessions/" + id + "/file?path=" + fileQuery(canonical), sink);
    }

    /**
     * An HTML page of the work directory drawn on the host (docs/ACP.md section 4, {@code GET /sessions/<id>/preview}): the host's reply names the pictures and the page's text, which it
     * kept as media of the session ({@link #fetchMedia}). Takes up to {@link AcpPreview#MILLIS}. A host without the route, a deleted task or a page that is gone answers 404; 501 no
     * browser; 503 busy; 504 too slow; 413 the page file is too large; 422 the page could not be drawn ({@link AcpHtml#why}). {@code cancel}: the user's Cancel closes the connection
     * (the host then drops a page still waiting for its browser) and the call ends with a {@link PhoneLink.DownloadException}.
     */
    Map<String, Object> preview(String id, String relativePath, AcpTransfer cancel) throws IOException {
        String canonical = AcpUri.relativePath(relativePath);
        if (canonical == null) throw cannotSend();
        Answer answer = new Answer(cancel);
        int status = transport.download(prefix + "/sessions/" + id + "/preview?path=" + fileQuery(canonical), answer); // a download, so that the user's Cancel can close the connection
        if (status != 200) throw new Failure(status, "", "the device answered " + status, 0, AcpValues.object()); // only the status of a refusal is read (AcpHtml.why)
        return parse(new PhoneLink.Reply(status, answer.bytes()));
    }

    /** The preview's JSON answer, taken as a download so that {@code cancel} can end the exchange (PhoneLink closes the connection); at most {@link #MAX_ANSWER} bytes. */
    private static final class Answer extends java.io.FilterOutputStream implements PhoneLink.Abortable {
        private static final int MAX_ANSWER = 1 << 20;
        private final java.io.ByteArrayOutputStream held;
        private final AcpTransfer cancel;

        Answer(AcpTransfer cancel) { this(new java.io.ByteArrayOutputStream(), cancel); }

        private Answer(java.io.ByteArrayOutputStream held, AcpTransfer cancel) { super(held); this.held = held; this.cancel = cancel; }

        byte[] bytes() { return held.toByteArray(); }

        @Override public void attach(java.io.Closeable connection) {
            try { cancel.attach(connection); } catch (IOException cancelled) { /* the connection is closed: the exchange fails and says why */ }
        }

        @Override public boolean aborted() { return cancel.cancelled; }

        @Override public void write(int b) throws IOException { write(new byte[] {(byte) b}, 0, 1); }

        @Override public void write(byte[] buffer, int offset, int length) throws IOException {
            if (held.size() + length > MAX_ANSWER) throw new IOException("the device's answer is too large");
            held.write(buffer, offset, length);
        }
    }

    /** A picture the host kept for an event ({@code uri: "pba-media:<sha256>"}), by its 64 lowercase hex characters: as {@link #fetchFile}. */
    int fetchMedia(String id, String sha256, OutputStream sink) throws IOException {
        if (sha256 == null || !sha256.matches("[0-9a-f]{64}")) throw new Failure(400, "bad_request", "this is not a picture name", 0, new java.util.LinkedHashMap<String, Object>());
        return transport.download(prefix + "/sessions/" + id + "/file?media=" + sha256, sink);
    }

    private static Failure cannotSend() { return new Failure(400, "bad_request", "this phone cannot send that name to the device", 0, new java.util.LinkedHashMap<String, Object>()); }

    private static String fileQuery(String value) throws Failure {
        try { return AcpUri.query(value); }
        catch (IllegalArgumentException bad) { throw cannotSend(); }
    }

    /** A session/prompt, session/set_mode or session/set_config_option request frame. */
    static Map<String, Object> request(String rpcId, String method, Map<String, Object> params) {
        return AcpValues.object("jsonrpc", "2.0", "id", rpcId, "method", method, "params", params);
    }

    /** Text blocks for a prompt. */
    static List<Object> textBlocks(String text) {
        List<Object> blocks = new ArrayList<>();
        blocks.add(AcpValues.object("type", "text", "text", text));
        return blocks;
    }

    // --- plumbing ------------------------------------------------------------------------------------------------------

    private Map<String, Object> get(String tail) throws IOException { return parse(transport.call("GET", prefix + tail, null, null)); }

    private Map<String, Object> post(String tail, Map<String, Object> body, String key) throws IOException {
        return parse(transport.call("POST", prefix + tail, Json.write(body).getBytes(StandardCharsets.UTF_8), key));
    }

    private static Map<String, Object> parse(PhoneLink.Reply reply) throws IOException {
        Object parsed;
        try {
            parsed = Json.parse(reply.text());
        } catch (IllegalArgumentException notJson) {
            if (reply.status >= 200 && reply.status < 300) throw new IOException("the device's answer was not understood");
            throw new Failure(reply.status, "", "the device answered " + reply.status, 0, AcpValues.object());
        }
        Map<String, Object> body = AcpValues.map(parsed);
        if (reply.status >= 200 && reply.status < 300) {
            if (!(parsed instanceof Map)) throw new IOException("the device's answer was not understood");
            return body;
        }
        String code = AcpValues.str(body, "code"), message = AcpValues.str(body, "error");
        if (reply.status == 409 && "not_controller".equals(code)) throw new NotController(message, AcpValues.map(body, "controller"), body);
        throw new Failure(reply.status, code, message.isEmpty() ? "the device answered " + reply.status : message, AcpValues.dbl(body, "retry_after", 0), body);
    }

    private static void pause(PhoneLink.Clock clock, long millis) throws IOException {
        try { clock.sleep(millis); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); throw new IOException("interrupted"); }
    }
}
