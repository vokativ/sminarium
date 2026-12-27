package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.locks.ReentrantLock;
import java.util.regex.Pattern;

/**
 * What the phone may ask of a task's folder (docs/ACP.md section 4, GET .../ls and GET .../file): a bounded listing of its regular files and the one safe way to
 * open one of them. Both routes serve a folder an agent controls, with the app's own rights, so every refusal is the same {@link Refused} and the caller answers
 * a plain 404.
 *
 * Java has no openat, so the open is: a path made of plain segments (see {@link #segments}: no ".", "..", empty or hidden part); the task folder checked and opened once
 * ({@link Pinned}); then every segment opened <i>inside the folder already held</i>, one name at a time ({@code /proc/self/fd/<n>/<name>}) with O_NOFOLLOW and O_NONBLOCK
 * through android.system.Os (a link fails at once, a FIFO planted there fails at once instead of waiting for a writer), each held in turn and looked at with fstat: a folder
 * for every step but the last, a regular file with exactly one link for the last (an agent can hard-link a sign-in file into its folder, which passes every path test). No
 * name of more than one part is ever opened or statted on this path, so nothing put in the way after the check can lead out of the folder held. The bytes are streamed
 * from the file's own descriptor. The workstation's JDK (the test server) does the same through {@code /proc/self/fd}, finding the number its channel got ({@link JvmFs}).
 */
final class AcpWorkFiles {
    private AcpWorkFiles() { }

    /**
     * The listing's bounds (docs/ACP.md section 4): entries, depth, reply bytes, and one budget of directory entries read for the whole walk ({@code MAX_VISITS}); the
     * counts of the folders left out may use the first {@code MAX_COUNT} of it together, then they report null.
     */
    static final int MAX_ENTRIES = 2000, MAX_DEPTH = 8, MAX_REPLY = 512 << 10, MAX_PATH = 1024, MAX_VISITS = 20000, MAX_COUNT = 10000;
    /** Folders that hold what a tool made, not what the agent wrote: not descended unless the phone asks ({@code generated}); the dot names are hidden anyway. */
    static final Set<String> NOISE = Collections.unmodifiableSet(new HashSet<String>(Arrays.asList(".git", "node_modules", "__pycache__", ".venv", "build", "dist", "target", ".cache")));
    private static final int SCAN_BYTES = 64 << 10, SCAN_CACHE = 4096;
    private static final Pattern DIGEST = Pattern.compile("[0-9a-f]{64}");
    private static final boolean ON_ANDROID = "Dalvik".equals(System.getProperty("java.vm.name"));
    private static final Fs FS = ON_ANDROID ? new AndroidFs() : new JvmFs();
    /** One directory scan at a time per host: a folder of 100,000 files costs one bounded walk, not a stack of them. */
    private static final ReentrantLock SCAN = new ReentrantLock();
    /** How long a listing waits for the scan lock before the route answers 503 busy. */
    static final long SCAN_WAIT_MILLIS = 20000; // below the phone's 30 s read limit: a list waits for another one instead of failing (#177 fix check)
    private static final Map<String, Boolean> SCANNED = new LinkedHashMap<String, Boolean>(64, 0.75f, true) {
        private static final long serialVersionUID = 1L;
        @Override protected boolean removeEldestEntry(Map.Entry<String, Boolean> eldest) { return size() > SCAN_CACHE; }
    };

    /**
     * For tests only (null in the app): called just before a folder is read ({@code "dir"}) or a file is opened ({@code "open"}), with its path. A test uses it to swap the path
     * for a link or a FIFO after the check that came before and before the call that follows: the race the re-checks of {@link Walk#contained} and {@link JvmFs} exist for.
     */
    interface Gap { void before(String what, String path); }

    static volatile Gap testGap;

    private static void atGap(String what, String path) {
        Gap hook = testGap;
        if (hook != null) hook.before(what, path);
    }

    /** Any refusal: the path, a link, a hard link, a FIFO, a file that is gone, a descriptor that is not where it should be. */
    static final class Refused extends IOException {
        private static final long serialVersionUID = 1L;
        Refused(String why) { super(why); }
    }

    // --- the path rules ----------------------------------------------------------------------------------------------

    /**
     * The segments of a relative path, or null if the path is refused: empty, absolute, longer than 1,024 UTF-8 bytes, a backslash, NUL or any control character, an
     * empty segment (a trailing or doubled "/"), and any segment that starts with a dot (that covers "." and ".." and the hidden names the list leaves out).
     */
    static List<String> segments(String relative) {
        if (relative == null || relative.isEmpty() || relative.charAt(0) == '/' || relative.length() > MAX_PATH || AcpJson.utf8Length(relative) > MAX_PATH) return null;
        for (int i = 0; i < relative.length(); i++) {
            char c = relative.charAt(i);
            if (c == '\\' || Character.isISOControl(c)) return null;
            if (Character.isSurrogate(c)) {
                if (Character.isHighSurrogate(c) && i + 1 < relative.length() && Character.isLowSurrogate(relative.charAt(i + 1))) i++;
                else return null;
            }
        }
        List<String> out = new ArrayList<String>();
        int start = 0;
        while (true) {
            int slash = relative.indexOf('/', start);
            String part = relative.substring(start, slash < 0 ? relative.length() : slash);
            if (part.isEmpty() || part.charAt(0) == '.') return null;
            out.add(part);
            if (slash < 0) return out;
            start = slash + 1;
        }
    }

    // --- the open -----------------------------------------------------------------------------------------------------

    /** A file opened by {@link #open}: the reply of GET .../file. {@code after} runs once when it is closed. */
    static final class Opened implements JobServer.FileStream {
        private final InputStream in;
        private final long size;
        private Runnable after, release;

        Opened(InputStream in, long size, Runnable after) { this(in, size, after, null); }

        /** {@code release} frees what {@code in} only borrows (a descriptor given to {@code FileInputStream(FileDescriptor)}, which does not close it): it runs once, on close. */
        Opened(InputStream in, long size, Runnable after, Runnable release) { this.in = in; this.size = size; this.after = after; this.release = release; }

        @Override public long length() { return size; }

        @Override public void copyTo(OutputStream out) throws IOException {
            byte[] buffer = new byte[65536];
            long left = size;
            while (left > 0) {
                int n = in.read(buffer, 0, (int) Math.min(buffer.length, left));
                if (n < 0) throw new IOException("the file is shorter than it was");
                out.write(buffer, 0, n);
                left -= n;
            }
        }

        /** Up to {@code max} bytes from the start. */
        byte[] head(int max) throws IOException {
            byte[] buffer = new byte[(int) Math.min(max, size)];
            int read = 0, n;
            while (read < buffer.length && (n = in.read(buffer, read, buffer.length - read)) > 0) read += n;
            return read == buffer.length ? buffer : Arrays.copyOf(buffer, read);
        }

        /** The file as a stream of at most its size at the open, that closes this file (its descriptor too) when it is closed. */
        InputStream asStream() {
            final Opened self = this;
            return new InputStream() {
                private long left = self.size;
                @Override public int read() throws IOException {
                    if (left <= 0) return -1;
                    int b = self.in.read();
                    if (b >= 0) left--;
                    return b;
                }
                @Override public int read(byte[] b, int off, int len) throws IOException {
                    if (left <= 0) return -1;
                    int n = self.in.read(b, off, (int) Math.min(len, left));
                    if (n > 0) left -= n;
                    return n;
                }
                @Override public void close() { self.close(); }
            };
        }

        @Override public void close() {
            Runnable run, free;
            synchronized (this) { run = after; after = null; free = release; release = null; }
            try { in.close(); } catch (IOException ignored) { }
            if (free != null) free.run();
            if (run != null) run.run();
        }
    }

    /**
     * Opens {@code relative} under {@code folder} ("work" or "media") of the session directory {@code session}. A refusal is {@link Refused}; the
     * caller's {@code after} runs once when the returned file is closed, and at once when this throws.
     */
    static Opened open(File session, String folder, String relative, Runnable after) throws IOException {
        return openAt(new File(session, folder), relative, after);
    }

    /** {@link #open} for a folder given itself ({@code dir}: its parent is made canonical, the folder's own name must then be a real folder, not a link). One open; see {@link Pinned} for several. */
    static Opened openAt(File dir, String relative, Runnable after) throws IOException {
        Pinned folder;
        try {
            folder = pin(dir);
        } catch (IOException | RuntimeException refused) {
            after.run();
            throw refused instanceof Refused ? (Refused) refused : new Refused(refused.getMessage());
        }
        try {
            return folder.open(relative, after); // the file has its own descriptor: the folder's can go as soon as it is open
        } finally {
            folder.close();
        }
    }

    /** {@code <session dir>/media/<64 hex>}: a picture the broker spilled (AcpOutputImages), by its name. */
    static Opened openMedia(File session, String digest, Runnable after) throws IOException {
        if (digest == null || !DIGEST.matcher(digest).matches()) { after.run(); throw new Refused("media"); }
        return open(session, "media", digest, after);
    }

    /** The task folder as the kernel names it, after every component down from the canonical session directory was checked not to be a link. */
    private static final class Folder {
        final String path, real;
        final long dev, ino;
        Folder(String path, String real, long dev, long ino) { this.path = path; this.real = real; this.dev = dev; this.ino = ino; }
    }

    private static Folder folder(File session, String name) throws IOException { return folderAt(new File(session, name)); }

    private static Folder folderAt(File dir) throws IOException {
        File parent = dir.getParentFile();
        if (parent == null) throw new Refused("folder");
        String path = parent.getCanonicalPath() + "/" + dir.getName();
        Stat stat = FS.lstat(path);
        if (!stat.dir()) throw new Refused("folder");
        return new Folder(path, FS.realFolder(path, stat), stat.dev, stat.ino);
    }

    /**
     * A folder held for several opens (the page drawn for the phone and each file it asks for): <b>every path component is opened relative to a held directory descriptor, one name at
     * a time</b>. The folder is checked and opened once ({@link #pin}); {@link #open} then opens the first name inside it with O_NOFOLLOW and looks at what it got with fstat (a folder, for
     * every step but the last), holds that, opens the next name inside it, and so on; the last must be a regular file with one link. No name of more than one component is ever passed to an
     * open or a stat, so a folder, a link or a file put at any depth after the check can only be what that one name is inside the folder already held, never a way out of it. The device
     * names a held folder {@code /proc/self/fd/<n>}; so does the workstation's JDK (found by the number it got, see {@link JvmFs}). The caller closes it.
     */
    static final class Pinned {
        private final Dir anchor;
        private int inFlight; // opens under way through the anchor: it is not closed (its number may be given to another file) while one is
        private boolean closing;

        private Pinned(Dir anchor) { this.anchor = anchor; }

        /** As {@link AcpWorkFiles#openAt}: any refusal is {@link Refused}, and {@code after} runs once when the file is closed, at once when this throws. */
        Opened open(String relative, Runnable after) throws IOException {
            List<String> parts = segments(relative);
            boolean counted = false;
            Dir current = anchor;
            try {
                if (parts == null) throw new Refused("path");
                synchronized (this) {
                    if (closing) throw new Refused("over");
                    inFlight++;
                    counted = true;
                }
                for (int i = 0; i < parts.size() - 1; i++) {
                    Dir next = FS.openDirIn(current, parts.get(i));
                    if (current != anchor) current.close();
                    current = next;
                }
                Opened opened = FS.openFileIn(current, parts.get(parts.size() - 1));
                opened.after = after;
                return opened;
            } catch (IOException | RuntimeException refused) {
                after.run();
                throw refused instanceof Refused ? (Refused) refused : new Refused(refused.getMessage());
            } finally {
                if (current != anchor) current.close();
                if (counted) synchronized (this) { inFlight--; notifyAll(); }
            }
        }

        /** Ends the folder: no open starts after this, and the anchor is closed once those under way are done. */
        void close() {
            synchronized (this) {
                closing = true;
                while (inFlight > 0) {
                    try { wait(); } catch (InterruptedException stop) { Thread.currentThread().interrupt(); return; } // the anchor stays open rather than be closed under an open
                }
            }
            anchor.close();
        }
    }

    /** Checks {@code dir} (a real folder, not a link) and holds it: see {@link Pinned}. The descriptor kept must be the device and inode the check saw. */
    static Pinned pin(File dir) throws IOException {
        Folder base = folderAt(dir);
        Dir anchor = FS.pinDir(base.path, base.real);
        if (anchor.dev != base.dev || anchor.ino != base.ino) { // a different folder at the name between the check and the open is refused
            anchor.close();
            throw new Refused("folder replaced");
        }
        return new Pinned(anchor);
    }

    // --- the listing ----------------------------------------------------------------------------------------------------

    /**
     * The reply of GET .../ls without its "now" (the broker adds the host's clock): regular files with one link, no symlinks, no hidden names, the {@link #NOISE}
     * folders not descended (listed under "generated" with their file count, or null when over the bounds) unless {@code generated}, at most {@link #MAX_ENTRIES}
     * entries to depth {@link #MAX_DEPTH} and {@link #MAX_REPLY} bytes, then {@code truncated}. {@code changedSince} (host seconds) marks the files modified since.
     * An entry whose name is not valid UTF-8 (the platform decodes a bad byte to U+FFFD) is left out, because the file route decodes strictly and could never be asked for it:
     * {@code skipped} counts them. A folder is reported only if, after it was read, it is still a folder (not a link) whose real path is inside the task folder.
     * Returns null when another listing still holds the scan after {@link #SCAN_WAIT_MILLIS} (the route answers 503 busy).
     */
    static Map<String, Object> list(File session, Double changedSince, boolean generated) {
        try {
            if (!SCAN.tryLock(SCAN_WAIT_MILLIS, java.util.concurrent.TimeUnit.MILLISECONDS)) return null;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return null;
        }
        try {
            Map<String, Object> out = AcpJson.object();
            Folder base;
            try { base = folder(session, "work"); }
            catch (IOException none) {
                out.put("work_dir_exists", Boolean.FALSE);
                out.put("truncated", Boolean.FALSE);
                out.put("skipped", AcpJson.num(0));
                out.put("entries", new ArrayList<Object>());
                out.put("generated", new ArrayList<Object>());
                return out;
            }
            Walk walk = new Walk(base, changedSince, generated);
            walk.dir(Paths.get(base.path), "", 1, false);
            out.put("work_dir_exists", Boolean.TRUE);
            out.put("truncated", walk.truncated);
            out.put("skipped", AcpJson.num(walk.skipped));
            out.put("entries", walk.entries);
            out.put("generated", walk.left);
            return out;
        } finally {
            SCAN.unlock();
        }
    }

    private static final class Walk {
        final Folder base;
        final Double since;
        final boolean descendGenerated;
        final List<Object> entries = new ArrayList<Object>(), left = new ArrayList<Object>();
        boolean truncated;
        int visits, skipped;
        long bytes = 256;

        Walk(Folder base, Double since, boolean descendGenerated) { this.base = base; this.since = since; this.descendGenerated = descendGenerated; }

        boolean full() { return truncated; }

        /**
         * True if {@code dir} is still a folder, not a link, whose real path (the descriptor's, on the device) is the task folder or inside it. Asked after its entries were
         * read: the walk saw a folder with NOFOLLOW, but newDirectoryStream follows a link put there in between, and the names it returned would be another folder's.
         */
        boolean contained(Path dir) {
            try {
                Stat stat = FS.lstat(dir.toString());
                if (!stat.dir()) return false;
                String real = FS.realFolder(dir.toString(), stat);
                if (!real.equals(base.real)) under(real, base.real);
                return true;
            } catch (IOException | RuntimeException gone) {
                return false;
            }
        }

        /**
         * Lists one folder. On the device the folder is opened with O_NOFOLLOW, checked on the descriptor to be a folder, and listed and statted through that descriptor
         * ({@code /proc/self/fd/<n>}, see {@link Fs#openDir}), so a folder swapped for a link meanwhile is never read; a child is opened relative to its parent's descriptor. On the
         * workstation's JDK the folder is read by name and checked again afterwards ({@link #contained}).
         */
        void dir(Path named, String rel, int depth, boolean inGenerated) {
            atGap("dir", named.toString());
            Dir held;
            try { held = FS.openDir(named.toString(), base.real); }
            catch (IOException | RuntimeException gone) { return; } // a folder that vanished, is a link now or lies outside is not listed
            try { read(held, rel, depth, inGenerated); }
            finally { held.close(); }
        }

        private void read(Dir held, String rel, int depth, boolean inGenerated) {
            Path dir = Paths.get(held.path);
            List<String> names = new ArrayList<String>();
            try (DirectoryStream<Path> stream = Files.newDirectoryStream(dir)) {
                for (Path child : stream) {
                    if (++visits > MAX_VISITS) { truncated = true; break; }
                    names.add(child.getFileName().toString());
                }
            } catch (IOException | RuntimeException gone) {
                return; // a folder that vanished or cannot be read is not listed
            }
            if (!held.anchored && !contained(dir)) return; // swapped for a link while it was read: not one of its names is reported, and nothing under it is walked
            Collections.sort(names);
            String previous = null;
            for (String name : names) {
                if (full()) return;
                boolean again = name.equals(previous); // the same decoded name twice: a valid U+FFFD name and a malformed one share it
                previous = name;
                if (name.isEmpty() || name.charAt(0) == '.') continue;
                // U+FFFD is a valid character and also what the decoder puts for a byte that is not UTF-8. Only a name whose decoded form is a name on disk (decode, then encode,
                // gives the original bytes) can be asked for; the rest, and a second entry with the same decoded name, are counted
                if (name.indexOf('\uFFFD') >= 0 && (again || !roundTrips(dir, name))) { skipped++; continue; }
                if (segments(name) == null) continue;
                String childRel = rel.isEmpty() ? name : rel + "/" + name;
                if (AcpJson.utf8Length(childRel) > MAX_PATH) continue; // the route could not ask for it
                Path path = dir.resolve(name);
                BasicFileAttributes attrs;
                try { attrs = Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS); }
                catch (IOException | RuntimeException gone) { continue; }
                if (attrs.isSymbolicLink()) continue;
                if (attrs.isDirectory()) {
                    if (depth >= MAX_DEPTH) continue;
                    boolean noise = NOISE.contains(name);
                    if (noise && !descendGenerated) {
                        long count = count(path, depth + 1);
                        Map<String, Object> hidden = AcpJson.object("path", childRel, "files", count < 0 ? null : AcpJson.num(count));
                        long size = AcpJson.utf8Length(AcpJson.write(hidden)) + 1;
                        if (bytes + size > MAX_REPLY) { truncated = true; return; } // the folders left out count against the reply's bound, like the files
                        left.add(hidden);
                        bytes += size;
                        continue;
                    }
                    dir(path, childRel, depth + 1, inGenerated || noise);
                } else if (attrs.isRegularFile()) {
                    file(path, childRel, attrs, inGenerated);
                }
            }
        }

        /** Whether the name's UTF-8 encoding is an entry of {@code dir}: the file system finds it, which a malformed name's decoded form (U+FFFD for each bad byte) never is. */
        private boolean roundTrips(Path dir, String name) {
            try { Files.readAttributes(dir.resolve(name), BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS); return true; }
            catch (IOException | RuntimeException absent) { return false; }
        }

        void file(Path path, String rel, BasicFileAttributes attrs, boolean inGenerated) {
            Stat stat;
            try { stat = FS.lstat(path.toString()); }
            catch (IOException gone) { return; }
            if (!stat.regular() || stat.nlink != 1) return; // listed only what the file route would serve
            if (entries.size() >= MAX_ENTRIES) { truncated = true; return; }
            double mtime = attrs.lastModifiedTime().to(java.util.concurrent.TimeUnit.NANOSECONDS) / 1e9;
            Map<String, Object> entry = AcpJson.object("path", rel, "size", AcpJson.num(attrs.size()), "mtime", AcpJson.num(mtime), "secret_hint", secretHint(base, rel, path.getFileName().toString(), stat, attrs, !inGenerated));
            if (since != null && mtime >= since) entry.put("changed", Boolean.TRUE);
            if (inGenerated) entry.put("generated", Boolean.TRUE);
            long size = AcpJson.utf8Length(AcpJson.write(entry)) + 1;
            if (bytes + size > MAX_REPLY) { truncated = true; return; }
            bytes += size;
            entries.add(entry);
        }

        /**
         * The regular files under {@code dir}, or -1 when the folder is deeper than the bound or the walk's shared budget ({@link #MAX_COUNT} of {@link #visits}) is spent.
         * A folder that is no longer one of the task's after it was read (see {@link #contained}) counts none, and the folders in it are not entered.
         */
        long count(Path named, int depth) {
            if (depth > MAX_DEPTH) return -1;
            atGap("dir", named.toString());
            Dir held;
            try { held = FS.openDir(named.toString(), base.real); }
            catch (IOException | RuntimeException gone) { return 0; } // gone, a link now, or outside: it counts none
            try { return countIn(held, depth); }
            finally { held.close(); }
        }

        private long countIn(Dir held, int depth) {
            Path dir = Paths.get(held.path);
            long total = 0;
            List<Path> inner = new ArrayList<Path>();
            try (DirectoryStream<Path> stream = Files.newDirectoryStream(dir)) {
                for (Path child : stream) {
                    if (++visits > MAX_COUNT) return -1;
                    String name = child.getFileName().toString();
                    if (name.isEmpty() || name.charAt(0) == '.') continue;
                    BasicFileAttributes attrs = Files.readAttributes(child, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
                    if (attrs.isRegularFile()) total++;
                    else if (attrs.isDirectory()) inner.add(child);
                }
            } catch (IOException | RuntimeException gone) {
                return total; // vanished meanwhile
            }
            if (!held.anchored && !contained(dir)) return 0;
            for (Path child : inner) {
                long counted = count(child, depth + 1);
                if (counted < 0) return -1;
                total += counted;
            }
            return total;
        }
    }

    // --- secret_hint -------------------------------------------------------------------------------------------------------

    /**
     * The hint for bytes already read from a checked descriptor (a page or an SVG that the preview route drew): the usual names of key and sign-in files, or a text whose first 64 KiB hold
     * what the redactor masks. The same rule as the listing's, for the bytes the picture was made from, so the phone can bind its secret question to them.
     */
    static boolean secretHint(String name, byte[] page) {
        if (secretName(name.toLowerCase(Locale.ROOT))) return true;
        int length = Math.min(page.length, SCAN_BYTES);
        for (int i = 0; i < length; i++) if (page[i] == 0) return false;
        String body = new String(page, 0, length, StandardCharsets.UTF_8);
        return !AcpFrames.redact(body).equals(body);
    }

    private static boolean secretName(String lower) {
        return lower.endsWith(".pem") || lower.endsWith(".key") || lower.startsWith("id_rsa") || lower.startsWith("id_ed25519") || lower.equals("auth.json")
            || lower.startsWith("credentials") || lower.startsWith(".env") || lower.endsWith(".p12") || lower.endsWith(".pfx");
    }

    /** True for the usual names of key and sign-in files, and (when {@code scan}) for a text file whose first 64 KiB hold what the redactor masks. Advisory. */
    private static boolean secretHint(Folder base, String rel, String name, Stat stat, BasicFileAttributes attrs, boolean scan) {
        String lower = name.toLowerCase(Locale.ROOT);
        if (secretName(lower)) return true;
        if (!scan || attrs.size() == 0) return false;
        String key = base.path + "/" + rel + "\0" + attrs.size() + "\0" + attrs.lastModifiedTime().toMillis() + "\0" + stat.ino;
        synchronized (SCANNED) {
            Boolean known = SCANNED.get(key);
            if (known != null) return known;
        }
        boolean hint = false;
        try {
            Opened opened = FS.open(base.path + "/" + rel, stat, base.real);
            try {
                byte[] head = opened.head(SCAN_BYTES);
                boolean text = true;
                for (byte b : head) if (b == 0) { text = false; break; }
                if (text) {
                    String body = new String(head, StandardCharsets.UTF_8);
                    hint = !AcpFrames.redact(body).equals(body);
                }
            } finally {
                opened.close();
            }
        } catch (IOException | RuntimeException unreadable) {
            return false;
        }
        synchronized (SCANNED) { SCANNED.put(key, hint); }
        return hint;
    }

    // --- the two file systems ---------------------------------------------------------------------------------------------

    private static final int S_IFMT = 0170000, S_IFREG = 0100000, S_IFDIR = 040000;

    /** The parts of lstat and fstat the checks need. */
    private static final class Stat {
        final int mode;
        final long nlink, dev, ino, size;

        Stat(int mode, long nlink, long dev, long ino, long size) { this.mode = mode; this.nlink = nlink; this.dev = dev; this.ino = ino; this.size = size; }

        boolean regular() { return (mode & S_IFMT) == S_IFREG; }

        boolean dir() { return (mode & S_IFMT) == S_IFDIR; }
    }

    /** A folder opened for reading: {@code path} is what to list and stat through; {@code anchored} says it is a descriptor's own name, so the folder cannot have been swapped since it was checked. */
    private static final class Dir {
        final String path;
        final boolean anchored;
        /** The device and inode of the descriptor itself (fstat; zero when not {@link #anchored}). */
        final long dev, ino;
        /** The kernel's name for the folder when it was held (the workstation's branch uses it to tell its own descriptor from another's; null on the device). */
        final String real;
        private final Runnable closer;

        Dir(String path, boolean anchored, Runnable closer) { this(path, anchored, 0, 0, null, closer); }

        Dir(String path, boolean anchored, long dev, long ino, String real, Runnable closer) { this.path = path; this.anchored = anchored; this.dev = dev; this.ino = ino; this.real = real; this.closer = closer; }

        void close() { if (closer != null) closer.run(); }
    }

    private interface Fs {
        /**
         * Opens the folder at {@code path} (the walk saw a folder there with lstat) for listing, without following a link at its last component, and refuses it unless it is a
         * folder whose real path is {@code realFolder} or inside it. The device's branch returns the descriptor's own name; the caller closes the {@link Dir}.
         */
        Dir openDir(String path, String realFolder) throws IOException;

        /** lstat: never follows a link at the last component. */
        Stat lstat(String path) throws IOException;

        /** The kernel's name for the folder at {@code path} (already known to be a directory and not a link). */
        String realFolder(String path, Stat stat) throws IOException;

        /**
         * Opens the folder at {@code path} once, for {@link Pinned}: a folder (not a link at its last component) whose real path is {@code realFolder}, held as a descriptor's own name,
         * with the device and inode of the descriptor itself. The caller closes the {@link Dir}.
         */
        Dir pinDir(String path, String realFolder) throws IOException;

        /** Opens the one name {@code name} (no "/") inside the held folder {@code parent} without following a link, and holds it: fstat says it is a folder. The caller closes it. */
        Dir openDirIn(Dir parent, String name) throws IOException;

        /** Opens the one name {@code name} (no "/") inside the held folder {@code parent} without following a link and without waiting on a FIFO; fstat says it is a regular file with one link. */
        Opened openFileIn(Dir parent, String name) throws IOException;

        /** Opens the regular file at {@code path} (whose lstat was {@code expected}) without following a link, and checks the descriptor; the caller closes it. */
        Opened open(String path, Stat expected, String realFolder) throws IOException;
    }

    private static void sameFile(Stat opened, Stat expected) throws IOException {
        if (!opened.regular() || opened.nlink != 1 || opened.dev != expected.dev || opened.ino != expected.ino) throw new Refused("descriptor");
    }

    private static void under(String real, String folder) throws IOException {
        if (real == null || !real.startsWith(folder + "/")) throw new Refused("outside");
    }

    /** The workstation's JDK: the test server of tests/AcpServe.java. */
    private static final class JvmFs implements Fs {
        @Override public Stat lstat(String path) throws IOException { return lstatOf(path); }

        private static Stat lstatOf(String path) throws IOException {
            Map<String, Object> a = Files.readAttributes(Paths.get(path), "unix:mode,nlink,dev,ino,size", LinkOption.NOFOLLOW_LINKS);
            return new Stat(((Number) a.get("mode")).intValue(), ((Number) a.get("nlink")).longValue(), ((Number) a.get("dev")).longValue(), ((Number) a.get("ino")).longValue(),
                ((Number) a.get("size")).longValue());
        }

        @Override public String realFolder(String path, Stat stat) throws IOException { return Paths.get(path).toRealPath().toString(); }

        /** The JDK has no openat or fstat: the folder is read by name and the caller checks it again afterwards (Walk.contained). */
        @Override public Dir openDir(String path, String realFolder) { return new Dir(path, false, null); }

        /**
         * The JDK cannot open a folder relative to another, but Linux can: a folder is opened by one name, the descriptor number it got is found in {@code /proc/self/fd} (the one
         * new number that is a folder of the name that was asked for), and from then on it is held as {@code /proc/self/fd/<n>}, as on the device. Used by the workstation's tests,
         * which are single-file here; a number that cannot be told from another's is a refusal. Two limits of this stand-in, neither in the app (which opens with O_NONBLOCK and
         * keeps the descriptor it opened): a folder swapped for a FIFO between the check and the open can make the open wait (the JDK has no O_NONBLOCK), and a listing that opens
         * the same folder at that moment ({@code newDirectoryStream}) can make the number ambiguous, so the file route of the test host answers one 404 it should not.
         */
        @Override public Dir pinDir(String path, String realFolder) throws IOException { return hold(path, realFolder); }

        @Override public Dir openDirIn(Dir parent, String name) throws IOException {
            atGap("step", parent.path + "/" + name);
            return hold(parent.path + "/" + name, Paths.get(parent.path).toRealPath().toString() + "/" + name);
        }

        /** One folder is held at a time here: the number of the new descriptor is found by comparing two inventories of the process, which two holds at once would confuse. */
        private static final Object HOLD = new Object();

        private static Dir hold(String path, String expectedReal) throws IOException {
            synchronized (HOLD) { return holdOne(path, expectedReal); }
        }

        private static Dir holdOne(String path, String expectedReal) throws IOException {
            // A FIFO here would make the open below wait for a writer (the JDK has no O_NONBLOCK): only a folder is opened. The path is a descriptor's own name and one more name.
            if (!lstatOf(path).dir()) throw new Refused("folder");
            Map<String, String> before = descriptorTargets();
            FileChannel channel = FileChannel.open(Paths.get(path), StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS);
            try {
                String found = null;
                for (Map.Entry<String, String> now : descriptorTargets().entrySet()) {
                    // New is a number that was not there, or that named something else a moment ago (the number of the listing's own descriptor is free again, and the channel gets it).
                    if (!now.getValue().equals(expectedReal) || now.getValue().equals(before.get(now.getKey()))) continue;
                    String held = "/proc/self/fd/" + now.getKey();
                    try { if (!Files.isDirectory(Paths.get(held))) continue; } catch (RuntimeException gone) { continue; }
                    if (found != null) throw new Refused("descriptor"); // two of them: not told apart
                    found = held;
                }
                if (found == null) throw new Refused("descriptor");
                Map<String, Object> a = Files.readAttributes(Paths.get(found), "unix:dev,ino");
                final FileChannel keep = channel;
                channel = null;
                return new Dir(found, true, ((Number) a.get("dev")).longValue(), ((Number) a.get("ino")).longValue(), expectedReal,
                    new Runnable() { @Override public void run() { synchronized (HOLD) { try { keep.close(); } catch (IOException ignored) { } } } }); // closed under the same lock: a number freed between another hold's two inventories would be handed to it and look old
            } finally {
                if (channel != null) try { channel.close(); } catch (IOException ignored) { }
            }
        }

        /** Every open descriptor number of this process and what the kernel says it is. */
        private static Map<String, String> descriptorTargets() {
            Map<String, String> out = new HashMap<String, String>();
            String[] names = new File("/proc/self/fd").list();
            if (names == null) return out;
            for (String number : names) {
                try { out.put(number, Files.readSymbolicLink(Paths.get("/proc/self/fd/" + number)).toString()); }
                catch (IOException | RuntimeException gone) { /* the number of the listing itself, closed already */ }
            }
            return out;
        }

        @Override public Opened openFileIn(Dir parent, String name) throws IOException {
            String path = parent.path + "/" + name;
            Stat expected = lstat(path);
            if (!expected.regular() || expected.nlink != 1) throw new Refused("descriptor");
            atGap("open", path);
            FileChannel channel = openRead(Paths.get(path));
            try {
                sameFile(lstat(path), expected); // the JDK has no fstat: the name inside the held folder must still be the file that was opened
                return new Opened(Channels.newInputStream(channel), channel.size(), null);
            } catch (IOException | RuntimeException refused) {
                try { channel.close(); } catch (IOException ignored) { }
                throw refused;
            }
        }

        @Override public Opened open(String path, Stat expected, String realFolder) throws IOException {
            if (!expected.regular()) throw new Refused("not regular");
            Path file = Paths.get(path);
            atGap("open", path);
            FileChannel channel = openRead(file);
            try {
                sameFile(lstat(path), expected); // the JDK has no fstat: the name must still be the file that was opened
                under(file.toRealPath().toString(), realFolder);
                return new Opened(Channels.newInputStream(channel), channel.size(), null);
            } catch (IOException | RuntimeException refused) {
                try { channel.close(); } catch (IOException ignored) { }
                throw refused;
            }
        }

        /**
         * The JDK has no O_NONBLOCK, and an O_RDONLY open of a FIFO swapped in for the file after its lstat would wait for a writer for good, holding the scan lock (a listing) or a
         * handler (the file route). Linux does not block an O_RDWR open of a FIFO, so this branch opens the file read-write: the call returns at once whatever is at the path, no
         * thread waits and nothing reopens the path to wake one. {@link #open} then compares the path's lstat with the one expected and closes the descriptor when it is not that
         * regular file. A regular file this process may not write is refused here (a workstation test server, which serves files it was given; the device's branch opens with O_NONBLOCK).
         */
        private static FileChannel openRead(Path file) throws IOException {
            return FileChannel.open(file, StandardOpenOption.READ, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
        }
    }

    /** The app: android.system.Os (loaded only here, never on the workstation's JDK). */
    private static final class AndroidFs implements Fs {
        private static Stat of(android.system.StructStat s) { return new Stat(s.st_mode, s.st_nlink, s.st_dev, s.st_ino, s.st_size); }

        @Override public Stat lstat(String path) throws IOException {
            try { return of(android.system.Os.lstat(path)); }
            catch (android.system.ErrnoException failed) { throw new Refused("lstat"); }
        }

        @Override public String realFolder(String path, Stat stat) throws IOException {
            FileDescriptor fd = null;
            try {
                fd = android.system.Os.open(path, android.system.OsConstants.O_RDONLY | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_NONBLOCK, 0);
                android.system.StructStat opened = android.system.Os.fstat(fd);
                if (!android.system.OsConstants.S_ISDIR(opened.st_mode) || opened.st_dev != stat.dev || opened.st_ino != stat.ino) throw new Refused("folder");
                return name(fd);
            } catch (android.system.ErrnoException failed) {
                throw new Refused("folder");
            } finally {
                close(fd);
            }
        }

        @Override public Dir openDir(String path, String realFolder) throws IOException { return hold(path, realFolder); }

        @Override public Dir pinDir(String path, String realFolder) throws IOException { return hold(path, realFolder); }

        @Override public Dir openDirIn(Dir parent, String name) throws IOException {
            return hold(parent.path + "/" + name, null); // inside a held folder, by one name, O_NOFOLLOW: nothing to compare the kernel's name with
        }

        /** Opens the folder at {@code path} (a descriptor's own name and one more name, or a folder of the task) and holds it; {@code realFolder}, when given, must be it or contain it. */
        private static Dir hold(String path, String realFolder) throws IOException {
            FileDescriptor fd = null;
            android.os.ParcelFileDescriptor anchor = null;
            try {
                fd = android.system.Os.open(path, android.system.OsConstants.O_RDONLY | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_NONBLOCK, 0); // OsConstants has no O_DIRECTORY (its value differs by CPU): fstat says what was opened
                android.system.StructStat held = android.system.Os.fstat(fd);
                if (!android.system.OsConstants.S_ISDIR(held.st_mode)) throw new Refused("folder");
                anchor = android.os.ParcelFileDescriptor.dup(fd); // the int of a FileDescriptor is not public API; a dup's is
                String anchored = "/proc/self/fd/" + anchor.getFd();
                if (realFolder != null) {
                    String real = android.system.Os.readlink(anchored); // the kernel's name for the opened folder: where it really is
                    if (!real.equals(realFolder)) under(real, realFolder);
                }
                final android.os.ParcelFileDescriptor keep = anchor;
                anchor = null;
                return new Dir(anchored, true, held.st_dev, held.st_ino, null, new Runnable() { @Override public void run() { try { keep.close(); } catch (IOException ignored) { } } });
            } catch (android.system.ErrnoException failed) {
                throw new Refused("folder");
            } finally {
                close(fd);
                if (anchor != null) { try { anchor.close(); } catch (IOException ignored) { } }
            }
        }

        @Override public Opened openFileIn(Dir parent, String name) throws IOException {
            FileDescriptor fd = null;
            try {
                fd = android.system.Os.open(parent.path + "/" + name, android.system.OsConstants.O_RDONLY | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_NONBLOCK, 0);
                android.system.StructStat opened = android.system.Os.fstat(fd);
                if (!android.system.OsConstants.S_ISREG(opened.st_mode) || opened.st_nlink != 1) throw new Refused("descriptor"); // a hard link to a file elsewhere passes every path test
                final FileDescriptor owned = fd;
                Opened result = new Opened(new FileInputStream(owned), opened.st_size, null, new Runnable() { @Override public void run() { close(owned); } });
                fd = null;
                return result;
            } catch (android.system.ErrnoException failed) {
                throw new Refused("open");
            } finally {
                close(fd);
            }
        }

        @Override public Opened open(String path, Stat expected, String realFolder) throws IOException {
            FileDescriptor fd = null;
            try {
                fd = android.system.Os.open(path, android.system.OsConstants.O_RDONLY | android.system.OsConstants.O_NOFOLLOW | android.system.OsConstants.O_NONBLOCK, 0);
                android.system.StructStat opened = android.system.Os.fstat(fd);
                sameFile(of(opened), expected);
                under(name(fd), realFolder);
                // FileInputStream(FileDescriptor) borrows the descriptor: its close() leaves it open. The Opened owns it and closes it with Os.close (a second close is harmless).
                final FileDescriptor owned = fd;
                Opened result = new Opened(new FileInputStream(owned), opened.st_size, null, new Runnable() { @Override public void run() { close(owned); } });
                fd = null;
                return result;
            } catch (android.system.ErrnoException failed) {
                throw new Refused("open");
            } finally {
                close(fd);
            }
        }

        /** What /proc/self/fd/<n> says the descriptor is: the kernel's own name, which a swapped component cannot fake. */
        private static String name(FileDescriptor fd) throws IOException, android.system.ErrnoException {
            android.os.ParcelFileDescriptor copy = android.os.ParcelFileDescriptor.dup(fd); // the int of a FileDescriptor is not public API; a dup's is
            try { return android.system.Os.readlink("/proc/self/fd/" + copy.getFd()); }
            finally { copy.close(); }
        }

        private static void close(FileDescriptor fd) {
            if (fd == null) return;
            try { android.system.Os.close(fd); } catch (android.system.ErrnoException ignored) { }
        }
    }
}
