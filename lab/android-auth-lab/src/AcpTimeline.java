package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Set;
import java.util.List;
import java.util.Map;

/**
 * What a session screen shows, built by applying a session's events in seq order (docs/ACP.md section 5): the agent's message
 * chunks merged by messageId, thoughts, the phone's own prompts, tool calls merged by toolCallId (the spec's rule: a field that is given
 * replaces, one that is left out stays), the plan, pending requests, the title, modes, config options and usage. The transcript (the
 * compacted log) has the same shape, so a client that loads it and then follows reaches the same view as one that followed all along
 * (section 5.3 rule 4): both go through {@link #apply}.
 *
 * Plain Java; no thread safety (the screen applies events on its one thread). An item has a stable {@code id} and a {@code version}
 * that grows with every change, so a screen redraws only what changed.
 *
 * Retention (the client's own bound, docs/ACP.md section 5): following a session for hours must not grow this object without limit, so
 * the items kept are capped at {@link #MAX_ITEMS} and at {@link #MAX_BYTES} (the characters of the texts, images and payloads, as
 * {@link #weigh} counts them), one message at {@link #MAX_TEXT} characters. Past a cap the oldest items go in one batch down to nine
 * tenths of it (never the newest {@link #KEEP_NEWEST}; a request that waits for an answer stays), with their index entries, and
 * {@link #hasEarlier} / {@link #earlierBefore} then point at the first item kept, so the screen's "show earlier" fetches what went
 * through the host's transcript (section 5.4) instead of this object holding it. The cut is made where every item dropped lies before every
 * item kept in the transcript's order ({@link Item#end}); a tool call that is still updated long after newer items cannot be dropped
 * without a hole (it would sit after them in the transcript), so then the cut falls at the plain count and that one call is not
 * reachable again. A page loaded with {@link #prepend} stops at the same caps. A message cut at {@link #MAX_TEXT} ends in an ellipsis; the
 * transcript (which splits long text in its own way) holds the whole of it.
 */
final class AcpTimeline {
    static final int AGENT = 0, THOUGHT = 1, USER = 2;
    static final int OUTPUT_MAX = 64 * 1024, NO_EXIT = Integer.MIN_VALUE, MAX_IMAGES = 4, MAX_IMAGE_CHARS = 2_000_000;
    /** Most items kept, and the weight at which the oldest are dropped (a screenful is 500; the rest is paging room). */
    static final int MAX_ITEMS = 2000;
    static final long MAX_BYTES = 16L << 20;
    /** One message (or thought) stops growing here, as the host's own text leaf does. */
    static final int MAX_TEXT = 256 * 1024;
    /** Never dropped, whatever the weight: what the user is looking at. */
    static final int KEEP_NEWEST = 20;
    /** How many resolutions of requests that are not in the list (dropped, or on a page not loaded yet) are remembered. */
    private static final int MAX_RESOLUTIONS = 512;

    abstract static class Item {
        final long id;
        int version;
        long seq;
        /** The highest seq folded into this item: where the transcript (compacted log) puts it. */
        long end;
        double t;

        Item(long id) { this.id = id; }
    }

    /** A message of the agent (or one of its thoughts) or a prompt of a phone. */
    static final class Text extends Item {
        final int kind;
        final String messageId, from;
        final long epoch;
        final StringBuilder text = new StringBuilder();
        String rpcId = "";
        final List<Image> images = new ArrayList<>();
        /** Files the phone mentioned with a prompt: {name, size in bytes as text, "" if unknown}. */
        final List<String[]> files = new ArrayList<>();
        /** Links the agent put in a message ({@code resource_link}): {name, uri}. */
        final List<String[]> links = new ArrayList<>();
        /** A prompt the host holds until the turn before it ends ("Next up"): true until its turn starts or it is dropped. */
        boolean queued;
        /** Why a queued prompt was never sent ({@code queue_dropped.why}: cancelled, closed, dequeued, turn_ended, host_restarted ...), empty if it was or is waiting. */
        String dropped = "";
        /** A message sent into the running turn ({@code _session/steering}) and what the agent did with it ({@code injected}, {@code promptRequired}, {@code failed}; empty while unanswered). */
        boolean steering;
        String steerOutcome = "";
        /** After {@code promptRequired}: how the ordinary message that follows stands ({@link AcpSteering#SENDING}, {@code SENT}, {@code FAILED}; empty before). Set by the screen, not by events. */
        String fallback = "";
        /** Replayed from the agent's own history by an import: the user's side of an earlier conversation. */
        boolean imported;
        /** Written in the Claude app while the task was connected to it (docs/ACP.md 6.10): not this phone's and not another phone's. */
        boolean app;
        Text(long id, int kind, String messageId, long epoch, String from) { super(id); this.kind = kind; this.messageId = messageId; this.epoch = epoch; this.from = from; }
    }

    /** A picture in a message or tool result: inline data, or a file the host kept, or neither if it could not keep it. */
    static final class Image {
        private static final java.util.regex.Pattern MEDIA_URI = java.util.regex.Pattern.compile("pba-media:[0-9a-f]{64}");
        final String mime, data, uri;
        final long bytes;

        Image(Map<String, Object> block) {
            mime = AcpValues.str(block, "mimeType");
            String encoded = AcpValues.str(block, "data");
            data = encoded.length() <= MAX_IMAGE_CHARS ? encoded : "";
            uri = AcpValues.str(block, "uri");
            bytes = AcpValues.lng(AcpValues.map(block, "_meta"), "phoneagent/bytes", 0);
        }

        boolean stored() { return data.isEmpty() && bytes > 0 && MEDIA_URI.matcher(uri).matches(); }
        long weight() { return 64L + mime.length() + data.length() + uri.length(); }
    }

    static final class Content {
        final String type;
        final String text, path, oldText, newText;
        final Image image;

        Content(String type, String text, String path, String oldText, String newText) { this(type, text, path, oldText, newText, null); }
        Content(Image image) { this("image", "", "", "", "", image); }
        private Content(String type, String text, String path, String oldText, String newText, Image image) {
            this.type = type; this.text = text; this.path = path; this.oldText = oldText; this.newText = newText; this.image = image;
        }
    }

    static final class Location {
        final String path;
        final long line; // 0: none

        Location(String path, long line) { this.path = path; this.line = line; }
    }

    static final class Tool extends Item {
        final String toolCallId;
        final long epoch;
        String title = "", kind = "other", status = "pending", command = "";
        /** Command output the adapter sent as {@code _meta.terminal_output} / {@code terminal_output_delta} (both append); the tail if it grew past {@link #OUTPUT_MAX}. */
        final StringBuilder output = new StringBuilder();
        boolean outputCut;
        /** {@code _meta.terminal_exit.exit_code}, or {@link #NO_EXIT}. */
        int exit = NO_EXIT;
        List<Content> content = new ArrayList<>();
        List<Location> locations = new ArrayList<>();

        Tool(long id, String toolCallId, long epoch) { super(id); this.toolCallId = toolCallId; this.epoch = epoch; }
    }

    static final class PlanEntry {
        final String content, status, priority;

        PlanEntry(String content, String status, String priority) { this.content = content; this.status = status; this.priority = priority; }
    }

    static final class Plan extends Item {
        List<PlanEntry> entries = new ArrayList<>();
        final int turn;

        Plan(long id, int turn) { super(id); this.turn = turn; }
    }

    /** A request of the agent: permission or elicitation. {@code resolution} is null while it waits for an answer. */
    static final class Request extends Item {
        final String requestId, method;
        Map<String, Object> params;
        String resolution; // null, "answered", "expired", "lost" or "gone"
        String by = "", outcome = "";

        Request(long id, String requestId, String method, Map<String, Object> params) { super(id); this.requestId = requestId; this.method = method; this.params = params; }

        /** What a card of this request shows changes with this: the screen rebuilds the card when it does (the version grows with the snapshot's details). */
        String cardKey() { return requestId + "#" + version; }

        boolean isPermission() { return "session/request_permission".equals(method); }

        boolean isElicitation() { return "elicitation/create".equals(method); }
    }

    /** A line the screen says in its own words: {@code type} names the case (see {@link AcpWording#note}), {@code text} is data from the device. */
    static final class Note extends Item {
        final String type, text;
        final String reason;
        /** A notice's description, empty for none; {@code reason} holds its severity. */
        String detail = "";

        Note(long id, String type, String text, String reason) { super(id); this.type = type; this.text = text; this.reason = reason; }
    }

    /** One compaction of the agent's memory ({@code compaction_update}, {@code compaction_summary_chunk}): its state and the summary it kept. */
    static final class Compaction extends Item {
        final String compactionId;
        String status = "in_progress", error = "";
        final StringBuilder summary = new StringBuilder();

        Compaction(long id, String compactionId) { super(id); this.compactionId = compactionId; }
    }

    /** A slash command the agent offers (available_commands_update); {@code hint} is the input it expects, empty for none. */
    static final class Command {
        final String name, description, hint;

        Command(String name, String description, String hint) { this.name = name; this.description = description; this.hint = hint; }
    }

    final List<Item> items = new ArrayList<>();
    List<Command> commands = new ArrayList<>();
    String title = "";
    String currentModeId = "";
    List<Map<String, Object>> availableModes = new ArrayList<>();
    List<Map<String, Object>> configOptions = new ArrayList<>();
    Map<String, Object> usage = new HashMap<>();
    boolean turnActive;
    private volatile int turnStarts, turnEnds;

    /** A mark of which turn is running now; {@link #sameTurn} tells, from any thread, whether a turn began or ended since. */
    long turnMark() { return ((long) turnStarts << 32) | (turnEnds & 0xffffffffL); }

    boolean sameTurn(long mark) { return turnMark() == mark; }
    long lastSeq, epoch;
    double lastPromptT;
    /** True while older events than the first one loaded exist; {@link #earlierBefore} is the seq to pass as {@code before}. */
    boolean hasEarlier;
    long earlierBefore;
    String controllerClient = "";
    int structure; // grows when an item is added or removed: the screen then rebuilds its list

    private long nextId = 1;
    private long olderBase = -(1L << 40);
    private int turn;
    private final Map<String, Text> byMessage = new HashMap<>();
    private final Map<String, Tool> byTool = new HashMap<>();
    private final Map<String, Compaction> byCompaction = new HashMap<>();
    private final Map<String, Request> byRequest = new HashMap<>();
    private final Map<String, String[]> resolutions = new java.util.LinkedHashMap<>();
    private String pendingError = "";
    private Item last;
    /** False in the temporary timeline of a page loaded by {@link #prepend}: the caps apply once, when the page is put in. */
    private boolean bounded = true;

    /** How many compactions the index holds (the same as the compactions in the list; a test reads it). */
    int indexedCompactions() { return byCompaction.size(); }

    /** Counts the resets: a snapshot asked for before a reset belongs to the view that was thrown away. */
    private int generation;
    private long appliedSnapshotHead = -1;

    /** The number to hand back to {@link #applySnapshot} for a snapshot that is being asked for now. */
    int snapshotTicket() { return generation; }

    /** What became of a snapshot offered to {@link #applySnapshot}. */
    enum Snapshot { APPLIED, BEHIND_EVENTS, STALE }

    /**
     * Applies a snapshot only if it can only add to what is known: asked for in this view (no reset since), not older than the events applied
     * here ({@link #lastSeq}) and not older than the last snapshot applied. A late snapshot must not take the mode, model or controller back
     * to an older value. BEHIND_EVENTS: events arrived after it was taken, so the caller asks again; STALE: it belongs to a discarded view or
     * is older than one already applied, nothing to do.
     */
    Snapshot applySnapshot(int ticket, Map<String, Object> snapshot) {
        if (ticket != generation) return Snapshot.STALE;
        long head = AcpValues.lng(snapshot, "head", 0);
        if (head < appliedSnapshotHead) return Snapshot.STALE;
        if (head < lastSeq) return Snapshot.BEHIND_EVENTS;
        appliedSnapshotHead = head;
        setFromSnapshot(snapshot);
        reconcilePending(snapshot);
        reconcileQueue(snapshot);
        return Snapshot.APPLIED;
    }

    /** Forgets everything: the next events start a new view (a gap, or the first load). */
    void reset() {
        generation++; appliedSnapshotHead = -1;
        items.clear(); byMessage.clear(); byTool.clear(); byCompaction.clear(); byRequest.clear(); resolutions.clear();
        commands = new ArrayList<>();
        title = ""; currentModeId = ""; availableModes = new ArrayList<>(); configOptions = new ArrayList<>(); usage = new HashMap<>();
        turnActive = false; turnStarts++; lastSeq = 0; epoch = 0; lastPromptT = 0; hasEarlier = false; earlierBefore = 0; controllerClient = "";
        pendingError = ""; last = null; turn = 0; structure++;
    }

    /** Sets the modes and options from a snapshot (the events carry only changes). */
    void setFromSnapshot(Map<String, Object> snapshot) {
        Map<String, Object> modes = AcpValues.map(snapshot, "modes");
        if (!modes.isEmpty()) {
            currentModeId = AcpValues.str(modes, "currentModeId");
            availableModes = AcpValues.maps(modes.get("availableModes"));
        }
        if (snapshot.containsKey("config_options")) configOptions = AcpValues.maps(snapshot.get("config_options"));
        String snapshotTitle = AcpValues.str(snapshot, "title");
        if (title.isEmpty() && !snapshotTitle.isEmpty()) title = snapshotTitle;
        controllerClient = AcpValues.str(AcpValues.map(snapshot, "controller"), "client");
    }

    /**
     * Puts the snapshot's pending requests in: one the events did not carry (trimmed away, or not applied yet) appears; one the timeline
     * still holds as waiting but the snapshot no longer lists is marked "gone" (answered by someone else), but only when the snapshot is
     * not older than the events applied here, so a snapshot fetched before a new request cannot erase it.
     */
    void reconcilePending(Map<String, Object> snapshot) {
        List<Map<String, Object>> pending = AcpValues.maps(snapshot.get("pending"));
        boolean current = AcpValues.lng(snapshot, "head", 0) >= lastSeq;
        Map<String, Boolean> listed = new HashMap<>();
        for (Map<String, Object> entry : pending) {
            String requestId = AcpValues.str(entry, "request_id");
            Map<String, Object> frame = AcpValues.map(entry, "frame");
            listed.put(requestId, Boolean.TRUE);
            Request known = byRequest.get(requestId);
            if (known != null && known.resolution == null) {
                // The snapshot is the host's own record, with the details the broker filled in (the title, command or diff of the tool call);
                // a request first seen from the transcript, without them, takes them, and its card is rebuilt.
                Map<String, Object> params = AcpValues.map(frame, "params");
                if (!params.isEmpty() && !params.equals(known.params)) { known.params = params; known.version++; }
            } else if (!requestId.isEmpty() && known == null && !frame.isEmpty()) {
                Request request = new Request(nextId++, requestId, AcpValues.str(frame, "method"), AcpValues.map(frame, "params"));
                request.seq = lastSeq;
                request.t = AcpValues.dbl(entry, "since", 0);
                add(request);
            }
        }
        if (!current) return;
        for (Request request : byRequest.values()) {
            if (request.resolution == null && !listed.containsKey(request.requestId)) { request.resolution = "gone"; request.version++; }
        }
    }

    List<Request> pending() {
        List<Request> out = new ArrayList<>();
        for (Item item : items) if (item instanceof Request && ((Request) item).resolution == null) out.add((Request) item);
        return out;
    }

    Request request(String requestId) { return byRequest.get(requestId); }

    /** Marks a request answered by this phone, before the host's own record of it arrives. */
    void answeredHere(String requestId, String outcome, String by) {
        Request request = byRequest.get(requestId);
        if (request == null || request.resolution != null) return;
        request.resolution = "answered"; request.by = by; request.outcome = outcome; request.version++;
    }

    /**
     * Puts older events (a transcript page before the first one loaded) in front, as many of its newest items as the caps leave room for
     * (see {@link #canPrepend}); if some do not fit, {@link #earlierBefore} points at the first one kept, so the rest is fetched again later.
     * A request already in the list is not added a second time; one that was answered or expired while this timeline did not hold it is
     * shown as it ended.
     */
    void prepend(List<Map<String, Object>> events, boolean more, long before) {
        AcpTimeline older = new AcpTimeline();
        older.bounded = false;
        older.nextId = olderBase; // ids below zero, unique across pages; only the position in the list means order
        for (Map<String, Object> event : events) older.apply(event);
        olderBase = older.nextId;
        List<Item> page = new ArrayList<>();
        for (Item item : older.items) {
            if (item instanceof Request) {
                Request request = (Request) item;
                if (byRequest.containsKey(request.requestId)) continue;
                String[] ended = resolutions.get(request.requestId);
                if (ended != null && request.resolution == null) { request.resolution = ended[0]; request.by = ended[1]; request.outcome = ended[2]; request.version++; }
            }
            page.add(item);
        }
        long weight = weigh(items);
        int first = page.size();
        while (first > 0 && items.size() + (page.size() - first) < MAX_ITEMS && weight + weigh(page.subList(first - 1, page.size())) <= MAX_BYTES) first--;
        if (first > 0) { // the oldest of the page do not fit: they stay on the host, and the next "earlier" starts at the first one kept
            more = true;
            long edge = 0;
            for (int i = first; i < page.size() && edge == 0; i++) edge = page.get(i).end;
            if (edge > 0) before = edge;
            page = new ArrayList<>(page.subList(first, page.size()));
        }
        items.addAll(0, page);
        for (Item item : page) if (item instanceof Request) byRequest.put(((Request) item).requestId, (Request) item);
        hasEarlier = more;
        earlierBefore = before;
        structure++;
    }

    /** True while another page fits under the caps; at the caps the screen cannot show more history than it already does. */
    boolean canPrepend() { return items.size() < MAX_ITEMS && weigh(items) < MAX_BYTES; }

    // --- retention ----------------------------------------------------------------------------------------------------------

    /** What an item costs: the characters it holds (texts, image data, payloads) and a fixed amount for the object. */
    static long weigh(Item item) {
        long weight = 64;
        if (item instanceof Text) {
            Text text = (Text) item;
            weight += text.text.length();
            for (Image image : text.images) weight += image.weight();
        } else if (item instanceof Tool) {
            Tool tool = (Tool) item;
            weight += tool.title.length() + tool.command.length() + tool.kind.length() + tool.status.length();
            for (Content content : tool.content) weight += content.image == null
                ? content.text.length() + content.path.length() + content.oldText.length() + content.newText.length() + 32L : content.image.weight();
            for (Location location : tool.locations) weight += location.path.length() + 16;
        } else if (item instanceof Plan) {
            for (PlanEntry entry : ((Plan) item).entries) weight += entry.content.length() + 32;
        } else if (item instanceof Request) {
            weight += weigh(((Request) item).params);
        } else if (item instanceof Note) {
            weight += ((Note) item).text.length() + ((Note) item).reason.length();
        }
        return weight;
    }

    private static long weigh(List<Item> some) {
        long weight = 0;
        for (Item item : some) weight += weigh(item);
        return weight;
    }

    private static long weigh(Object value) {
        if (value instanceof String) return ((String) value).length();
        long weight = 8;
        if (value instanceof Map) for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) weight += String.valueOf(entry.getKey()).length() + weigh(entry.getValue());
        else if (value instanceof List) for (Object each : (List<?>) value) weight += weigh(each);
        return weight;
    }

    /** Drops the oldest items when a cap is passed (see the class comment). */
    private void trim() {
        if (!bounded || items.size() <= KEEP_NEWEST) return;
        long total = 0;
        for (Item item : items) total += weigh(item);
        if (items.size() <= MAX_ITEMS && total <= MAX_BYTES) return;
        int goalItems = MAX_ITEMS - MAX_ITEMS / 10;
        long goalBytes = MAX_BYTES - MAX_BYTES / 10;
        int count = 0;
        int size = items.size();
        long left = total;
        while (size - count > KEEP_NEWEST && (size - count > goalItems || left > goalBytes)) { left -= weigh(items.get(count)); count++; }
        // The cut: every item dropped must lie before every item kept in the transcript's order. A request that waits stays either way
        // (it is put back in front below), and an item with no seq (made from a snapshot) says nothing.
        long[] suffixMin = new long[size + 1];
        suffixMin[size] = Long.MAX_VALUE;
        for (int i = size - 1; i >= 0; i--) suffixMin[i] = Math.min(suffixMin[i + 1], items.get(i).end > 0 && !waiting(items.get(i)) ? items.get(i).end : Long.MAX_VALUE);
        int cut = -1;
        long dropped = 0;
        for (int i = 0; i < size - KEEP_NEWEST; i++) {
            Item item = items.get(i);
            if (!waiting(item) && item.end > 0) dropped = Math.max(dropped, item.end);
            if (i + 1 >= count && dropped < suffixMin[i + 1]) { cut = i + 1; break; }
        }
        if (cut < 0) cut = count;
        long edge = suffixMin[cut] == Long.MAX_VALUE ? 0 : suffixMin[cut];
        if (edge == 0) return; // nothing kept says where it is in the transcript: nothing to point "earlier" at, so nothing is dropped
        List<Item> gone = new ArrayList<>(items.subList(0, cut));
        List<Item> stay = new ArrayList<>();
        for (Item item : gone) if (waiting(item)) stay.add(item);
        gone.removeAll(stay);
        items.subList(0, cut).clear();
        items.addAll(0, stay);
        java.util.Set<Item> goneSet = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Item, Boolean>());
        goneSet.addAll(gone);
        byMessage.values().removeAll(goneSet);
        byTool.values().removeAll(goneSet);
        byCompaction.values().removeAll(goneSet); // an update of an evicted compaction makes a new one, as for a message
        for (Item item : gone) {
            if (!(item instanceof Request)) continue;
            Request request = (Request) item;
            byRequest.remove(request.requestId);
            if (request.resolution != null) remember(request.requestId, request.resolution, request.by, request.outcome);
        }
        if (last != null && goneSet.contains(last)) last = null;
        hasEarlier = true;
        earlierBefore = edge;
        structure++;
    }

    private static boolean waiting(Item item) { return item instanceof Request && ((Request) item).resolution == null; }

    private void remember(String requestId, String resolution, String by, String outcome) {
        resolutions.remove(requestId);
        resolutions.put(requestId, new String[] {resolution, by, outcome});
        while (resolutions.size() > MAX_RESOLUTIONS) { resolutions.remove(resolutions.keySet().iterator().next()); }
    }

    /**
     * True if one of these events is the host's {@code context_reset} and is newer than {@code shown}, the highest event this phone had already
     * shown for the session (the persisted cursor): a reset that happened while the app was closed, or outside the loaded window, still counts,
     * and a replay of one already handled does not.
     */
    static boolean contextResetAfter(List<Map<String, Object>> events, long shown) {
        for (Map<String, Object> event : events) {
            if (AcpValues.lng(event, "seq", 0) > shown && "host".equals(AcpValues.str(event, "kind"))
                && "context_reset".equals(AcpValues.str(AcpValues.map(event, "event"), "type"))) return true;
        }
        return false;
    }

    /** Reads the transcript page before {@code seq}. */
    interface Older { AcpLink.Page before(long seq) throws IOException; }

    /**
     * True if a context_reset newer than {@code shown} sits in the pages OLDER than the newest one this phone loaded (which starts at
     * {@code firstSeq}): a cold reopen delivers only the newest page, so a reset before it would be missed and the cursor would then pass it.
     * Pages are read until one reaches the cursor, the log ends, or {@link #MAX_RESET_PAGES} are read.
     */
    static boolean resetInOlderPages(Older older, long firstSeq, boolean more, long shown) throws IOException {
        long before = firstSeq;
        for (int pages = 0; more && before > shown + 1 && pages < MAX_RESET_PAGES; pages++) {
            AcpLink.Page page = older.before(before);
            if (contextResetAfter(page.events, shown)) return true;
            if (page.events.isEmpty()) return false;
            before = AcpValues.lng(page.events.get(0), "seq", 0);
            more = page.more;
        }
        return false;
    }

    static final int MAX_RESET_PAGES = 200;

    /** Applies one event; an event at or below {@link #lastSeq} is ignored (a repeat after a retry). Returns true if anything changed. */
    boolean apply(Map<String, Object> event) {
        long seq = AcpValues.lng(event, "seq", 0);
        if (seq != 0 && seq <= lastSeq) return false;
        if (seq != 0) lastSeq = seq;
        long eventEpoch = AcpValues.lng(event, "epoch", epoch);
        if (eventEpoch != 0) epoch = eventEpoch;
        double t = AcpValues.dbl(event, "t", 0);
        boolean changed;
        switch (AcpValues.str(event, "kind")) {
            case "update": changed = update(AcpValues.map(AcpValues.map(event, "msg"), "params"), seq, t); break;
            case "request": changed = request(AcpValues.map(event, "msg"), seq, t); break;
            case "client": changed = client(event, seq, t); break;
            case "response": changed = response(event, seq, t); break;
            case "host": changed = host(AcpValues.map(event, "event"), seq, t); break;
            default: return false;
        }
        if (changed) trim();
        return changed;
    }

    // --- updates ------------------------------------------------------------------------------------------------------------

    private boolean update(Map<String, Object> params, long seq, double t) {
        Map<String, Object> update = AcpValues.map(params, "update");
        switch (AcpValues.str(update, "sessionUpdate")) {
            case "agent_message_chunk": return chunk(AGENT, update, "", seq, t);
            case "agent_thought_chunk": return chunk(THOUGHT, update, "", seq, t);
            case "user_message_chunk": { // typed in the Claude app (the host marks it): the user's side of that turn. Any other is an adapter echoing the prompt (agy does): the phone's own client event is the record
                Map<String, Object> meta = AcpValues.map(update.get("_meta"));
                if (!AcpValues.bool(meta, "phoneagent/native_user", false)) return false;
                Item before = last;
                boolean shown = chunk(USER, update, "claude_app", seq, t);
                if (shown && last instanceof Text) ((Text) last).app = true;
                if (shown && turnActive) last = before; // a message that waits behind the phone's running turn does not take the reply's place: the reply goes on in one message
                return shown;
            }
            case "tool_call": case "tool_call_update": return tool(update, seq, t);
            case "plan": return plan(update, seq, t);
            case "current_mode_update": currentModeId = AcpValues.str(update, "currentModeId"); return true;
            case "config_option_update": configOptions = AcpValues.maps(update.get("configOptions")); return true;
            case "session_info_update": {
                String value = AcpValues.str(update, "title");
                if (!value.isEmpty()) title = value;
                return true;
            }
            case "available_commands_update": {
                List<Command> found = new ArrayList<>();
                for (Map<String, Object> command : AcpValues.maps(update.get("availableCommands"))) {
                    String name = AcpValues.str(command, "name");
                    if (name.isEmpty()) continue;
                    found.add(new Command(name.startsWith("/") ? name.substring(1) : name, AcpValues.str(command, "description"), AcpValues.str(AcpValues.map(command, "input"), "hint")));
                }
                commands = found;
                return true;
            }
            case "usage_update": usage = new HashMap<>(update); return true;
            case "notice": {
                String title = AcpValues.str(update, "title").isEmpty() ? firstText(update) : AcpValues.str(update, "title");
                Note note = new Note(nextId++, "notice", title, AcpValues.str(update, "severity"));
                note.detail = AcpValues.str(update, "description");
                if (title.isEmpty() && note.detail.isEmpty()) return false;
                add(note, seq, t);
                return true;
            }
            case "compaction_update": case "compaction_summary_chunk": return compaction(update, seq, t);
            default: return false; // available_commands_update and the types this app does not know: nothing to show, nothing lost
        }
    }

    private boolean compaction(Map<String, Object> update, long seq, double t) {
        String compactionId = AcpValues.str(update, "compactionId");
        if (compactionId.isEmpty()) compactionId = "-";
        String key = epoch + "|" + compactionId;
        Compaction compaction = byCompaction.get(key);
        if (compaction == null) {
            compaction = new Compaction(nextId++, compactionId);
            byCompaction.put(key, compaction);
            add(compaction, seq, t);
        }
        if ("compaction_summary_chunk".equals(AcpValues.str(update, "sessionUpdate"))) {
            String text = AcpValues.blockText(update.get("content"));
            if (compaction.summary.length() < MAX_TEXT) compaction.summary.append(text);
        } else {
            if (update.get("status") instanceof String) compaction.status = (String) update.get("status");
            if (update.get("error") != null) compaction.error = update.get("error") instanceof String ? (String) update.get("error") : AcpValues.str(AcpValues.map(update.get("error")), "message");
            StringBuilder whole = new StringBuilder();
            for (Map<String, Object> part : AcpValues.maps(update.get("summary"))) whole.append(AcpValues.blockText(part));
            if (whole.length() > 0 && !whole.toString().equals(compaction.summary.toString())) { compaction.summary.setLength(0); compaction.summary.append(whole.length() > MAX_TEXT ? whole.substring(0, MAX_TEXT) : whole); }
        }
        compaction.version++;
        return true;
    }

    private static String firstText(Map<String, Object> update) {
        for (String key : new String[] {"message", "text", "title", "summary"}) {
            String value = AcpValues.str(update, key);
            if (!value.isEmpty()) return value;
        }
        String block = AcpValues.blockText(update.get("content"));
        return block;
    }

    private boolean chunk(int kind, Map<String, Object> update, String from, long seq, double t) {
        Map<String, Object> block = AcpValues.map(update.get("content"));
        String blockType = AcpValues.str(block, "type");
        boolean picture = "image".equals(blockType);
        boolean link = "resource_link".equals(blockType);
        String text = picture || link ? "" : AcpValues.blockText(update.get("content"));
        if (text.isEmpty() && !picture && !link) return false;
        String messageId = AcpValues.str(update, "messageId");
        Text target = null;
        String key = kind + "|" + epoch + "|" + messageId;
        if (!messageId.isEmpty()) target = byMessage.get(key);
        else if (last instanceof Text && ((Text) last).kind == kind && ((Text) last).messageId.isEmpty() && ((Text) last).epoch == epoch) target = (Text) last;
        if (target == null) {
            target = new Text(nextId++, kind, messageId, epoch, from);
            if (!messageId.isEmpty()) byMessage.put(key, target);
            add(target, seq, t);
        }
        last = target;
        if (picture) {
            if (target.images.size() < MAX_IMAGES) target.images.add(new Image(block));
            if (target.end < seq) target.end = seq;
            target.version++;
            return true;
        }
        if (link) {
            String uri = AcpValues.str(block, "uri");
            target.links.add(new String[] {AcpValues.str(block, "name").isEmpty() ? tail(uri) : AcpValues.str(block, "name"), uri});
            target.version++;
            return true;
        }
        int room = MAX_TEXT - target.text.length();
        if (room <= 0) return false; // a message that long stops growing here
        if (target.end < seq) target.end = seq;
        if (text.length() > room) {
            int cut = room;
            if (cut > 0 && Character.isHighSurrogate(text.charAt(cut - 1))) cut--;
            text = text.substring(0, cut) + "\u2026";
        }
        target.text.append(text);
        target.version++;
        return true;
    }

    private boolean tool(Map<String, Object> update, long seq, double t) {
        String toolCallId = AcpValues.str(update, "toolCallId");
        if (toolCallId.isEmpty()) return false;
        String key = epoch + "|" + turn + "|" + toolCallId; // an agent may number its tools again in each turn
        Tool tool = byTool.get(key);
        if (tool == null) {
            tool = new Tool(nextId++, toolCallId, epoch);
            byTool.put(key, tool);
            add(tool, seq, t);
        }
        if (update.get("title") instanceof String) tool.title = (String) update.get("title");
        if (update.get("kind") instanceof String) tool.kind = (String) update.get("kind");
        if (update.get("status") instanceof String) tool.status = (String) update.get("status");
        if (update.containsKey("content") && update.get("content") instanceof List) tool.content = contents(update.get("content"));
        if (update.containsKey("locations") && update.get("locations") instanceof List) {
            List<Location> locations = new ArrayList<>();
            for (Map<String, Object> location : AcpValues.maps(update.get("locations"))) {
                String path = AcpValues.str(location, "path");
                if (!path.isEmpty()) locations.add(new Location(path, AcpValues.lng(location, "line", 0)));
            }
            tool.locations = locations;
        }
        Map<String, Object> raw = AcpValues.map(update, "rawInput");
        if (!raw.isEmpty() && AcpValues.str(raw, "command").length() > 0) tool.command = AcpValues.str(raw, "command");
        Map<String, Object> meta = AcpValues.map(update, "_meta");
        for (String name : new String[] {"terminal_output", "terminal_output_delta"}) {
            String data = AcpValues.str(AcpValues.map(meta, name), "data");
            if (data.isEmpty()) continue;
            tool.output.append(data);
            if (tool.output.length() > OUTPUT_MAX) { tool.output.delete(0, tool.output.length() - OUTPUT_MAX); tool.outputCut = true; }
        }
        if (AcpValues.bool(meta, "phoneagent/terminal_cut", false)) tool.outputCut = true; // the host cut the start of a very long output
        Map<String, Object> exited = AcpValues.map(meta, "terminal_exit");
        if (exited.get("exit_code") instanceof Number) tool.exit = ((Number) exited.get("exit_code")).intValue();
        tool.version++;
        tool.seq = seq;
        if (tool.end < seq) tool.end = seq;
        last = tool;
        return true;
    }

    static List<Content> contents(Object value) {
        List<Content> out = new ArrayList<>();
        for (Map<String, Object> item : AcpValues.maps(value)) {
            switch (AcpValues.str(item, "type")) {
                case "content": {
                    Map<String, Object> inner = AcpValues.map(item.get("content"));
                    if ("image".equals(AcpValues.str(inner, "type"))) {
                        out.add(new Content(new Image(inner)));
                        break;
                    }
                    String text = AcpValues.blockText(item.get("content"));
                    if (!text.isEmpty()) out.add(new Content("text", text, "", "", ""));
                    break;
                }
                case "terminal":
                    out.add(new Content("terminal", AcpValues.str(item, "terminalId"), "", "", ""));
                    break;
                case "diff":
                    out.add(new Content("diff", "", AcpValues.str(item, "path"), AcpValues.str(item.get("oldText"), ""), AcpValues.str(item, "newText")));
                    break;
                default:
                    out.add(new Content("other", AcpValues.str(item, "type"), "", "", ""));
            }
        }
        return out;
    }

    private boolean plan(Map<String, Object> update, long seq, double t) {
        Plan plan = null;
        for (int i = items.size() - 1; i >= 0 && plan == null; i--) {
            Item item = items.get(i);
            if (item instanceof Plan && ((Plan) item).turn == turn) plan = (Plan) item;
        }
        if (plan == null) { plan = new Plan(nextId++, turn); add(plan, seq, t); }
        List<PlanEntry> entries = new ArrayList<>();
        for (Map<String, Object> entry : AcpValues.maps(update.get("entries"))) {
            entries.add(new PlanEntry(AcpValues.str(entry, "content"), AcpValues.str(entry, "status"), AcpValues.str(entry, "priority")));
        }
        plan.entries = entries;
        plan.version++;
        if (plan.end < seq) plan.end = seq;
        return true;
    }

    // --- the other kinds of event -------------------------------------------------------------------------------------------

    private boolean request(Map<String, Object> msg, long seq, double t) {
        String requestId = AcpValues.str(msg.get("id"), "");
        if (requestId.isEmpty() && msg.get("id") instanceof Number) requestId = String.valueOf(((Number) msg.get("id")).longValue());
        if (requestId.isEmpty() || byRequest.containsKey(requestId)) return false;
        Request request = new Request(nextId++, requestId, AcpValues.str(msg, "method"), AcpValues.map(msg, "params"));
        add(request, seq, t);
        return true;
    }

    /** The last path segment of a URI, percent-decoded as far as it goes: a name to show for a file. */
    static String tail(String uri) {
        String t = uri.endsWith("/") ? uri.substring(0, uri.length() - 1) : uri;
        String name = t.substring(t.lastIndexOf('/') + 1);
        try { return java.net.URLDecoder.decode(name.replace("+", "%2B"), "UTF-8"); } catch (java.io.UnsupportedEncodingException | IllegalArgumentException odd) { return name; }
    }

    private boolean client(Map<String, Object> event, long seq, double t) {
        Map<String, Object> msg = AcpValues.map(event, "msg");
        String method = AcpValues.str(msg, "method");
        boolean steer = "_session/steering".equals(method);
        if (!"session/prompt".equals(method) && !steer) return false; // a settings call or _phoneagent/dequeue: nothing to show
        boolean queued = Boolean.TRUE.equals(event.get("queued")) && !steer, imported = Boolean.TRUE.equals(event.get("imported"));
        StringBuilder text = new StringBuilder();
        List<Image> images = new ArrayList<>();
        List<String[]> mentioned = new ArrayList<>();
        for (Object block : AcpValues.list(AcpValues.map(msg, "params"), "prompt")) {
            Map<String, Object> b = AcpValues.map(block);
            if (AcpValues.bool(AcpValues.map(b, "_meta"), AcpDocs.HINT_KEY, false)) continue; // the phone's own "attached files" line: not part of what the user wrote
            if (AcpValues.bool(AcpValues.map(b, "_meta"), Preferences.NOTE_KEY, false)) continue; // the phone's preferences note: not part of what the user wrote
            if ("image".equals(AcpValues.str(b, "type")) && !AcpValues.str(b, "data").isEmpty()) { images.add(new Image(b)); continue; }
            if ("resource_link".equals(AcpValues.str(b, "type"))) {
                String name = AcpValues.str(b, "name").isEmpty() ? tail(AcpValues.str(b, "uri")) : AcpValues.str(b, "name");
                mentioned.add(new String[] {name, b.get("size") instanceof Number ? String.valueOf(((Number) b.get("size")).longValue()) : ""});
                continue;
            }
            if ("resource".equals(AcpValues.str(b, "type"))) {
                Map<String, Object> inner = AcpValues.map(b, "resource");
                mentioned.add(new String[] {tail(AcpValues.str(inner, "uri")), inner.containsKey("text") ? String.valueOf(AcpValues.str(inner, "text").getBytes(java.nio.charset.StandardCharsets.UTF_8).length) : ""});
                continue; // the embedded text is the agent's to read, not a page of the user's bubble
            }
            String one = AcpValues.blockText(block);
            if (one.isEmpty()) continue;
            if (text.length() > 0) text.append('\n');
            text.append(one);
        }
        Text prompt = new Text(nextId++, USER, "", epoch, imported ? "" : AcpValues.str(event, "client"));
        prompt.queued = queued;
        prompt.steering = steer;
        prompt.imported = imported;
        prompt.text.append(text);
        prompt.images.addAll(images);
        prompt.files.addAll(mentioned);
        prompt.rpcId = String.valueOf(msg.get("id") == null ? "" : msg.get("id"));
        prompt.version++;
        add(prompt, seq, t);
        if (steer) return true; // into the running turn: not a new one
        if (!queued) { // a queued prompt starts its turn at turn_started, not here (and is not a new interaction of the user's turn yet)
            turn++;
            lastPromptT = Math.max(lastPromptT, t);
        }
        last = null;
        return true;
    }

    private boolean response(Map<String, Object> event, long seq, double t) {
        Map<String, Object> msg = AcpValues.map(event, "msg");
        Map<String, Object> error = AcpValues.map(msg, "error");
        String id = String.valueOf(msg.get("id") == null ? "" : msg.get("id"));
        Text steered = steeringOf(id);
        if (steered != null) { // the adapter's answer to a message sent into the running turn
            String outcome = error.isEmpty() ? AcpValues.str(AcpValues.map(msg, "result"), "outcome") : "failed";
            steered.steerOutcome = outcome.isEmpty() ? "injected" : outcome;
            steered.version++;
            return true;
        }
        if (error.isEmpty()) return false;
        String message = AcpValues.str(error, "message");
        if (id.startsWith("p")) { pendingError = message; return false; } // the turn's own end says it, once
        add(new Note(nextId++, "request_failed", message, ""), seq, t);
        return true;
    }

    private boolean host(Map<String, Object> info, long seq, double t) {
        String type = AcpValues.str(info, "type");
        switch (type) {
            case "turn_started": {
                turnActive = true;
                turnStarts++;
                Text waiting = queuedOf(AcpValues.str(info, "request_id"));
                if (waiting != null) { // its turn begins now
                    waiting.queued = false;
                    waiting.version++;
                    queueMoved();
                    turn++;
                    lastPromptT = Math.max(lastPromptT, t);
                    last = null;
                }
                return true;
            }
            case "queue_dropped": {
                Text gone = queuedOf(AcpValues.str(info, "request_id"));
                if (gone == null) return false;
                gone.queued = false;
                gone.dropped = AcpValues.str(info, "why").isEmpty() ? "unknown" : AcpValues.str(info, "why");
                gone.version++;
                queueMoved();
                return true;
            }
            case "native_turn_started": // a turn the Claude app started (docs/ACP.md 6.10): what comes next is a new interaction, not more of the last message
                turn++;
                last = null;
                return true;
            case "imported":
                add(new Note(nextId++, "imported", "", ""), seq, t);
                return true;
            case "turn_ended": {
                turnActive = false;
                turnEnds++;
                String reason = AcpValues.str(info, "stop_reason");
                String error = pendingError;
                pendingError = "";
                if (error.isEmpty()) error = AcpValues.str(AcpValues.map(info, "error"), "message");
                if (!error.isEmpty()) add(new Note(nextId++, "turn_error", error, reason), seq, t);
                else if (!reason.isEmpty() && !"end_turn".equals(reason)) add(new Note(nextId++, "turn_stop", "", reason), seq, t);
                return true;
            }
            case "request_resolved": case "request_expired": case "request_lost": {
                String requestId = AcpValues.str(info, "request_id");
                Request request = byRequest.get(requestId);
                String resolution = type.equals("request_resolved") ? "answered" : type.equals("request_expired") ? "expired" : "lost";
                if (request == null) { // not in the list (dropped from it, or on a page not loaded yet): kept for the page that brings it
                    if (!requestId.isEmpty()) remember(requestId, resolution, AcpValues.str(info, "by"), AcpValues.str(info, "outcome"));
                    return false;
                }
                if (request.resolution != null) return false;
                request.resolution = resolution;
                request.by = AcpValues.str(info, "by");
                request.outcome = AcpValues.str(info, "outcome");
                request.version++;
                return true;
            }
            case "controller_changed": controllerClient = AcpValues.str(info, "client"); return true;
            case "title": {
                String value = AcpValues.str(info, "title");
                if (!value.isEmpty()) title = value;
                return true;
            }
            case "adapter_exited": case "context_reset": case "cancel_forced": case "stalled": case "host_restarted": case "config_failed": case "truncated": case "elicitation_complete":
            case "oversized_event_omitted":
                add(new Note(nextId++, type, AcpValues.str(info, "error").isEmpty() ? AcpValues.str(info, "reason") : AcpValues.str(info, "error"),
                    AcpValues.str(info, "why")), seq, t);
                return true;
            default: return false;
        }
    }

    /** The queued prompt the phone sent with this JSON-RPC id, or null. */
    private Text queuedOf(String requestId) {
        if (requestId.isEmpty()) return null;
        for (int i = items.size() - 1; i >= 0; i--) {
            Item item = items.get(i);
            if (item instanceof Text && ((Text) item).queued && ((Text) item).rpcId.equals(requestId)) return (Text) item;
        }
        return null;
    }

    /** True if a message of this phone with this JSON-RPC id is in the list (an ordinary prompt, not a steering one). */
    boolean hasPrompt(String rpcId) {
        for (Item item : items) if (item instanceof Text && ((Text) item).kind == USER && !((Text) item).steering && ((Text) item).rpcId.equals(rpcId)) return true;
        return false;
    }

    /** Tells a steering message how its fallback stands; its view is drawn again if that changed. */
    void setFallback(String steerId, String state) {
        Text steered = steeringOf(steerId);
        if (steered == null || steered.fallback.equals(state)) return;
        steered.fallback = state;
        steered.version++;
    }

    private Text steeringOf(String requestId) {
        if (requestId.isEmpty()) return null;
        for (int i = items.size() - 1; i >= 0; i--) {
            Item item = items.get(i);
            if (item instanceof Text && ((Text) item).steering && ((Text) item).rpcId.equals(requestId)) return (Text) item;
        }
        return null;
    }

    /** The place of every waiting prompt may have changed ("Next up" shows it): they are drawn again. */
    private void queueMoved() {
        for (Text waiting : queuedPrompts()) waiting.version++;
    }

    /** The prompts waiting to be sent, in the order the host will send them. */
    List<Text> queuedPrompts() {
        List<Text> out = new ArrayList<>();
        for (Item item : items) if (item instanceof Text && ((Text) item).queued) out.add((Text) item);
        return out;
    }

    /**
     * The snapshot's {@code send_next} is the host's own list of waiting prompts: one the timeline still shows as waiting but a snapshot taken
     * at exactly the timeline's last event does not list has left the queue and its event was missed (trimmed, or a gap): it is no longer
     * shown as waiting. A snapshot taken later says nothing yet (the events that explain it are still on their way), an older one is stale.
     */
    void reconcileQueue(Map<String, Object> snapshot) {
        if (!snapshot.containsKey("send_next") || AcpValues.lng(snapshot, "head", 0) != lastSeq) return; // a snapshot ahead of the timeline is waiting for events the follower has not fetched yet: they will say it
        Set<String> listed = new HashSet<>();
        for (Map<String, Object> entry : AcpValues.maps(snapshot.get("send_next"))) listed.add(String.valueOf(entry.get("request_id")));
        for (Text waiting : queuedPrompts()) {
            if (!listed.contains(waiting.rpcId)) { waiting.queued = false; waiting.dropped = "unknown"; waiting.version++; }
        }
        queueMoved();
    }

    /**
     * True if a message typed in the Claude app came after {@code ended} (the time the phone's last turn ended): the host's last turn is the phone's, so its "Finished" line, time and files are
     * not those of the app's turn below it (docs/ACP.md 6.10).
     */
    boolean appWroteAfter(double ended) {
        for (int i = items.size() - 1; i >= 0; i--) {
            Item item = items.get(i);
            if (item.t <= ended) return false;
            if (item instanceof Text && ((Text) item).app) return true;
        }
        return false;
    }

    private void add(Item item, long seq, double t) {
        item.seq = seq;
        item.end = seq;
        item.t = t;
        add(item);
    }

    private void add(Item item) {
        // Prompts that wait for their turn stay at the end, in line: whatever the agent says meanwhile belongs to the running turn, before them.
        int at = items.size();
        if (!(item instanceof Text && ((Text) item).queued)) while (at > 0 && items.get(at - 1) instanceof Text && ((Text) items.get(at - 1)).queued) at--;
        items.add(at, item);
        if (item instanceof Request) byRequest.put(((Request) item).requestId, (Request) item);
        last = item instanceof Text || item instanceof Tool ? item : null;
        structure++;
    }
}
