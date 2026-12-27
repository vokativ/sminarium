package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The shadow review's local record of where the asks flag (docs/ACP.md section 8A) and the user disagreed: a tap on "You missed one" (a Done row the
 * flag left alone) or on "This didn't need me" (a row the flag marked), one entry per turn. An entry holds the session key, the turn's seq, the kind
 * of tap, the flag and the NAMES of the rules that fired, the harness, the backend and the time: no title, no message text, nothing the agent said.
 * Kept in one JSON text in a {@link Store} on this phone only; nothing is sent anywhere. Plain Java, no Android classes.
 */
final class AcpAsksLog {
    interface Store {
        String get();

        boolean put(String json);
    }

    /** The user said the host's flag left out a turn that was waiting for them. */
    static final String MISSED = "missed";
    /** The user said a flagged turn was not waiting for them. */
    static final String UNNEEDED = "unneeded";
    static final int MAX_TAPS = 500;

    /** One tap. */
    static final class Tap {
        final String key, kind, asks, signals, harness, backend;
        final long seq, millis;

        Tap(String key, long seq, String kind, String asks, String signals, String harness, String backend, long millis) {
            this.key = key; this.seq = seq; this.kind = kind; this.asks = asks; this.signals = signals; this.harness = harness; this.backend = backend; this.millis = millis;
        }
    }

    private final Store store;
    private final List<Tap> taps = new ArrayList<>();

    AcpAsksLog(Store store) {
        this.store = store;
        load();
    }

    /**
     * Which tap a row offers, or null for none: "missed" on a finished Done row the host classified and did not flag, "unneeded" on any row the host
     * flagged (it is in Done while the switch is off, in Needs you when it is on). A one-shot task and a row of a host that never classified it offer none.
     */
    static String tapFor(AcpBoard.Row row) {
        if (row.legacy || !row.classified) return null;
        boolean finishedDone = row.group == AcpBoard.Group.DONE && row.reason == AcpBoard.Reason.FINISHED;
        boolean promoted = row.group == AcpBoard.Group.NEEDS_YOU && (row.reason == AcpBoard.Reason.ASKED || row.reason == AcpBoard.Reason.MAYBE_WAITING);
        if (!finishedDone && !promoted) return null; // a running or protocol row carries the PREVIOUS turn's flag: no tap for it
        if (!row.asks.isEmpty()) return UNNEEDED;
        return finishedDone ? MISSED : null;
    }

    /** Records the tap the row offers (a second tap on the same turn replaces the first). Returns the kind, or null when the row offers none or the phone could not save it. */
    synchronized String tap(AcpBoard.Row row, long nowMillis) {
        String kind = tapFor(row);
        if (kind == null) return null;
        List<Tap> before = new ArrayList<>(taps);
        for (int i = 0; i < taps.size(); i++) if (taps.get(i).key.equals(row.key) && taps.get(i).seq == row.turnSeq) { taps.remove(i); break; }
        taps.add(new Tap(row.key, row.turnSeq, kind, row.asks, row.asksSignals, row.harness, row.backend, nowMillis));
        while (taps.size() > MAX_TAPS) taps.remove(0);
        if (save()) return kind;
        taps.clear();
        taps.addAll(before);
        return null;
    }

    /** The seq of the newest turn of the session the user marked "this didn't need me" (0 if none): a board with the promotion on returns that turn to Done. */
    synchronized long dismissedSeq(String key) {
        long found = 0;
        for (Tap tap : taps) if (tap.key.equals(key) && UNNEEDED.equals(tap.kind)) found = Math.max(found, tap.seq);
        return found;
    }

    synchronized List<Tap> taps() { return new ArrayList<>(taps); }

    /** Counts of the taps: {@code missed}, {@code unneeded:question}, {@code unneeded:maybe}, for the review. */
    synchronized Map<String, Integer> counts() {
        Map<String, Integer> out = new LinkedHashMap<>();
        for (Tap tap : taps) {
            String name = MISSED.equals(tap.kind) ? MISSED : UNNEEDED + ":" + tap.asks;
            Integer was = out.get(name);
            out.put(name, was == null ? 1 : was + 1);
        }
        return out;
    }

    private void load() {
        String text = store.get();
        if (text == null || text.isEmpty()) return;
        Object parsed;
        try { parsed = Json.parse(text); } catch (IllegalArgumentException damaged) { return; }
        for (Object entry : AcpValues.list(AcpValues.map(parsed), "taps")) {
            Map<String, Object> one = AcpValues.map(entry);
            String kind = AcpValues.str(one, "kind");
            if (AcpValues.str(one, "key").isEmpty() || !(MISSED.equals(kind) || UNNEEDED.equals(kind))) continue;
            taps.add(new Tap(AcpValues.str(one, "key"), AcpValues.lng(one, "seq", 0), kind, AcpValues.str(one, "asks"), AcpValues.str(one, "signals"),
                AcpValues.str(one, "harness"), AcpValues.str(one, "backend"), AcpValues.lng(one, "t", 0)));
        }
        while (taps.size() > MAX_TAPS) taps.remove(0);
    }

    private boolean save() {
        List<Object> out = new ArrayList<>();
        for (Tap tap : taps) {
            out.add(AcpValues.object("key", tap.key, "seq", tap.seq, "kind", tap.kind, "asks", tap.asks, "signals", tap.signals, "harness", tap.harness,
                "backend", tap.backend, "t", tap.millis));
        }
        return store.put(Json.write(AcpValues.object("version", 1, "taps", out)));
    }
}
