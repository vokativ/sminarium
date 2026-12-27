package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * What this phone itself keeps about ACP sessions (docs/ACP.md sections 3 and 8): its client id, made once; per session the highest event it
 * has shown (the persisted cursor: "unopened" on the board means the host is ahead of it), when the user last acted and when they last opened
 * it; and the one create request that is waiting for its answer (the key is kept until the host answered, so a retry after a lost answer
 * makes no second session). One JSON text in a {@link Store}; no Android classes, the workstation runs it.
 *
 * The session list itself is the host's, never kept here: a session this phone has no record of shows as never opened.
 */
final class AcpRecords {
    interface Store {
        String get();

        boolean put(String json);
    }

    /** What is kept for one session. */
    static final class Local {
        final long seen, actionMillis, openedMillis;

        Local(long seen, long actionMillis, long openedMillis) { this.seen = seen; this.actionMillis = actionMillis; this.openedMillis = openedMillis; }
    }

    /** A create request that the host has not answered yet. */
    static final class PendingCreate {
        final String key, backend, harness, title, prompt, promptId;
        /** The preferences frozen at Send ({@link Preferences#snapshot}, "" for none): a retry sends the same file and note whatever the list says by then (a changed body under the same key is refused, 422 key_reused). */
        final String pad;
        final Map<String, Object> config;
        final long sinceMillis;
        final String sessionId; // set once the host answered; the first prompt may still need sending
        /** The pin of the device this was meant for (as {@link TaskRecord} does for a one-shot task); null for a record kept before that was known: never sent without asking. */
        final String pin;
        /** "Continue in the Claude app" frozen at Start (docs/ACP.md 6.10): sent as the create body's features.continue_native, the same on every retry of the key. */
        final boolean continueNative;

        PendingCreate(String key, String backend, String harness, String title, String prompt, String promptId, Map<String, Object> config, long sinceMillis, String sessionId, String pin, String pad) {
            this(key, backend, harness, title, prompt, promptId, config, sinceMillis, sessionId, pin, pad, false);
        }

        PendingCreate(String key, String backend, String harness, String title, String prompt, String promptId, Map<String, Object> config, long sinceMillis, String sessionId, String pin, String pad,
                      boolean continueNative) {
            this.pad = pad == null ? "" : pad;
            this.key = key; this.backend = backend; this.harness = harness; this.title = title; this.prompt = prompt; this.promptId = promptId;
            this.config = config; this.sinceMillis = sinceMillis; this.sessionId = sessionId; this.pin = pin; this.continueNative = continueNative;
        }

        /** True if the phone is paired with the device this was meant for (the pin the pairing holds now). */
        boolean isFor(String currentPin) { return pin != null && pin.equals(currentPin); }

        /**
         * The same message meant for another device, with a new key and a new message id (they belong to one device's idempotency), or null
         * when the first device already made the session: that task exists there and its first message cannot go to a different device.
         * Continue in the Claude app is not carried over: the choice and the explanation were for the first device, so the task made there is made without it (it can be turned on in the task).
         */
        PendingCreate movedTo(String newPin, String newKey, String newPromptId) {
            if (sessionId != null || newPin == null) return null;
            return new PendingCreate(newKey, backend, harness, title, prompt, newPromptId, config, sinceMillis, null, newPin, pad, false);
        }
    }

    /** The preferences one task was sent: the frozen text, whether the note still has to go with the next message (an empty first message, or a host context reset since it last went). */
    static final class Pad {
        final String text;
        final boolean owed;

        Pad(String text, boolean owed) { this.text = text; this.owed = owed; }
    }

    static final int MAX_SESSIONS = 400;
    static final long MAX_AGE_MILLIS = 90L * 24 * 3600 * 1000;
    /** A create request older than this is dropped, as the job API's one-hour rule is for tasks (JOB_API.md). */
    static final long PENDING_MAX_MILLIS = 3600_000L;

    private final Store store;
    private String clientId;
    private final Map<String, Local> sessions = new LinkedHashMap<>();
    private final Map<String, String> titles = new LinkedHashMap<>();
    private final Map<String, Pad> pads = new LinkedHashMap<>();
    /** The tasks this phone created (keys), whatever preferences they carried: the home's preferences card waits for one of these to finish. */
    private final java.util.LinkedHashSet<String> mine = new java.util.LinkedHashSet<>();
    /** Sessions "New task" made empty (no message yet), by key, with the time they were made: the ones the user left are discarded (see {@link AcpBlank}). */
    private final Map<String, Long> blank = new LinkedHashMap<>();
    private PendingCreate pending;
    /** The device these records are about (the pin of the pairing); null until one is known. */
    private String device;

    AcpRecords(Store store) {
        this.store = store;
        load();
        if (clientId == null) {
            clientId = AcpLink.newClientId();
            save();
        }
    }

    /**
     * The first line of a message, at most 60 characters: a session's title until the agent names it. The line is redacted with the app's
     * text redaction first and cut afterwards, so the cut cannot remove the part that identifies a credential and leave the rest raw.
     */
    static String titleFrom(String text) {
        String line = Redactor.redact(text.trim().split("\n", 2)[0].trim()).trim();
        return line.length() <= 60 ? line : line.substring(0, 59).trim() + "\u2026";
    }

    /** A title as it is stored or shown (the host's, the agent's or one made here): the app's text redaction over it. */
    static String shownTitle(String title) { return title == null || title.isEmpty() ? "" : Redactor.redact(title); }

    synchronized String clientId() { return clientId; }

    /**
     * The phone is paired with the device {@code pin}. When that is not the device these records were made for, what they say about sessions
     * (the highest event shown, when opened, titles) belongs to another device's sessions and is dropped: the ids mean nothing here. A
     * waiting create request is kept, with its own pin, for the user to decide. Returns true if records were dropped.
     */
    synchronized boolean bindDevice(String pin) {
        if (pin == null || pin.equals(device)) return false;
        boolean other = device != null;
        device = pin;
        if (other) { sessions.clear(); titles.clear(); pads.clear(); blank.clear(); mine.clear(); }
        save();
        return other;
    }

    static String key(String backend, String sessionId) { return backend + "/" + sessionId; }

    /** What the phone knows of a session, or null if it never showed it. */
    synchronized Local get(String key) { return sessions.get(key); }

    /** The highest event of the session the phone has shown; only ever grows. */
    synchronized void seen(String key, long seq) {
        Local before = sessions.get(key);
        long was = before == null ? 0 : before.seen;
        if (before != null && seq <= was) return;
        sessions.put(key, new Local(Math.max(seq, was), before == null ? 0 : before.actionMillis, before == null ? 0 : before.openedMillis));
        save();
    }

    /** The user opened the session's screen. */
    synchronized void opened(String key, long nowMillis) {
        Local before = sessions.get(key);
        sessions.put(key, new Local(before == null ? 0 : before.seen, before == null ? 0 : before.actionMillis, nowMillis));
        save();
    }

    /** The user did something to the session: sent a message, answered, stopped it, changed a setting, opened its result. */
    synchronized void acted(String key, long nowMillis) {
        Local before = sessions.get(key);
        sessions.put(key, new Local(before == null ? 0 : before.seen, nowMillis, before == null ? nowMillis : before.openedMillis));
        save();
    }

    synchronized void forget(String key) {
        boolean changed = sessions.remove(key) != null;
        if (titles.remove(key) != null) changed = true;
        if (pads.remove(key) != null) changed = true;
        if (blank.remove(key) != null) changed = true;
        if (changed) save();
    }

    /** "New task" made this session with no message: it stays on the list below until a message is sent or the empty session is discarded. */
    synchronized void markBlank(String key, long nowMillis) {
        if (blank.containsKey(key)) return;
        blank.put(key, nowMillis);
        save();
    }

    /** The session has a message (or is gone): it is no longer an empty one. */
    synchronized void clearBlank(String key) {
        if (blank.remove(key) != null) save();
    }

    synchronized boolean isBlank(String key) { return blank.containsKey(key); }

    /** The keys of the empty sessions made at or before {@code beforeMillis}. */
    synchronized List<String> blankMadeBefore(long beforeMillis) {
        List<String> out = new ArrayList<>();
        for (Map.Entry<String, Long> entry : blank.entrySet()) if (entry.getValue() <= beforeMillis) out.add(entry.getKey());
        return out;
    }

    /** A title this phone made from the first prompt, for a session the agent has not titled; empty if none. */
    synchronized String title(String key) { String t = titles.get(key); return t == null ? "" : t; }

    synchronized void setTitle(String key, String title) {
        String clean = shownTitle(title);
        if (clean.isEmpty() || clean.equals(titles.get(key))) return;
        titles.put(key, clean);
        save();
    }

    /** What the task was sent (null if it got no preferences, or was not made by this phone). */
    synchronized Pad pad(String key) { return pads.get(key); }

    /** This phone created the task {@code key}. */
    synchronized void markMine(String key) { if (key != null && mine.add(key)) save(); }

    synchronized boolean isMine(String key) { return mine.contains(key); }

    /** The task was made with these preferences; {@code owed}: the note has not gone yet (no first message). */
    synchronized void setPad(String key, String text, boolean owed) {
        Pad before = pads.get(key);
        if (text == null || text.isEmpty() || before != null) return; // the first record of a task stays: a repeated create step changes nothing
        pads.put(key, new Pad(text, owed));
        save();
    }

    /** The note went with a message. */
    synchronized void padSent(String key) {
        Pad before = pads.get(key);
        if (before == null || !before.owed) return;
        pads.put(key, new Pad(before.text, false));
        save();
    }

    /** The host said the agent restarted without the conversation's memory: the note goes with the next message. Kept on disk, so a restart of the app cannot lose it. */
    synchronized void markOwed(String key) {
        Pad before = pads.get(key);
        if (before == null || before.owed) return;
        pads.put(key, new Pad(before.text, true));
        save();
    }

    synchronized PendingCreate pendingCreate() { return pending; }

    synchronized boolean setPendingCreate(PendingCreate value) {
        PendingCreate before = pending;
        pending = value;
        if (save()) return true;
        pending = before;
        return false;
    }

    synchronized void clearPendingCreate() {
        if (pending == null) return;
        pending = null;
        save();
    }

    // --- the text ------------------------------------------------------------------------------------------------------

    private void load() {
        String text = store.get();
        if (text == null || text.isEmpty()) return;
        Object parsed;
        try { parsed = Json.parse(text); } catch (IllegalArgumentException damaged) { return; }
        Map<String, Object> root = AcpValues.map(parsed);
        String id = AcpValues.str(root, "client_id");
        if (id.matches("[A-Za-z0-9_-]{16,64}")) clientId = id;
        device = AcpValues.strOrNull(root, "device");
        for (Map.Entry<String, Object> entry : AcpValues.map(root, "sessions").entrySet()) {
            Map<String, Object> one = AcpValues.map(entry.getValue());
            sessions.put(entry.getKey(), new Local(AcpValues.lng(one, "seen", 0), AcpValues.lng(one, "action", 0), AcpValues.lng(one, "opened", 0)));
        }
        for (Map.Entry<String, Object> entry : AcpValues.map(root, "titles").entrySet()) if (entry.getValue() instanceof String) titles.put(entry.getKey(), shownTitle((String) entry.getValue()));
        Map<String, Object> create = AcpValues.map(root, "pending_create");
        if (!create.isEmpty() && !AcpValues.str(create, "key").isEmpty()) {
            pending = new PendingCreate(AcpValues.str(create, "key"), AcpValues.str(create, "backend"), AcpValues.str(create, "harness"), shownTitle(AcpValues.str(create, "title")),
                AcpValues.str(create, "prompt"), AcpValues.str(create, "prompt_id"), AcpValues.map(create, "config"), AcpValues.lng(create, "since", 0), AcpValues.strOrNull(create, "session"), AcpValues.strOrNull(create, "pin"), AcpValues.str(create, "pad"),
                AcpValues.bool(create, "continue_native", false));
        }
        for (Map.Entry<String, Object> entry : AcpValues.map(root, "blank").entrySet()) if (entry.getValue() instanceof Number) blank.put(entry.getKey(), ((Number) entry.getValue()).longValue());
        for (Object key : AcpValues.list(root, "mine")) if (key instanceof String) mine.add((String) key);
        for (Map.Entry<String, Object> entry : AcpValues.map(root, "pads").entrySet()) {
            Map<String, Object> one = AcpValues.map(entry.getValue());
            if (!AcpValues.str(one, "text").isEmpty()) pads.put(entry.getKey(), new Pad(AcpValues.str(one, "text"), AcpValues.bool(one, "owed", false)));
        }
    }

    private boolean save() {
        prune();
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("version", 1);
        root.put("client_id", clientId);
        if (device != null) root.put("device", device);
        Map<String, Object> out = new LinkedHashMap<>();
        for (Map.Entry<String, Local> entry : sessions.entrySet()) {
            out.put(entry.getKey(), AcpValues.object("seen", entry.getValue().seen, "action", entry.getValue().actionMillis, "opened", entry.getValue().openedMillis));
        }
        root.put("sessions", out);
        root.put("titles", new LinkedHashMap<String, Object>(titles));
        Map<String, Object> padsOut = new LinkedHashMap<>();
        for (Map.Entry<String, Pad> entry : pads.entrySet()) padsOut.put(entry.getKey(), AcpValues.object("text", entry.getValue().text, "owed", entry.getValue().owed));
        root.put("pads", padsOut);
        root.put("mine", new ArrayList<Object>(mine));
        Map<String, Object> blankOut = new LinkedHashMap<>();
        for (Map.Entry<String, Long> entry : blank.entrySet()) blankOut.put(entry.getKey(), entry.getValue());
        root.put("blank", blankOut);
        if (pending != null) {
            Map<String, Object> create = AcpValues.object("key", pending.key, "backend", pending.backend, "harness", pending.harness, "title", pending.title,
                "prompt", pending.prompt, "prompt_id", pending.promptId, "config", pending.config == null ? new HashMap<String, Object>() : pending.config,
                "since", pending.sinceMillis);
            if (pending.pin != null) create.put("pin", pending.pin);
            if (!pending.pad.isEmpty()) create.put("pad", pending.pad);
            if (pending.continueNative) create.put("continue_native", Boolean.TRUE);
            if (pending.sessionId != null) create.put("session", pending.sessionId);
            root.put("pending_create", create);
        }
        return store.put(Json.write(root));
    }

    /** Old and surplus entries go (the host's list is the truth; this only decides what looks unopened). */
    private void prune() {
        while (pads.size() > MAX_SESSIONS) pads.remove(pads.keySet().iterator().next()); // the oldest first
        while (blank.size() > MAX_SESSIONS) blank.remove(blank.keySet().iterator().next());
        while (mine.size() > MAX_SESSIONS) mine.remove(mine.iterator().next());
        if (sessions.size() <= MAX_SESSIONS) return;
        List<Map.Entry<String, Local>> all = new ArrayList<>(sessions.entrySet());
        Collections.sort(all, new Comparator<Map.Entry<String, Local>>() {
            @Override public int compare(Map.Entry<String, Local> a, Map.Entry<String, Local> b) {
                return Long.compare(Math.max(b.getValue().actionMillis, b.getValue().openedMillis), Math.max(a.getValue().actionMillis, a.getValue().openedMillis));
            }
        });
        for (int i = MAX_SESSIONS; i < all.size(); i++) { sessions.remove(all.get(i).getKey()); titles.remove(all.get(i).getKey()); pads.remove(all.get(i).getKey()); }
    }
}
