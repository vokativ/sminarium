package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.ByteBuffer;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.OpenOption;
import java.util.Arrays;
import java.util.HashSet;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;

/**
 * POST /v1/acp/sessions/&lt;id&gt;/files (docs/ACP.md section 6.3): puts files the phone sends into a session's work directory. The work
 * directory is where an agent writes, so nothing in it is trusted: a name that already exists is never overwritten (the next free name is
 * taken), no path component may be a symbolic link, and every file is checked and decoded before the first byte is written, so a refused
 * request leaves nothing behind. Plain Java, no Android classes.
 */
final class AcpUploads {
    static final int MAX_FILES = 16;
    /** Room kept in a request for the JSON around the data (the same figure the phone uses). */
    static final long OVERHEAD = 64 * 1024;

    private AcpUploads() { }

    /** A request that cannot be served, as the status and code of docs/ACP.md section 11. */
    static final class Refused extends Exception {
        private static final long serialVersionUID = 1L;
        final int status;
        final String code;

        Refused(int status, String code, String message) { super(message); this.status = status; this.code = code; }
    }

    static final class Stored {
        final String name, path, uri;
        final long size;
        final boolean renamed;

        Stored(String name, String path, String uri, long size, boolean renamed) { this.name = name; this.path = path; this.uri = uri; this.size = size; this.renamed = renamed; }

        Map<String, Object> toJson() {
            return AcpJson.object("name", name, "path", path, "uri", uri, "size", AcpJson.num(size), "renamed", Boolean.valueOf(renamed));
        }
    }

    private static final class Pending {
        final String name;
        final byte[] data;

        Pending(String name, byte[] data) { this.name = name; this.data = data; }
    }

    /** Writes {@code files} (relative name to base64) under {@code work}; {@code bodyBytes} is the host's request limit. */
    static List<Stored> store(File work, Map<String, Object> files, long bodyBytes) throws Refused {
        if (files == null || files.isEmpty()) throw new Refused(400, "bad_request", "files: a map of name to base64, at least one");
        if (files.size() > MAX_FILES) throw new Refused(400, "bad_request", "at most " + MAX_FILES + " files in one request");
        long budget = Math.max(0, bodyBytes - OVERHEAD), total = 0;
        List<Pending> pending = new ArrayList<>();
        for (Map.Entry<String, Object> entry : files.entrySet()) {
            String name = JobServer.relative(entry.getKey());
            if (name == null) throw new Refused(400, "bad_request", "bad file name " + entry.getKey());
            if (!(entry.getValue() instanceof String)) throw new Refused(400, "bad_request", "the data of " + name + " must be base64 text");
            String text = (String) entry.getValue();
            if (text.length() % 4 != 0) throw new Refused(400, "bad_request", "bad base64 for " + name);
            if ((long) text.length() / 4 * 3 > budget - total + 2) throw new Refused(413, "too_large", "the files are larger than this device takes in one request");
            byte[] data;
            try {
                data = Base64.getDecoder().decode(text);
            } catch (IllegalArgumentException bad) {
                throw new Refused(400, "bad_request", "bad base64 for " + name);
            }
            total += data.length;
            if (total > budget) throw new Refused(413, "too_large", "the files are larger than this device takes in one request");
            pending.add(new Pending(name, data));
        }
        List<Stored> done = new ArrayList<>();
        List<Made> made = new ArrayList<>();
        Path root = null;
        try {
            Path top = work.toPath();
            // the work directory is where an agent writes: a link in its place (or no directory) is not a root to write under
            BasicFileAttributes topAttrs = Files.readAttributes(top, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            if (topAttrs.isSymbolicLink() || !topAttrs.isDirectory()) throw new Refused(500, "internal", "the work directory is not a plain directory");
            root = top.toRealPath();
            for (Pending file : pending) done.add(write(root, file, made));
            return done;
        } catch (Refused refused) {
            undo(root, made);
            throw refused;
        } catch (IOException failed) {
            undo(root, made);
            throw new Refused(500, "internal", "cannot write the files");
        }
    }

    /** Test seam (tests/AcpCoreCheck): called before each directory or file is created and before each is undone, so a test can swap a path for a link at exactly that moment (it may throw IOException). */
    interface Seam { void at(String stage, Path path) throws IOException; }

    static volatile Seam seam;

    private static void at(String stage, Path path) throws IOException {
        Seam hook = seam;
        if (hook != null) hook.at(stage, path);
    }

    /**
     * What this request created: the path and the file key the filesystem gave it at creation. Undo deletes by that identity, never by re-resolving a path that an
     * agent can have turned into a link since.
     */
    private static final class Made {
        final Path path;
        final Object key;
        final boolean directory;

        Made(Path path, Object key, boolean directory) { this.path = path; this.key = key; this.directory = directory; }
    }

    private static Made identity(Path path, boolean directory) throws IOException {
        BasicFileAttributes attrs = Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
        return new Made(path, attrs.fileKey(), directory);
    }

    /** Whether the object at the path is still the one that was created: not a link, the same kind, the same file key. (A filesystem without file keys falls back to the parent check alone.) */
    private static boolean still(Made made) {
        try {
            BasicFileAttributes attrs = Files.readAttributes(made.path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            if (attrs.isSymbolicLink() || attrs.isDirectory() != made.directory) return false;
            return made.key == null || made.key.equals(attrs.fileKey());
        } catch (IOException gone) {
            return false;
        }
    }

    /** Removes only what this request created, newest first: an object whose identity changed, or whose parent now leads outside the work directory, is left alone. */
    private static void undo(Path root, List<Made> made) {
        for (int i = made.size() - 1; i >= 0; i--) {
            Made one = made.get(i);
            try {
                at("rollback", one.path);
                if (root != null && !one.path.getParent().toRealPath().startsWith(root)) continue;
                if (still(one)) Files.delete(one.path); // a directory with content is not deleted
            } catch (IOException | RuntimeException left) {
                // left in place: never deleted by a path that no longer is the object's own
            }
        }
    }

    private static Stored write(Path root, Pending file, List<Made> made) throws Refused, IOException {
        String[] parts = file.name.split("/");
        Path directory = root;
        for (int i = 0; i < parts.length - 1; i++) {
            directory = directory.resolve(parts[i]);
            if (Files.isSymbolicLink(directory)) throw new Refused(400, "bad_request", "bad file name " + file.name);
            if (!Files.exists(directory, LinkOption.NOFOLLOW_LINKS)) {
                at("mkdir", directory);
                Files.createDirectory(directory);
                Made created = identity(directory, true);
                made.add(created);
                if (!directory.getParent().toRealPath().startsWith(root)) { // the parent was swapped for a link: what was created is not under work
                    if (still(created)) Files.delete(directory);
                    made.remove(created);
                    throw new Refused(400, "bad_request", "bad file name " + file.name);
                }
            }
            else if (!Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS)) throw new Refused(400, "bad_request", "bad file name " + file.name);
        }
        if (!directory.toRealPath().startsWith(root)) throw new Refused(400, "bad_request", "bad file name " + file.name);
        String leaf = parts[parts.length - 1];
        int dot = leaf.lastIndexOf('.');
        String stem = dot > 0 ? leaf.substring(0, dot) : leaf, extension = dot > 0 ? leaf.substring(dot) : "";
        for (int attempt = 1; attempt < 1000; attempt++) {
            String candidate = attempt == 1 ? leaf : stem + "-" + attempt + extension;
            Path target = directory.resolve(candidate);
            at("write", target);
            SeekableByteChannel channel;
            try {
                channel = Files.newByteChannel(target, new HashSet<OpenOption>(Arrays.<OpenOption>asList(StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS))); // CREATE_NEW and NOFOLLOW_LINKS: never a link at the end
            } catch (java.nio.file.FileAlreadyExistsException taken) {
                continue;
            }
            try {
                Made created = identity(target, false);
                made.add(created);
                // verify after create: the path the file was created through must still lead into work (a directory swapped for a link between the check and the create put it elsewhere); it is removed by its identity, before any byte is written
                BasicFileAttributes attrs = Files.readAttributes(target, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
                if (!target.getParent().toRealPath().startsWith(root) || attrs.isSymbolicLink() || !attrs.isRegularFile()) {
                    channel.close();
                    if (still(created)) Files.delete(target);
                    made.remove(created);
                    throw new Refused(400, "bad_request", "bad file name " + file.name);
                }
                ByteBuffer buffer = ByteBuffer.wrap(file.data);
                while (buffer.hasRemaining()) channel.write(buffer);
            } finally {
                channel.close();
            }
            String stored = root.relativize(target).toString().replace(File.separatorChar, '/');
            return new Stored(stored, target.toString(), AcpUri.file(target.toString()), file.data.length, attempt > 1);
        }
        throw new Refused(409, "busy", "too many files with that name");
    }
}
