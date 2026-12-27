package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.regex.Pattern;

/**
 * The copies of the agent's files kept on the phone for opening and sharing (docs/ACP_CLIENT.md "Opening what the agent made"): one folder per copy,
 * {@code <root>/<token>/}, holding {@code data} (the file, there only once it is complete) and {@code meta} (backend, session, the file's key, its
 * display name and when it was made). The token is 128 random bits, bound to the backend and the session in {@code meta}; it is the only thing a
 * content address carries, never a path, so {@link AcpOutputsProvider} can serve nothing but a complete copy this class made. A copy expires after
 * 24 hours; the folder holds at most 256 MiB (oldest first, the newest copy always stays); a task's copies go when the task is deleted, all of them
 * when the phone unpairs (or the device refuses it), and the expired ones at app start and then at the next copy made or opened, at most every ten minutes. Plain Java over {@link File}; the workstation checks it with a fake clock.
 */
final class AcpOutputsCache {
    static final long TTL_MILLIS = 24L * 60 * 60 * 1000, CAP_BYTES = 256L << 20, STRAY_MILLIS = 60L * 60 * 1000;
    /** The expired copies are swept while the app runs too, at most this often, on the next copy made or opened. */
    static final long SWEEP_MILLIS = 10L * 60 * 1000;
    private static final Pattern TOKEN = Pattern.compile("[0-9a-f]{32}");
    private static final String DATA = "data", PART = "data.part", META = "meta", META_TMP = "meta.tmp", VERSION = "outputs-2";

    interface Clock { long now(); }

    /** A complete copy. */
    static final class Copy {
        final String token, backend, session, key, name, pin;
        final long created;
        final File file;

        Copy(String token, String backend, String session, String key, String name, String pin, long created, File file) {
            this.token = token; this.backend = backend; this.session = session; this.key = key; this.name = name; this.pin = pin; this.created = created; this.file = file;
        }

        long size() { return file.length(); }
    }

    /** A copy being written: write to {@link #part}, then {@link #commit}. */
    static final class Pending {
        final String token, backend, session, key, name, pin;
        final long created;
        final File dir, part;

        Pending(String token, String backend, String session, String key, String name, String pin, long created, File dir) {
            this.token = token; this.backend = backend; this.session = session; this.key = key; this.name = name; this.pin = pin; this.created = created;
            this.dir = dir; this.part = new File(dir, PART);
        }
    }

    private final File root;
    private final Clock clock;
    private final SecureRandom random = new SecureRandom();
    private long swept = Long.MIN_VALUE;

    AcpOutputsCache(File root, Clock clock) { this.root = root; this.clock = clock; }

    static boolean validToken(String token) { return token != null && TOKEN.matcher(token).matches(); }

    /**
     * Starts a copy: makes its folder and its record; the caller writes {@link Pending#part} and calls {@link #commit}, or {@link #abort}. {@code pin} is the pairing's device pin:
     * a copy belongs to the pairing it was fetched under and is served only while that pairing is the phone's live one ({@link #servable}).
     */
    synchronized Pending begin(String backend, String session, String key, String displayName, String pin) throws IOException {
        sweepIfDue();
        if (!root.isDirectory() && !root.mkdirs() && !root.isDirectory()) throw new IOException("cannot make " + root);
        byte[] raw = new byte[16];
        random.nextBytes(raw);
        StringBuilder token = new StringBuilder();
        for (byte b : raw) token.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
        File dir = new File(root, token.toString());
        if (!dir.mkdir()) throw new IOException("cannot make " + dir);
        long now = clock.now();
        String name = AcpFileTypes.cleanName(displayName);
        Pending pending = new Pending(token.toString(), backend, session, key, name, pin, now, dir);
        writeRecord(pending, pin);
        return pending;
    }

    /** The record of {@code pending} with {@code pin}, written through a temporary file; the folder goes when it cannot be written. */
    private void writeRecord(Pending pending, String pin) throws IOException {
        String text = VERSION + "\n" + encode(pending.backend) + "\n" + encode(pending.session) + "\n" + encode(pending.key) + "\n" + encode(pending.name) + "\n" + pending.created + "\n" + encode(pin) + "\n";
        File tmp = new File(pending.dir, META_TMP);
        java.nio.file.Files.write(tmp.toPath(), text.getBytes(StandardCharsets.UTF_8));
        if (!tmp.renameTo(new File(pending.dir, META))) { deleteTree(pending.dir); throw new IOException("cannot write the record"); }
    }

    /** The copy is complete: it becomes visible, and the cap is applied (never to this copy). It keeps the pin it was begun with. */
    synchronized Copy commit(Pending pending) throws IOException { return commit(pending, pending.pin); }

    /**
     * The copy is complete and now bound to {@code pin}: the device pin of the pairing that authenticated the download, learned after the successful reply (see
     * {@link PhoneLink#boundPin}), not the one that was live when the request began. The record is rewritten with it before the data becomes visible.
     */
    synchronized Copy commit(Pending pending, String pin) throws IOException {
        if (!pin.equals(pending.pin)) writeRecord(pending, pin);
        File data = new File(pending.dir, DATA);
        if (!pending.part.renameTo(data)) { deleteTree(pending.dir); throw new IOException("cannot finish the copy"); }
        enforceCap(pending.token);
        return new Copy(pending.token, pending.backend, pending.session, pending.key, pending.name, pin, pending.created, data);
    }

    synchronized void abort(Pending pending) { deleteTree(pending.dir); }

    /** The copy a content address names, if it is complete, whole and not expired; an expired one is deleted. Null otherwise. */
    synchronized Copy open(String token) {
        sweepIfDue();
        if (!validToken(token)) return null;
        Copy copy = read(new File(root, token));
        if (copy == null) return null;
        if (expired(copy)) { deleteTree(copy.file.getParentFile()); return null; }
        return copy;
    }

    /**
     * The copy a content address of {@link AcpOutputsProvider} names ({@code content://<authority>/<token>/<name>}, given as its path segments): the token, then at
     * most one more segment, the name the receiving app sees and nothing here reads. Null for any other shape, an unknown token, or a copy {@link #open} does not give.
     */
    Copy openAddress(List<String> segments) {
        if (segments == null || segments.isEmpty() || segments.size() > 2) return null;
        return open(segments.get(0));
    }

    /**
     * {@code copy} for saving or sharing under {@code shown}: the copy itself when it already has that name, else a copy of it made once under that name (kept under the key plus the name, so
     * the next export of the same picture under the same name finds it). A picture or a text kept once by its content is exported under the name of the page being looked at, not the one of
     * the page that happened to fetch it first; the record's name stays the one the provider serves ({@link #openAddress}).
     */
    synchronized Copy named(Copy copy, String shown) throws IOException {
        String clean = AcpFileTypes.cleanName(shown);
        if (clean.equals(copy.name)) return copy;
        String key = copy.key + "#" + clean;
        Copy known = find(copy.backend, copy.session, key);
        if (known != null && known.pin.equals(copy.pin) && known.file.length() == copy.file.length()) return known;
        Pending pending = begin(copy.backend, copy.session, key, clean, copy.pin);
        try {
            java.nio.file.Files.copy(copy.file.toPath(), pending.part.toPath(), java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            return commit(pending);
        } catch (IOException | RuntimeException failed) {
            abort(pending);
            throw failed;
        }
    }

    /**
     * Whether {@code copy} may be served now: only while {@code livePin} (the device pin of the phone's live, unrevoked pairing; null when there is none) is the pairing the copy was
     * fetched under. A copy of an old or revoked pairing is never served, whatever grant a receiving app still holds.
     */
    static boolean servable(Copy copy, String livePin) { return copy != null && livePin != null && !livePin.isEmpty() && livePin.equals(copy.pin); }

    /** Deletes every copy that does not belong to the pairing {@code livePin} (null: every copy); returns how many went. */
    synchronized int purgeOtherPairings(String livePin) {
        int gone = 0;
        File[] dirs = root.listFiles();
        if (dirs == null) return 0;
        for (File dir : dirs) {
            Record record = record(dir);
            if (livePin == null || record == null || !livePin.equals(record.pin)) { deleteTree(dir); gone++; }
        }
        return gone;
    }

    /**
     * What a screen may do with the copies now, and what is purged for it: LIVE keeps the copies of the live pairing {@code livePin} and deletes the others (true); GONE (no pairing, or the
     * device refused it) deletes every copy (false); UNANSWERED (restored from disk, the device has not answered it yet) denies access and deletes NOTHING (false): nobody has asked the
     * device yet, so neither the copies nor a download in flight are lost to a pairing that may well be fine.
     */
    synchronized boolean admit(PhoneLink.Standing standing, String livePin) {
        if (standing == PhoneLink.Standing.LIVE) { purgeOtherPairings(livePin); return true; }
        if (standing == PhoneLink.Standing.GONE) purgeBackend(null);
        return false;
    }

    /** Only reading is served. */
    static boolean readOnly(String mode) { return "r".equals(mode); }

    /** The columns a receiving app can ask for ({@code android.provider.OpenableColumns.DISPLAY_NAME} and {@code SIZE}). */
    static final String COLUMN_NAME = "_display_name", COLUMN_SIZE = "_size";

    /** The values of one row for {@code columns}: the display name is the copy's record's, the size the file's; a column nobody knows is null. */
    static Object[] row(Copy copy, String[] columns) {
        Object[] row = new Object[columns.length];
        for (int i = 0; i < columns.length; i++) {
            if (COLUMN_NAME.equals(columns[i])) row[i] = copy.name;
            else if (COLUMN_SIZE.equals(columns[i])) row[i] = copy.size();
        }
        return row;
    }

    /** The newest unexpired copy of this file of this task (what a phone with no connection can still open), or null. */
    synchronized Copy find(String backend, String session, String key) {
        sweepIfDue();
        Copy best = null;
        for (Copy copy : copies()) {
            if (!copy.backend.equals(backend) || !copy.session.equals(session) || !copy.key.equals(key) || expired(copy)) continue;
            if (best == null || copy.created > best.created) best = copy;
        }
        return best;
    }

    /**
     * {@link #purgeExpired} when {@link #SWEEP_MILLIS} have passed since the last sweep (or none ran in this process): a phone whose app stays alive for days drops an expired copy
     * the next time any copy is made or opened, not only at app start. A clock set back counts as due.
     */
    private void sweepIfDue() {
        long now = clock.now();
        if (swept != Long.MIN_VALUE && now >= swept && now - swept < SWEEP_MILLIS) return;
        swept = now;
        purgeExpired();
    }

    /** Deletes expired copies and the strays an interrupted download left; returns how many folders went. */
    synchronized int purgeExpired() {
        int gone = 0;
        File[] dirs = root.listFiles();
        if (dirs == null) return 0;
        long now = clock.now();
        for (File dir : dirs) {
            Copy copy = validToken(dir.getName()) ? read(dir) : null;
            boolean remove;
            if (copy != null) remove = expired(copy);
            else {
                long touched = Math.max(dir.lastModified(), new File(dir, PART).lastModified()); // a download in flight keeps growing its part file, not its folder
                remove = !validToken(dir.getName()) || !hasRecord(dir) || now - touched > STRAY_MILLIS || touched > now + STRAY_MILLIS;
            }
            if (remove) { deleteTree(dir); gone++; }
        }
        return gone;
    }

    /** The task was deleted (or its pairing ended): its copies go. */
    synchronized int purgeSession(String backend, String session) {
        int gone = 0;
        File[] dirs = root.listFiles();
        if (dirs == null) return 0;
        for (File dir : dirs) {
            Record record = record(dir);
            if (record != null && record.backend.equals(backend) && record.session.equals(session)) { deleteTree(dir); gone++; }
        }
        return gone;
    }

    /** The phone unpaired: every copy of that backend goes (a null backend: every copy). */
    synchronized int purgeBackend(String backend) {
        int gone = 0;
        File[] dirs = root.listFiles();
        if (dirs == null) return 0;
        for (File dir : dirs) {
            Record record = record(dir);
            if (backend == null || record == null || record.backend.equals(backend)) { deleteTree(dir); gone++; }
        }
        return gone;
    }

    /** Deletes the oldest complete copies until the rest fit in {@link #CAP_BYTES}; {@code keep} (a token, or null) is never deleted. Returns the bytes kept. */
    synchronized long enforceCap(String keep) {
        List<Copy> list = copies();
        Collections.sort(list, new Comparator<Copy>() {
            @Override public int compare(Copy a, Copy b) { return a.created != b.created ? (a.created < b.created ? -1 : 1) : a.token.compareTo(b.token); }
        });
        long total = 0;
        for (Copy copy : list) total += copy.size();
        for (Copy copy : list) {
            if (total <= CAP_BYTES) break;
            if (copy.token.equals(keep)) continue;
            total -= copy.size();
            deleteTree(copy.file.getParentFile());
        }
        return total;
    }

    synchronized List<Copy> copies() {
        List<Copy> out = new ArrayList<>();
        File[] dirs = root.listFiles();
        if (dirs == null) return out;
        for (File dir : dirs) {
            if (!validToken(dir.getName())) continue;
            Copy copy = read(dir);
            if (copy != null) out.add(copy);
        }
        return out;
    }

    private boolean expired(Copy copy) {
        long age = clock.now() - copy.created;
        return age >= TTL_MILLIS || age < -STRAY_MILLIS; // a clock set back far enough cannot keep a copy for ever
    }

    private static boolean hasRecord(File dir) { return new File(dir, META).isFile(); }

    private static final class Record {
        final String backend, session, key, name, pin;
        final long created;

        Record(String backend, String session, String key, String name, String pin, long created) {
            this.backend = backend; this.session = session; this.key = key; this.name = name; this.pin = pin; this.created = created;
        }
    }

    private static Record record(File dir) {
        File meta = new File(dir, META);
        if (!meta.isFile() || meta.length() > 8192) return null;
        try {
            String[] lines = new String(java.nio.file.Files.readAllBytes(meta.toPath()), StandardCharsets.UTF_8).split("\n", -1);
            if (lines.length < 7 || !VERSION.equals(lines[0])) return null;
            return new Record(decode(lines[1]), decode(lines[2]), decode(lines[3]), decode(lines[4]), decode(lines[6]), Long.parseLong(lines[5]));
        } catch (IOException | IllegalArgumentException damaged) {
            return null;
        }
    }

    private static Copy read(File dir) {
        Record record = record(dir);
        File data = new File(dir, DATA);
        if (record == null || !data.isFile()) return null;
        return new Copy(dir.getName(), record.backend, record.session, record.key, record.name, record.pin, record.created, data);
    }

    private static String encode(String text) { return Base64.getUrlEncoder().withoutPadding().encodeToString(text.getBytes(StandardCharsets.UTF_8)); }

    private static String decode(String text) { return new String(Base64.getUrlDecoder().decode(text), StandardCharsets.UTF_8); }

    static void deleteTree(File file) {
        File[] children = file.isDirectory() && !java.nio.file.Files.isSymbolicLink(file.toPath()) ? file.listFiles() : null;
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }
}
