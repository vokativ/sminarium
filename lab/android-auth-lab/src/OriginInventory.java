package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.function.BooleanSupplier;

/**
 * The https origins the browser's pages have touched since its last wipe, kept on disk so a killed app wipes them at the next start
 * (BrowserHost, docs/BROWSER.md). Plain Java, so tests/OriginInventoryCheck.java runs it on a JVM.
 *
 * <p>An origin is served only once it is on disk. Taint, membership, the cap and the write all happen under this object's lock, so two
 * requests at the cap cannot both be admitted. A file with more than {@link #MAX} origins is loaded whole, never cut: every origin in it
 * gets its wipe, and no new origin is admitted until a wipe has emptied it.
 */
final class OriginInventory {
    /** Most origins one inventory records; the browser refuses a new origin past it and closes. */
    static final int MAX = 300;

    /** Writes the whole file or throws; BrowserHost writes through a temp file with mode 0600. */
    interface Writer {
        void write(File file, byte[] bytes) throws Exception;
    }

    private final File file;
    private final Writer writer;
    /** Origins on disk, in the order they were recorded. Guarded by `this`. */
    private final Set<String> origins = new LinkedHashSet<String>();
    private final boolean unreadable;

    /** Reads `file` whole. Unreadable, or holding a line that is not an https origin (so not a wipe the browser can run), sets {@link #unreadable()}. */
    OriginInventory(File file, Writer writer) {
        this.file = file;
        this.writer = writer;
        boolean bad = false;
        try {
            if (file.isFile()) {
                for (String line : new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).split("\n")) {
                    String origin = line.trim();
                    if (origin.isEmpty()) continue;
                    if (origin.startsWith("https://")) origins.add(origin);
                    else bad = true;
                }
            }
        } catch (IOException failed) {
            bad = true;
        }
        unreadable = bad;
    }

    /** Whether the file existed and could not be read as a list of https origins: the browser must not be reused. */
    boolean unreadable() {
        return unreadable;
    }

    File file() {
        return file;
    }

    /**
     * Admits `origin`: true only when the browser is not tainted and the origin is on disk (already, or written now). False when tainted,
     * when the inventory is full, or when the write failed (then `writeFailed` is true and the caller closes the browser). The taint is
     * read under the lock, so a taint set before this call returns is seen.
     */
    synchronized boolean admit(String origin, BooleanSupplier tainted, boolean[] writeFailed) {
        if (tainted.getAsBoolean()) return false;
        if (origins.contains(origin)) return true;
        if (origins.size() >= MAX) return false;
        Set<String> next = new LinkedHashSet<String>(origins);
        next.add(origin);
        if (!save(next)) {
            writeFailed[0] = true;
            return false;
        }
        origins.add(origin);
        return true;
    }

    /** A copy of the origins now recorded (what a wipe must visit). */
    synchronized List<String> snapshot() {
        return new ArrayList<String>(origins);
    }

    synchronized boolean isEmpty() {
        return origins.isEmpty();
    }

    synchronized int size() {
        return origins.size();
    }

    /** Forgets `wiped` (origins a confirmed wipe covered); one admitted since the snapshot stays. True when the file now matches; false when the write failed. */
    synchronized boolean forget(Collection<String> wiped) {
        Set<String> next = new LinkedHashSet<String>(origins);
        next.removeAll(wiped);
        if (!save(next)) return false;
        origins.removeAll(wiped);
        return true;
    }

    private boolean save(Set<String> all) {
        StringBuilder text = new StringBuilder();
        for (String origin : all) text.append(origin).append('\n');
        try {
            writer.write(file, text.toString().getBytes(StandardCharsets.UTF_8));
            return true;
        } catch (Exception error) {
            return false;
        }
    }
}
