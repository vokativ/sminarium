package com.vokativ.phoneagent.authlab;

import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * The one writer of a session's files under files/sessions/<id>/ (backlog §9.6). Every change to status.json goes
 * through this object's lock, and every publication is atomic (temporary file, sync, rename). The terminal state is
 * published last, by seal(); after that the status no longer changes, so a client that stops polling at "exited" or
 * "failed" never reads a partial result.
 *
 *   output.log  child output (terminal bytes for pty sessions), redacted (Redactor), complete lines only, appended by the
 *               session's output thread
 *   screen.txt  output with terminal escapes removed
 *   status.json state, exit code, sign-in links/codes seen, task result
 *   input       bytes appended here are written to the child's stdin; emptied when the session ends
 */
final class SessionStore {
    final String id;
    final File dir, output, screen, input;
    private final File sessions, statusFile;
    private final JSONObject status = new JSONObject();
    private boolean sealed;

    private SessionStore(File sessions, String id) throws IOException {
        this.sessions = sessions; this.id = id;
        dir = directory(new File(sessions, id));
        output = new File(dir, "output.log"); screen = new File(dir, "screen.txt");
        statusFile = new File(dir, "status.json"); input = new File(dir, "input");
    }

    /** Creates the session directory with an empty input file. The session is announced by announce(). */
    static SessionStore create(File filesDir, String id) throws IOException {
        File sessions = directory(new File(filesDir, "sessions"));
        // Pasted sign-in codes must not outlive their session, even if the app died before clearing them.
        File[] previous = sessions.listFiles();
        if (previous != null) for (File old : previous) {
            File stale = new File(old, "input");
            if (stale.isFile() && stale.length() > 0) write(stale, new byte[0]);
        }
        SessionStore store = new SessionStore(sessions, id);
        write(store.input, new byte[0]);
        return store;
    }

    /** Publishes the status, then points files/sessions/latest at this session, so latest never names a session without a status. */
    synchronized void announce() throws Exception {
        publish();
        write(new File(sessions, "latest"), id.getBytes(StandardCharsets.UTF_8));
    }

    /** Ignored once sealed. Returns this store, so calls chain like JSONObject.put. */
    synchronized SessionStore put(String key, Object value) throws Exception {
        if (!sealed) status.put(key, value);
        return this;
    }

    synchronized boolean has(String key) { return status.has(key); }
    synchronized boolean optBoolean(String key) { return status.optBoolean(key); }
    synchronized String optString(String key, String fallback) { return status.optString(key, fallback); }
    synchronized Object opt(String key) { return status.opt(key); }

    /** Records processes that outlived a sweep; any survivor makes the session unclean. */
    synchronized void addSurvivors(List<Integer> survivors) throws Exception {
        if (sealed || survivors.isEmpty()) return;
        JSONArray all = status.optJSONArray("surviving_processes");
        if (all == null) status.put("surviving_processes", all = new JSONArray());
        for (int pid : survivors) all.put(pid);
    }

    /** Writes status.json atomically. Ignored once sealed. */
    synchronized void publish() throws Exception {
        if (!sealed) write(statusFile, (status.toString(2) + "\n").getBytes(StandardCharsets.UTF_8));
    }

    /** Sets the terminal state and finish time, publishes, and freezes the status. */
    synchronized void seal(String state) throws Exception {
        if (sealed) return;
        status.put("state", state).put("finished_utc", now());
        publish();
        sealed = true;
    }

    synchronized void writeScreen(String plain) throws IOException { write(screen, plain.getBytes(StandardCharsets.UTF_8)); }

    private final Object inputLock = new Object();
    private volatile boolean inputClosed;

    void appendInput(String line) throws IOException {
        synchronized (inputLock) {
            if (inputClosed || sealed) throw new IOException("session input is closed");
            try (FileOutputStream out = new FileOutputStream(input, true)) {
                out.write(line.getBytes(StandardCharsets.UTF_8));
                out.getFD().sync();
            }
        }
    }

    void clearInput() throws IOException {
        synchronized (inputLock) {
            inputClosed = true;
            write(input, new byte[0]);
        }
    }

    OutputStream appendOutput() throws IOException { return new FileOutputStream(output, true); }

    /** For a request that failed before a session existed. */
    static void writeLastError(File filesDir, String action, String harness, Exception error) throws Exception {
        File sessions = directory(new File(filesDir, "sessions"));
        write(new File(sessions, "last-error.json"), new JSONObject().put("action", action).put("harness", harness)
            .put("error", String.valueOf(error)).put("time_utc", now()).toString(2).getBytes(StandardCharsets.UTF_8));
    }

    /**
     * At app start, no session of this instance exists yet: a status without a terminal state belongs to a session whose
     * app process died (force-stop, crash, low-memory kill). Seals each as "failed", so a client polling it stops.
     * Returns the ids it closed.
     */
    static List<String> closeOrphans(File filesDir) throws Exception {
        List<String> closed = new ArrayList<>();
        File[] all = directory(new File(filesDir, "sessions")).listFiles();
        if (all != null) for (File dir : all) {
            File file = new File(dir, "status.json");
            if (!file.isFile()) continue;
            JSONObject status;
            try { status = new JSONObject(new String(readLimited(file, 1 << 20), StandardCharsets.UTF_8)); } catch (Exception unreadable) { continue; }
            String state = status.optString("state");
            if (state.equals("exited") || state.equals("failed")) continue;
            status.put("state", "failed").put("error", "app process ended during the session (state was " + state + ")")
                .put("finished_utc", now());
            write(file, (status.toString(2) + "\n").getBytes(StandardCharsets.UTF_8));
            closed.add(dir.getName());
        }
        return closed;
    }

    /** Result of the startup sweep (backlog §9.3), replaced at every app start. */
    static void writeStartupSweep(File filesDir, JSONObject result) throws Exception {
        File sessions = directory(new File(filesDir, "sessions"));
        write(new File(sessions, "startup-sweep.json"), result.put("time_utc", now()).toString(2).getBytes(StandardCharsets.UTF_8));
    }

    static String now() {
        SimpleDateFormat format = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return format.format(new Date());
    }
}
