package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/** Keeps agent image payloads out of large transcript/event replies. No URI is dereferenced. */
final class AcpOutputImages {
    static final String PREFIX = "pba-media:";
    static final String BYTES_KEY = "phoneagent/bytes";
    private static final int INLINE = 512 << 10, MAX_FILES = 256;
    private static final long MAX_BYTES = 64L << 20;
    private static final Pattern DIGEST = Pattern.compile("[0-9a-f]{64}");
    private static final String HEX = "0123456789abcdef";
    /**
     * The media store's own locks, one per stripe of media folders (a folder always takes the same one): the writers of one folder are the broker's spill of adapter updates and the
     * preview route's pictures. They share this lock with each other and with nothing else; in particular the preview route does not wait on, or hold, a session's own lock.
     */
    /** One lock per media folder (a small object per session that stored a picture): a store in one session never delays, or turns into a busy answer, a fetch of another's. */
    private static final java.util.concurrent.ConcurrentHashMap<String, java.util.concurrent.locks.ReentrantLock> LOCKS = new java.util.concurrent.ConcurrentHashMap<>();

    private AcpOutputImages() { }

    /** Called only on broker copies of adapter updates (including imported history), under the session lock. */
    static void spill(Map<String, Object> frame, Map<String, Object> cleaned, Path session) {
        Map<String, Object> update = AcpJson.map(AcpJson.map(cleaned, "params"), "update");
        if (!"session/update".equals(cleaned.get("method")) || update == null) return;
        Map<String, Object> original = AcpJson.map(AcpJson.map(frame, "params"), "update");
        Object source = original.get("content"); // measure the original: redaction may have already shortened invalid base64 text
        Object content = update.get("content");
        Map<String, Object> block = AcpJson.map(content);
        if (block != null) {
            keepOrSpill(AcpJson.map(source), block, INLINE, session, null, null);
        } else {
            List<Object> items = AcpJson.list(content);
            if (items == null) return;
            List<Object> sources = AcpJson.list(source);
            Map<String, Object> raw = AcpJson.map(original, "rawOutput"), cleanRaw = AcpJson.map(update, "rawOutput");
            Object duplicate = raw == null ? null : raw.get("result");
            int left = INLINE;
            for (int i = 0; i < items.size(); i++) {
                Map<String, Object> entry = AcpJson.map(items.get(i));
                if (entry != null && "content".equals(entry.get("type"))) {
                    Map<String, Object> sourceEntry = AcpJson.map(sources.get(i));
                    left = keepOrSpill(AcpJson.map(sourceEntry, "content"), AcpJson.map(entry, "content"), left, session, duplicate, cleanRaw);
                }
            }
        }
    }

    private static int keepOrSpill(Map<String, Object> source, Map<String, Object> block, int left, Path session, Object duplicate, Map<String, Object> cleanRaw) {
        if (block == null || !"image".equals(block.get("type"))) return left;
        String uri = AcpJson.str(block, "uri");
        if (uri != null && uri.startsWith(PREFIX)) block.remove("uri"); // only the broker can issue a media reference
        Map<String, Object> meta = AcpJson.map(block, "_meta");
        if (meta != null) meta.remove(BYTES_KEY);
        String data = AcpJson.str(source, "data");
        if (data == null || data.length() <= left) return data == null ? left : left - data.length();
        block.put("data", "");
        block.remove("uri");
        if (cleanRaw != null && data.equals(duplicate)) cleanRaw.remove("result");
        String mime = AcpJson.str(block, "mimeType");
        if (mime == null || data.length() % 4 != 0 || !supported(mime)) return left;
        final byte[] bytes;
        try { bytes = Base64.getDecoder().decode(data); }
        catch (IllegalArgumentException badData) { return left; }
        if (!signature(bytes, mime)) return left;
        if (meta == null) { meta = AcpJson.object(); block.put("_meta", meta); }
        meta.put(BYTES_KEY, AcpJson.num(bytes.length));
        try { block.put("uri", PREFIX + store(session.resolve("media"), bytes)); }
        catch (IOException unavailable) { /* The update still reaches the phone as an unavailable picture. */ }
        return left;
    }

    private static boolean supported(String mime) {
        return "image/png".equals(mime) || "image/jpeg".equals(mime) || "image/gif".equals(mime) || "image/webp".equals(mime);
    }

    private static boolean signature(byte[] bytes, String mime) {
        switch (mime) {
            case "image/png": return starts(bytes, 0, 137, 80, 78, 71, 13, 10, 26, 10);
            case "image/jpeg": return starts(bytes, 0, 255, 216, 255);
            case "image/gif": return starts(bytes, 0, 71, 73, 70, 56, 55, 97) || starts(bytes, 0, 71, 73, 70, 56, 57, 97);
            case "image/webp": return starts(bytes, 0, 82, 73, 70, 70) && starts(bytes, 8, 87, 69, 66, 80);
            default: return false;
        }
    }

    private static boolean starts(byte[] bytes, int offset, int... prefix) {
        if (bytes.length < offset + prefix.length) return false;
        for (int i = 0; i < prefix.length; i++) if ((bytes[offset + i] & 255) != prefix[i]) return false;
        return true;
    }

    private static final class Blob {
        final Path path;
        final BasicFileAttributes attrs;
        Blob(Path path, BasicFileAttributes attrs) { this.path = path; this.attrs = attrs; }
    }

    /** Keeps {@code bytes} in the media folder {@code dir} under their SHA-256 (the cap of files and bytes drops the oldest) and returns that name. */
    static String store(Path dir, byte[] bytes) throws IOException { return storeAll(dir, java.util.Collections.singletonList(bytes)).get(0); }

    /**
     * Keeps every blob of one reply (GET .../preview: its pictures and its text) as ONE step under the folder's lock, and returns their names in order. The quota is checked against the
     * whole set: what is missing is written first, then only blobs that are not in the set are evicted (the oldest first); a blob of the set that is already stored is kept and becomes the
     * newest, and a set that cannot fit even then throws, takes back what it wrote and drops no blob of the set. So no other writer (a transcript spill, a second preview) can evict a blob of the reply between its stores, and the reply never
     * names a blob that is gone.
     */
    static List<String> storeAll(Path dir, List<byte[]> blobs) throws IOException {
        java.util.concurrent.locks.ReentrantLock lock = lockFor(dir);
        lock.lock();
        try { return storeAllLocked(dir, blobs); } finally { lock.unlock(); }
    }

    private static java.util.concurrent.locks.ReentrantLock lockFor(Path dir) {
        String key = dir.toAbsolutePath().normalize().toString();
        java.util.concurrent.locks.ReentrantLock lock = LOCKS.get(key);
        if (lock == null) {
            java.util.concurrent.locks.ReentrantLock fresh = new java.util.concurrent.locks.ReentrantLock();
            lock = LOCKS.putIfAbsent(key, fresh);
            if (lock == null) lock = fresh;
        }
        return lock;
    }

    /**
     * Opens a stored blob of the session's media folder by its digest (AcpWorkFiles.openMedia) while no store of that folder is half done: a reply moves old blobs aside until it is
     * whole, and a reader that came in between would find the name gone. The lock is held for the open only; the bytes are streamed from the descriptor outside it.
     */
    static AcpWorkFiles.Opened openMedia(File session, String digest, Runnable after) throws IOException {
        java.util.concurrent.locks.ReentrantLock lock = lockFor(session.toPath().resolve("media"));
        lock.lock();
        try { return AcpWorkFiles.openMedia(session, digest, after); } finally { lock.unlock(); }
    }

    /**
     * As {@link #openMedia}, but never waits: null (and {@code after} not run) when a store of that folder is under way, so a fetch route holding one of the host's few file slots
     * answers 503 busy instead of queueing behind a slow store with the slot taken.
     */
    static AcpWorkFiles.Opened tryOpenMedia(File session, String digest, Runnable after) throws IOException {
        java.util.concurrent.locks.ReentrantLock lock = lockFor(session.toPath().resolve("media"));
        if (!lock.tryLock()) return null;
        try { return AcpWorkFiles.openMedia(session, digest, after); } finally { lock.unlock(); }
    }

    /** Test seam: how many threads wait for the lock of the session's media folder. */
    static int waiting(File session) { return lockFor(session.toPath().resolve("media")).getQueueLength(); }

    private static List<String> storeAllLocked(Path dir, List<byte[]> blobs) throws IOException {
        List<String> ids = new ArrayList<>();
        Map<String, byte[]> wanted = new java.util.LinkedHashMap<>();
        long wantedBytes = 0;
        for (byte[] bytes : blobs) {
            if (bytes.length > MAX_BYTES) throw new IOException("picture too large");
            String id = sha256(bytes);
            ids.add(id);
            if (wanted.put(id, bytes) == null) wantedBytes += bytes.length;
        }
        if (wantedBytes > MAX_BYTES || wanted.size() > MAX_FILES) throw new IOException("no room for the whole reply"); // before any I/O: nothing is touched
        try { Files.createDirectory(dir); }
        catch (java.nio.file.FileAlreadyExistsException exists) {
            if (!Files.isDirectory(dir, LinkOption.NOFOLLOW_LINKS)) throw exists;
        }
        try (DirectoryStream<Path> leftovers = Files.newDirectoryStream(dir, ASIDE + "*")) { // held aside by a store that did not finish (a crash): gone, under the lock
            for (Path left : leftovers) { try { Files.deleteIfExists(left); } catch (IOException stays) { /* next time */ } }
        }
        List<Blob> others = new ArrayList<>();
        long total = wantedBytes;
        java.util.Set<String> present = new java.util.HashSet<>(); // already stored with the content's size: reused (and made the newest)
        java.util.Set<String> damaged = new java.util.HashSet<>(); // stored with another size (cut short, or grown): written again
        try (DirectoryStream<Path> entries = Files.newDirectoryStream(dir)) {
            for (Path path : entries) {
                String name = path.getFileName().toString();
                if (!DIGEST.matcher(name).matches()) continue;
                BasicFileAttributes attrs = Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
                byte[] mine = wanted.get(name);
                if (!attrs.isRegularFile()) { if (mine != null) throw new IOException("not a media file"); continue; }
                if (mine != null) { if (attrs.size() == mine.length) present.add(name); else damaged.add(name); continue; }
                others.add(new Blob(path, attrs));
                total += attrs.size();
            }
        } catch (java.nio.file.DirectoryIteratorException failed) { throw failed.getCause(); }
        // Write what is missing first, then evict: a write that fails leaves every earlier picture as it was (review of #175), and the ones of this reply written so far go again.
        // Eviction holds what it drops until the reply is whole: an old blob is moved aside, and only when the caps are met are the moved ones deleted; a reply that cannot be
        // made to fit puts them back, so a failed reply never costs an earlier picture.
        List<Path> written = new ArrayList<>();
        List<Path[]> aside = new ArrayList<>(); // {where it was, where it is held}
        try {
            for (Map.Entry<String, byte[]> blob : wanted.entrySet()) {
                if (present.contains(blob.getKey())) continue;
                Path dest = dir.resolve(blob.getKey());
                if (damaged.contains(blob.getKey())) Files.deleteIfExists(dest); // a move onto an existing file is implementation-specific on the JDK; the file is wrong anyway
                Path temp = Files.createTempFile(dir, ".image-", ".tmp");
                try {
                    if (FAIL_ON_WRITE.get() > 0 && FAIL_ON_WRITE.decrementAndGet() == 0) throw new IOException("injected: cannot write " + blob.getKey().substring(0, 8)); // test seam: as a full disk would
                    Files.write(temp, blob.getValue(), StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
                    Files.move(temp, dest, StandardCopyOption.ATOMIC_MOVE);
                    written.add(dest);
                } finally {
                    Files.deleteIfExists(temp);
                }
            }
            java.nio.file.attribute.FileTime now = java.nio.file.attribute.FileTime.fromMillis(System.currentTimeMillis());
            for (String id : present) Files.setLastModifiedTime(dir.resolve(id), now); // a reused blob is the newest, not the next one dropped
            // Only blobs outside the reply go, the oldest first; one that cannot be moved aside still holds its place and the next is tried.
            int count = wanted.size() + others.size();
            if (total > MAX_BYTES || count > MAX_FILES) {
                others.sort(new Comparator<Blob>() {
                    @Override public int compare(Blob a, Blob b) {
                        int time = a.attrs.lastModifiedTime().compareTo(b.attrs.lastModifiedTime());
                        return time == 0 ? a.path.compareTo(b.path) : time;
                    }
                });
                for (Blob oldest : others) {
                    if (total <= MAX_BYTES && count <= MAX_FILES) break;
                    Path held = dir.resolve(ASIDE + oldest.path.getFileName());
                    try { moveAside(oldest.path, held); }
                    catch (IOException stays) { continue; }
                    aside.add(new Path[] {oldest.path, held});
                    count--;
                    total -= oldest.attrs.size();
                }
                if (total > MAX_BYTES || count > MAX_FILES) throw new IOException("cannot make room for the reply");
            }
            Runnable hold = testHold;
            if (hold != null) hold.run();
        } catch (IOException | RuntimeException failed) {
            for (Path[] moved : aside) { try { Files.move(moved[1], moved[0], StandardCopyOption.ATOMIC_MOVE); } catch (IOException lost) { /* the next store trims what is left aside */ } }
            for (Path made : written) { try { deleteOld(made); } catch (IOException staysToo) { /* the next store trims the directory again */ } }
            throw failed;
        }
        for (Path[] moved : aside) { try { Files.deleteIfExists(moved[1]); } catch (IOException stays) { /* swept by the next store */ } }
        return ids;
    }

    /** The name a blob dropped by a store is held under until that store is whole (not a digest name, so it counts for nothing and is never served). */
    private static final String ASIDE = ".old-";

    /** Test seam: run by a store after it made room (the dropped blobs are moved aside, not yet deleted) and before it is whole; if it throws, the store rolls back; with the folder's lock held (null in the app). */
    static volatile Runnable testHold;

    /** Test seam: the Nth write of a new blob from now on fails (1: the next), as an I/O error would; 0 is off. */
    static final java.util.concurrent.atomic.AtomicInteger FAIL_ON_WRITE = new java.util.concurrent.atomic.AtomicInteger();

    /** Test seam (tests/AcpServe {@code --fail-media-deletes N}): that many deletions of an old picture fail, as an I/O error would. */
    static final java.util.concurrent.atomic.AtomicInteger FAIL_DELETES = new java.util.concurrent.atomic.AtomicInteger();

    private static void deleteOld(Path path) throws IOException {
        for (int n = FAIL_DELETES.get(); n > 0; n = FAIL_DELETES.get()) {
            if (FAIL_DELETES.compareAndSet(n, n - 1)) throw new IOException("injected: cannot delete " + path.getFileName());
        }
        Files.deleteIfExists(path);
    }

    /** Moves an old blob aside (the test seam makes it fail as a deletion would): the same effect on the folder as a deletion, undone by moving it back. */
    private static void moveAside(Path path, Path held) throws IOException {
        for (int n = FAIL_DELETES.get(); n > 0; n = FAIL_DELETES.get()) {
            if (FAIL_DELETES.compareAndSet(n, n - 1)) throw new IOException("injected: cannot delete " + path.getFileName());
        }
        Files.move(path, held, StandardCopyOption.ATOMIC_MOVE);
    }

    /**
     * A fork's copy of the source's transcript names the source's pictures; copy each into the fork's own media directory (so it survives the source) and
     * drop the reference of one that cannot be copied (the picture then reads as unavailable, with its size). Lock held by the caller.
     */
    static void carry(Map<String, Object> update, File fromSession, Path toSession) {
        for (Map<String, Object> block : images(update)) {
            String uri = AcpJson.str(block, "uri");
            if (uri == null || !uri.startsWith(PREFIX)) continue;
            if (!copy(fromSession, toSession.resolve("media"), uri.substring(PREFIX.length()))) block.remove("uri");
        }
    }

    /** The image blocks of an update: its content block, or the image blocks inside a tool result. */
    private static List<Map<String, Object>> images(Map<String, Object> update) {
        List<Map<String, Object>> found = new ArrayList<>();
        if (update == null) return found;
        Object content = update.get("content");
        Map<String, Object> block = AcpJson.map(content);
        if (block != null) { if ("image".equals(block.get("type"))) found.add(block); return found; }
        List<Object> items = AcpJson.list(content);
        if (items == null) return found;
        for (Object item : items) {
            Map<String, Object> entry = AcpJson.map(item), inner = entry == null || !"content".equals(entry.get("type")) ? null : AcpJson.map(entry, "content");
            if (inner != null && "image".equals(inner.get("type"))) found.add(inner);
        }
        return found;
    }

    private static final Runnable NOTHING = new Runnable() { @Override public void run() { } };

    /**
     * One blob into a media directory from a session's: opened as the fetch route opens it (AcpWorkFiles.openMedia: no link followed, a regular file with
     * one link, checked on the descriptor), read from that descriptor for at most the size it had when opened, then its content must hash to its name.
     */
    private static boolean copy(File fromSession, Path to, String id) {
        if (!DIGEST.matcher(id).matches()) return false;
        AcpWorkFiles.Opened opened = null;
        try {
            opened = openMedia(fromSession, id, NOTHING);
            long length = opened.length();
            if (length < 0 || length > MAX_BYTES) return false;
            final byte[] bytes = new byte[(int) length]; // one array of the descriptor's length, filled in place: no second copy of up to 64 MiB
            final int[] filled = {0};
            opened.copyTo(new java.io.OutputStream() {
                @Override public void write(int b) throws IOException { write(new byte[] {(byte) b}, 0, 1); }
                @Override public void write(byte[] chunk, int offset, int count) throws IOException {
                    if (count > bytes.length - filled[0]) throw new IOException("the file grew");
                    System.arraycopy(chunk, offset, bytes, filled[0], count);
                    filled[0] += count;
                }
            });
            if (filled[0] != bytes.length || !id.equals(sha256(bytes))) return false;
            return id.equals(store(to, bytes));
        } catch (IOException | RuntimeException | OutOfMemoryError unavailable) {
            return false;
        } finally {
            if (opened != null) opened.close();
        }
    }

    static String sha256(byte[] bytes) {
        final byte[] hash;
        try { hash = MessageDigest.getInstance("SHA-256").digest(bytes); }
        catch (NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
        StringBuilder out = new StringBuilder(hash.length * 2);
        for (byte b : hash) out.append(HEX.charAt((b & 255) >>> 4)).append(HEX.charAt(b & 15));
        return out.toString();
    }
}
