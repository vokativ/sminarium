package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.SharedPreferences;

import java.io.IOException;
import java.io.OutputStream;
import java.util.List;
import java.util.Map;

/**
 * The process-wide pieces of the ACP screens: what this phone keeps ({@link AcpRecords} over private preferences), the per-backend
 * {@link AcpLink} over the app's one {@link Link}, and the timelines already built, so leaving a session and coming back shows it at once and
 * continues from its cursor. A timeline that is not here (the process was killed) is built again from the host's transcript.
 */
final class AcpApp {
    private static final String PREFS = "phone_acp";
    private static AcpRecords records;
    /** The sessions whose timeline is kept for a quick return (the least recently opened go first; the screen holds its own while it is open). */
    static final int MAX_TIMELINES = 4, MAX_SNAPSHOTS = 16;
    private static final AcpCache<AcpTimeline> TIMELINES = new AcpCache<>(MAX_TIMELINES);
    private static final AcpCache<Map<String, Object>> SNAPSHOTS = new AcpCache<>(MAX_SNAPSHOTS);
    /** What this process has sent into running turns, per session: it outlives a session screen that is recreated, so a late answer is still handled. */
    private static final AcpCache<AcpSteering> STEERING = new AcpCache<>(16);
    /** The setting saves of each session: one ordered queue per session for the whole process, so a save outlives its screen and a screen opened again waits for it. Few and small, so kept. */
    private static final Map<String, AcpSettingSaves> SAVES = new java.util.HashMap<>();

    private static String carried;

    private AcpApp() { }

    /** A line for the board to show once, left by the screen that was closed (what became of a delete). */
    static synchronized void carryNotice(String text) { carried = text; }

    static synchronized String takeNotice() { String text = carried; carried = null; return text; }

    static synchronized AcpRecords records(Context context) {
        if (records == null) {
            final SharedPreferences kept = context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            records = new AcpRecords(new AcpRecords.Store() {
                @Override public String get() { return kept.getString("records", null); }

                @Override public boolean put(String json) { return kept.edit().putString("records", json).commit(); }
            });
        }
        bindPairing(context);
        return records;
    }

    private static AcpAsksLog asksLog;

    /** The shadow review's taps (docs/ACP.md 8A): content-free, on this phone only, in the same private preferences under their own key. */
    static synchronized AcpAsksLog asksLog(Context context) {
        if (asksLog == null) {
            final SharedPreferences kept = context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            asksLog = new AcpAsksLog(new AcpAsksLog.Store() {
                @Override public String get() { return kept.getString("asks_taps", null); }

                @Override public boolean put(String json) { return kept.edit().putString("asks_taps", json).commit(); }
            });
        }
        return asksLog;
    }

    /** Private preferences: per paired device, backend and agent, the newest task time (host Unix seconds) this phone has seen (issue #110). */
    private static final String LAST_TASKS = "phone_last_task";

    /** The newest task times this phone kept for these agents of the paired device's {@code backend}, by agent; empty when unpaired. */
    static Map<String, Double> lastTasks(Context context, String backend, java.util.Collection<String> harnesses) {
        Map<String, Double> out = new java.util.HashMap<>();
        String pin = pin(context);
        if (pin == null) return out;
        SharedPreferences kept = context.getApplicationContext().getSharedPreferences(LAST_TASKS, Context.MODE_PRIVATE);
        for (String harness : harnesses) {
            long at = kept.getLong(pin + "/" + backend + "/" + harness, 0);
            if (at > 0) out.put(harness, (double) at);
        }
        return out;
    }

    /** Keeps the newest task time per agent (a later one only), for the paired device; nothing when unpaired. Called with what a list showed and before a delete. */
    static synchronized void keepLastTasks(Context context, String backend, Map<String, Double> times) { // one writer at a time: a time never moves back
        String pin = pin(context);
        if (pin == null || times.isEmpty()) return;
        SharedPreferences kept = context.getApplicationContext().getSharedPreferences(LAST_TASKS, Context.MODE_PRIVATE);
        SharedPreferences.Editor edit = kept.edit();
        for (Map.Entry<String, Double> entry : times.entrySet()) {
            String key = pin + "/" + backend + "/" + entry.getKey();
            if (entry.getValue().longValue() > kept.getLong(key, 0)) edit.putLong(key, entry.getValue().longValue());
        }
        edit.apply();
    }

    /** As {@link #keepLastTasks} for one session (a list entry or a snapshot), before it is deleted. */
    static void keepLastTask(Context context, String backend, Map<String, Object> session) {
        double at = AcpLastTask.turnTime(session);
        String harness = AcpValues.str(session, "harness");
        if (at > 0 && !harness.isEmpty()) keepLastTasks(context, backend, java.util.Collections.singletonMap(harness, at));
    }

    private static Preferences preferences;

    /**
     * "How I like to work": the one global list, kept in a file outside backup (the text goes to agents' companies, so it is not copied to a
     * new phone by the system either). Written to a temporary file and moved over the old one.
     */
    static synchronized Preferences preferences(Context context) {
        if (preferences == null) {
            final java.io.File file = new java.io.File(context.getApplicationContext().getNoBackupFilesDir(), "preferences.json");
            preferences = new Preferences(new Preferences.Store() {
                @Override public String get() {
                    try { return file.isFile() ? new String(java.nio.file.Files.readAllBytes(file.toPath()), java.nio.charset.StandardCharsets.UTF_8) : null; } catch (IOException unreadable) { return null; }
                }

                @Override public boolean put(String json) {
                    java.io.File temporary = new java.io.File(file.getPath() + ".tmp");
                    try {
                        java.nio.file.Files.write(temporary.toPath(), json.getBytes(java.nio.charset.StandardCharsets.UTF_8));
                        java.nio.file.Files.move(temporary.toPath(), file.toPath(), java.nio.file.StandardCopyOption.REPLACE_EXISTING, java.nio.file.StandardCopyOption.ATOMIC_MOVE);
                        return true;
                    } catch (IOException failed) {
                        temporary.delete();
                        return false;
                    }
                }
            });
        }
        return preferences;
    }

    /** The pin of the device this phone is paired with, or null if unpaired (or the link cannot start). */
    static String pin(Context context) {
        try {
            PhoneLink.Pairing pairing = Link.App.get(context).paired();
            return pairing == null ? null : pairing.devicePin;
        } catch (IOException none) {
            return null;
        }
    }

    /** The name of the home device this phone is paired with (pass it to {@link AcpWording}, which calls {@link Wording#spare}); null if unpaired or the link cannot start. */
    static String deviceName(Context context) {
        try {
            PhoneLink.Pairing pairing = Link.App.get(context).paired();
            return pairing == null ? null : pairing.deviceName;
        } catch (IOException none) {
            return null;
        }
    }

    /** Pairing with another device makes everything kept about the old one's sessions (records, timelines, snapshots) meaningless: dropped, never mixed. */
    private static void bindPairing(Context context) {
        if (records.bindDevice(pin(context))) {
            TIMELINES.clear();
            SNAPSHOTS.clear();
            STEERING.clear();
        }
    }

    /** The calls to one backend over the app's link (the real one, or a scripted one in a test run). */
    static AcpLink link(Context context, String backend) throws IOException {
        final Link link = Link.App.get(context);
        return new AcpLink(new AcpLink.Transport() {
            @Override public PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException { return link.call(method, path, body, idempotencyKey); }

            @Override public int download(String path, OutputStream sink) throws IOException { return link.download(path, sink); }
        }, backend, records(context).clientId());
    }

    /** The backends the device offers (GET /gw/v1/info), or the app alone if it does not say. */
    static List<AcpBackends.Backend> backends(Context context) {
        try {
            PhoneLink.Reply reply = Link.App.get(context).call("GET", "/gw/v1/info", null);
            if (reply.status == 200) return offered(AcpBackends.parse(AcpValues.map(Json.parse(reply.text()))));
        } catch (IOException | IllegalArgumentException unavailable) {
            // the screens treat "no answer" as the app backend alone and say what they could not reach
        }
        return AcpBackends.parse(null);
    }

    /** Linux mode is not offered to users for now ({@link LinuxMode#OFFERED}): no screen sees its backend, so none has a choice, a note or a label for it. */
    private static List<AcpBackends.Backend> offered(List<AcpBackends.Backend> all) {
        if (LinuxMode.OFFERED) return all;
        List<AcpBackends.Backend> out = new java.util.ArrayList<>();
        for (AcpBackends.Backend backend : all) if (!backend.isVm()) out.add(backend);
        return out.isEmpty() ? AcpBackends.parse(null) : out;
    }

    static synchronized AcpTimeline timeline(String key) {
        AcpTimeline timeline = TIMELINES.get(key);
        if (timeline == null) { timeline = new AcpTimeline(); TIMELINES.put(key, timeline); }
        return timeline;
    }

    /**
     * The turn's last agent message and its links, bounded, from the timeline this process holds for {@code key}; null when it holds none (the process was killed) or no answer is
     * in it. The Files screen reads this instead of being sent the text in an Intent: Binder's transaction buffer is about 1 MB for the whole process.
     */
    static synchronized AcpPointed.Turn lastTurn(String key) {
        AcpTimeline timeline = TIMELINES.get(key);
        if (timeline == null) return null;
        for (int i = timeline.items.size() - 1; i >= 0; i--) {
            AcpTimeline.Item item = timeline.items.get(i);
            if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).kind == AcpTimeline.AGENT) return AcpPointed.turn(((AcpTimeline.Text) item).text, ((AcpTimeline.Text) item).links);
        }
        return null;
    }

    static synchronized AcpSteering steering(String key) {
        AcpSteering steering = STEERING.get(key);
        if (steering == null) { steering = new AcpSteering(); STEERING.put(key, steering); }
        return steering;
    }

    static synchronized AcpSettingSaves saves(String key) {
        AcpSettingSaves saves = SAVES.get(key);
        if (saves == null) { saves = new AcpSettingSaves(); SAVES.put(key, saves); }
        return saves;
    }

    static synchronized void dropTimeline(String key) {
        TIMELINES.remove(key);
        STEERING.remove(key);
        SNAPSHOTS.remove(key);
    }

    static synchronized void snapshot(String key, Map<String, Object> snapshot) { SNAPSHOTS.put(key, snapshot); }

    static synchronized Map<String, Object> snapshot(String key) { return SNAPSHOTS.get(key); }

    /** This phone's name for the host's "controller" field: its model. */
    static String phoneName() {
        String model = android.os.Build.MODEL;
        return model == null || model.trim().isEmpty() ? Wording.PHONE_NAME_FALLBACK : model.trim();
    }
}
