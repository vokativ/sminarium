package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.Stream;

/**
 * The races of src/AcpWorkFiles.java (docs/ACP.md section 4, GET .../ls and .../file) on cue, on the workstation's JDK branch: a folder swapped for a link after the walk's
 * NOFOLLOW check and before it is read (a folder that is listed, one that is only counted, and the task folder itself), and a FIFO swapped in for a file after its lstat and before its
 * open. {@code AcpWorkFiles.testGap} is the cue: it runs just before the read or the open, which is the moment an agent would have to win. Prints PASS or FAIL per check
 * ("FAIL name", a tab, the reason) and ALL PASS at the end; run by tests/test_acp_files_route.py, which sets ACP_REDACTION_RULES as it does for AcpServe. Not shipped.
 */
public final class AcpWorkFilesRaceCheck {
    interface Body { void run() throws Exception; }

    static int failures;
    static final ExecutorService POOL = Executors.newCachedThreadPool(task -> {
        Thread thread = new Thread(task, "race-check");
        thread.setDaemon(true);
        return thread;
    });

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + String.valueOf(error).replace('\n', ' ').replace('\t', ' '));
        } finally {
            AcpWorkFiles.testGap = null;
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static void eq(Object expected, Object actual, String what) { if (!java.util.Objects.equals(expected, actual)) throw new AssertionError(what + ": expected " + expected + " but was " + actual); }

    /** A session directory with an empty work folder, and a folder outside it holding names that must never be reported. */
    static final class Scene {
        final File session;
        final Path work, outside;

        Scene() throws IOException {
            Path root = Files.createTempDirectory("work-files-race").toRealPath();
            session = root.resolve("session").toFile();
            work = root.resolve("session/work");
            outside = root.resolve("outside");
            Files.createDirectories(work);
            Files.createDirectories(outside.resolve("deep"));
            for (String name : new String[] {"leak.txt", "leak2.txt", "leak3.txt", "deep/leak4.txt", "deep/leak5.txt"}) Files.write(outside.resolve(name), "outside".getBytes(StandardCharsets.UTF_8));
        }

        Path put(String relative, String text) throws IOException {
            Path path = work.resolve(relative);
            Files.createDirectories(path.getParent());
            return Files.write(path, text.getBytes(StandardCharsets.UTF_8));
        }

        void close() throws IOException {
            try (Stream<Path> walk = Files.walk(outside.getParent())) {
                walk.sorted(Comparator.reverseOrder()).forEach(path -> path.toFile().delete());
            }
        }
    }

    /** Replaces {@code path} (a file or a folder with what is in it) by a symbolic link to {@code target}. */
    static void swapForLink(Path path, Path target) throws IOException {
        if (Files.isDirectory(path, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            try (Stream<Path> walk = Files.walk(path)) {
                walk.sorted(Comparator.reverseOrder()).forEach(inner -> inner.toFile().delete());
            }
        } else {
            Files.deleteIfExists(path);
        }
        Files.createSymbolicLink(path, target);
    }

    static void swapForFifo(Path path) throws Exception {
        Files.deleteIfExists(path);
        Process made = new ProcessBuilder("mkfifo", path.toString()).inheritIO().start();
        if (made.waitFor() != 0) throw new IOException("mkfifo failed");
    }

    static List<String> paths(Map<String, Object> listing) {
        List<String> out = new ArrayList<>();
        for (Object entry : (List<?>) listing.get("entries")) out.add(String.valueOf(((Map<?, ?>) entry).get("path")));
        return out;
    }

    static String generated(Map<String, Object> listing, String folder) {
        for (Object entry : (List<?>) listing.get("generated")) if (folder.equals(((Map<?, ?>) entry).get("path"))) return AcpJson.write(entry);
        return null;
    }

    /** The result of {@code call}, which must come back within {@code seconds}; the thread that blocked is left behind (a daemon) and the check fails. */
    static <T> T within(int seconds, Callable<T> call, String what) throws Exception {
        Future<T> future = POOL.submit(call);
        try {
            return future.get(seconds, TimeUnit.SECONDS);
        } catch (TimeoutException blocked) {
            throw new AssertionError(what + " was still blocked after " + seconds + " s");
        }
    }

    /** True while any thread is inside the native open (a FIFO that waits for a writer would keep it there; the JDK branch opens read-write, which returns at once). */
    static boolean openerStuck() {
        for (Map.Entry<Thread, StackTraceElement[]> thread : Thread.getAllStackTraces().entrySet()) {
            for (StackTraceElement frame : thread.getValue()) if (frame.getMethodName().equals("open0")) return true;
        }
        return false;
    }

    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();

        check("race: a pinned folder replaced by another real folder in the gap of a file's open reads nothing of the replacement", () -> {
            Scene scene = new Scene();
            try {
                scene.put("a.txt", "checked");
                AcpWorkFiles.Pinned pinned = AcpWorkFiles.pin(scene.work.toFile());
                try {
                    AcpWorkFiles.Opened first = pinned.open("a.txt", () -> { });
                    expect(new String(first.head(100), StandardCharsets.UTF_8).equals("checked"), "without a swap the file is read");
                    first.close();
                    AtomicBoolean swapped = new AtomicBoolean();
                    AcpWorkFiles.testGap = (what, path) -> {
                        if (what.equals("open") && swapped.compareAndSet(false, true)) {
                            try {
                                Files.move(scene.work, scene.work.resolveSibling("work-moved"));
                                scene.put("a.txt", "replacement"); // a real folder, not a link, with a single-link file of the same name
                            } catch (IOException failed) { throw new IllegalStateException(failed); }
                        }
                    };
                    String got;
                    try {
                        AcpWorkFiles.Opened opened = pinned.open("a.txt", () -> { });
                        try { got = new String(opened.head(100), StandardCharsets.UTF_8); } finally { opened.close(); }
                    } catch (AcpWorkFiles.Refused expected) { got = "refused"; }
                    expect(swapped.get(), "the cue never fired");
                    expect(got.equals("checked"), "what the pinned folder gave was not its own file: " + got); // the folder that was checked, moved away: never the replacement
                } finally { pinned.close(); }
            } finally { scene.close(); }
        });

        check("race: at each depth (a child of the folder, a middle folder, the leaf) a link or a replaced folder put in after the check gives no byte from outside the checked folder or from the replacement", () -> {
            final String[] names = {"d1", "d2", "leaf.txt"};
            for (int depth = 0; depth < 3; depth++) {
                for (final String attack : new String[] {"link", "replace"}) {
                    Scene scene = new Scene();
                    try {
                        final int d = depth;
                        scene.put("d1/d2/leaf.txt", "checked");
                        Files.createDirectories(scene.outside.resolve("d2"));
                        Files.write(scene.outside.resolve("d2/leaf.txt"), "outside".getBytes(StandardCharsets.UTF_8));
                        Files.write(scene.outside.resolve("leaf.txt"), "outside".getBytes(StandardCharsets.UTF_8));
                        final Path[] entries = {scene.work.resolve("d1"), scene.work.resolve("d1/d2"), scene.work.resolve("d1/d2/leaf.txt")};
                        final Path[] parents = {scene.work, scene.work.resolve("d1"), scene.work.resolve("d1/d2")};
                        final Path target = d == 2 ? scene.outside.resolve("leaf.txt") : scene.outside; // d1 -> outside (holds d2/leaf.txt), d2 -> outside (holds leaf.txt), the leaf -> a file
                        AcpWorkFiles.Pinned pinned = AcpWorkFiles.pin(scene.work.toFile());
                        try {
                            final AtomicBoolean fired = new AtomicBoolean();
                            AcpWorkFiles.testGap = (what, path) -> {
                                if (what.equals(d < 2 ? "step" : "open") && path.endsWith("/" + names[d]) && fired.compareAndSet(false, true)) {
                                    try {
                                        if (attack.equals("link")) {
                                            swapForLink(entries[d], target);
                                        } else {
                                            Files.move(parents[d], parents[d].resolveSibling(parents[d].getFileName() + "-moved"));
                                            Path rebuilt = parents[d];
                                            Files.createDirectory(rebuilt);
                                            for (int i = d; i < 3; i++) {
                                                rebuilt = rebuilt.resolve(names[i]);
                                                if (i < 2) Files.createDirectory(rebuilt); else Files.write(rebuilt, "replacement".getBytes(StandardCharsets.UTF_8));
                                            }
                                        }
                                    } catch (IOException failed) { throw new IllegalStateException(failed); }
                                }
                            };
                            String got;
                            try {
                                AcpWorkFiles.Opened opened = pinned.open("d1/d2/leaf.txt", () -> { });
                                try { got = new String(opened.head(100), StandardCharsets.UTF_8); } finally { opened.close(); }
                            } catch (AcpWorkFiles.Refused refused) { got = "refused"; }
                            String what = "depth " + d + " " + attack;
                            expect(fired.get(), what + ": the cue never fired");
                            if (attack.equals("link")) expect(got.equals("refused"), what + ": a link in the way was followed: " + got);
                            else expect(got.equals("checked"), what + ": the held folder's own file is what comes, never the replacement: " + got);
                        } finally { AcpWorkFiles.testGap = null; pinned.close(); }
                    } finally { scene.close(); }
                }
            }
        });

        check("race: a name with .., ., an empty part, a trailing or leading slash, a hidden part or a backslash is refused before anything is opened (no multi-part name reaches an open)", () -> {
            Scene scene = new Scene();
            try {
                scene.put("d1/leaf.txt", "checked");
                Files.write(scene.outside.resolve("leak.txt"), "outside".getBytes(StandardCharsets.UTF_8));
                AcpWorkFiles.Pinned pinned = AcpWorkFiles.pin(scene.work.toFile());
                try {
                    final AtomicInteger touched = new AtomicInteger();
                    AcpWorkFiles.testGap = (what, path) -> touched.incrementAndGet();
                    final int[] released = {0};
                    for (String bad : new String[] {"../outside/leak.txt", "d1/../leaf.txt", "./d1/leaf.txt", "d1/./leaf.txt", "d1//leaf.txt", "d1/", "/d1/leaf.txt", "", "d1\\leaf.txt", ".hidden/leaf.txt", "d1/.leaf.txt", "d1/leaf.txt/.."}) {
                        try { pinned.open(bad, () -> released[0]++).close(); throw new AssertionError("opened " + bad); } catch (AcpWorkFiles.Refused expected) { /* refused */ }
                    }
                    expect(touched.get() == 0, "a refused name still reached an open or a step: " + touched.get());
                    expect(released[0] == 12, "every refusal released the caller's hold once: " + released[0]);
                    AcpWorkFiles.Opened good = pinned.open("d1/leaf.txt", () -> { });
                    try { expect(new String(good.head(100), StandardCharsets.UTF_8).equals("checked"), "a plain name still opens"); } finally { good.close(); }
                } finally { AcpWorkFiles.testGap = null; pinned.close(); }
            } finally { scene.close(); }
        });

        check("media store: writers of one folder (the broker's spill and the preview route) keep it inside its 64 MiB and 256 files, and none fails", () -> {
            Scene scene = new Scene();
            final Path mediaRoot = scene.outside.getParent();
            try {
            final java.nio.file.Path dir = mediaRoot.resolve("media");
            final java.util.concurrent.atomic.AtomicInteger failed = new java.util.concurrent.atomic.AtomicInteger();
            final java.util.concurrent.CountDownLatch start = new java.util.concurrent.CountDownLatch(1);
            List<Thread> writers = new ArrayList<>();
            for (int w = 0; w < 8; w++) {
                final int who = w;
                Thread writer = new Thread(() -> {
                    try {
                        start.await();
                        for (int i = 0; i < 12; i++) {
                            byte[] blob = new byte[3 << 20];
                            new java.util.Random(who * 1000L + i).nextBytes(blob);
                            AcpOutputImages.store(dir, blob);
                        }
                    } catch (Throwable broken) {
                        failed.incrementAndGet();
                    }
                });
                writers.add(writer);
                writer.start();
            }
            start.countDown();
            for (Thread writer : writers) writer.join();
            long total = 0;
            int files = 0;
            try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) {
                for (java.nio.file.Path entry : entries) { if (entry.getFileName().toString().matches("[0-9a-f]{64}")) { files++; total += Files.size(entry); } }
            }
            eq(0, failed.get(), "no write failed");
            expect(total <= (64L << 20) && files <= 256, "inside the caps: " + files + " files, " + total + " bytes");
            } finally { scene.close(); }
        });

        check("media store: a reply is stored as one step: its own blobs are never evicted for each other, a reused blob is the newest, and a reply that cannot fit fails and drops nothing", () -> {
            Scene scene = new Scene();
            final Path mediaRoot = scene.outside.getParent();
            try {
            final java.nio.file.Path dir = mediaRoot.resolve("media-keep");
            byte[][] blobs = new byte[256][];
            String[] names = new String[256];
            for (int i = 0; i < 256; i++) {
                blobs[i] = ("blob " + i).getBytes(java.nio.charset.StandardCharsets.UTF_8);
                names[i] = AcpOutputImages.store(dir, blobs[i]);
                Files.setLastModifiedTime(dir.resolve(names[i]), java.nio.file.attribute.FileTime.fromMillis(1_000_000L + i * 1000L)); // blob 0 is the oldest, blob 255 the newest
            }
            // The store is full (256 files). A page reuses the oldest tile and adds a new one and a text.
            byte[] fresh = "a new tile".getBytes(java.nio.charset.StandardCharsets.UTF_8), words = "the text".getBytes(java.nio.charset.StandardCharsets.UTF_8);
            List<String> ids = AcpOutputImages.storeAll(dir, Arrays.asList(blobs[0], fresh, words));
            eq(3, ids.size(), "a name per blob, in order");
            eq(names[0], ids.get(0), "the reused tile keeps its name");
            for (String id : ids) expect(Files.exists(dir.resolve(id)), "every blob of the reply is there: " + id);
            expect(Files.getLastModifiedTime(dir.resolve(names[0])).toMillis() > 1_000_000L + 255 * 1000L, "a reused blob is the newest, not the next one dropped");
            expect(!Files.exists(dir.resolve(names[1])) && !Files.exists(dir.resolve(names[2])), "the two oldest others made the room");
            expect(Files.exists(dir.resolve(names[3])), "and no more than needed");
            int files = 0;
            try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) { for (java.nio.file.Path entry : entries) files++; }
            eq(256, files, "the folder is at its cap, not over");
            // A reply of 257 different blobs cannot fit whatever is dropped: nothing is dropped, the store says so.
            List<byte[]> tooMany = new ArrayList<>();
            for (int i = 0; i < 257; i++) tooMany.add(("another " + i).getBytes(java.nio.charset.StandardCharsets.UTF_8));
            try { AcpOutputImages.storeAll(dir, tooMany); throw new AssertionError("stored with no room"); }
            catch (java.io.IOException noRoom) { /* expected */ }
            int after = 0;
            try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) { for (java.nio.file.Path entry : entries) after++; }
            eq(256, after, "a refused reply dropped nothing and wrote nothing");
            } finally { scene.close(); }
        });

        check("media store: a reply that cannot be made to fit after some old blobs were moved aside puts them back, and a reply that fails after its first write leaves nothing of it", () -> {
            Scene scene = new Scene();
            try {
                final java.nio.file.Path dir = scene.outside.getParent().resolve("media-aside");
                String[] names = new String[256];
                for (int i = 0; i < 256; i++) {
                    names[i] = AcpOutputImages.store(dir, ("old " + i).getBytes(StandardCharsets.UTF_8));
                    Files.setLastModifiedTime(dir.resolve(names[i]), java.nio.file.attribute.FileTime.fromMillis(1_000_000L + i * 1000L));
                }
                List<byte[]> reply = new ArrayList<>();
                for (int i = 0; i < 3; i++) reply.add(("new " + i).getBytes(StandardCharsets.UTF_8)); // three more than the folder holds: three old ones must go
                AcpOutputImages.FAIL_DELETES.set(254); // 254 of the old ones are stuck: two can be moved aside, which is one short
                try { AcpOutputImages.storeAll(dir, reply); throw new AssertionError("stored without room"); }
                catch (IOException noRoom) { /* expected */ }
                finally { AcpOutputImages.FAIL_DELETES.set(0); }
                List<String> left = new ArrayList<>();
                try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) { for (java.nio.file.Path entry : entries) left.add(entry.getFileName().toString()); }
                java.util.Collections.sort(left);
                List<String> expected = new ArrayList<>(Arrays.asList(names));
                java.util.Collections.sort(expected);
                eq(expected, left, "every old blob is back, none of the reply is there, nothing is left aside");
                List<String> ids = AcpOutputImages.storeAll(dir, reply); // and with deletions working, the same reply fits
                for (String id : ids) expect(Files.exists(dir.resolve(id)), "the reply is whole afterwards: " + id);
                int files = 0;
                try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) { for (java.nio.file.Path entry : entries) files++; }
                eq(256, files, "at the cap, nothing held aside");
            } finally { scene.close(); }
        });

        check("media store: a write that fails after the first blob of a reply was written takes that blob back and keeps every old one", () -> {
            Scene scene = new Scene();
            try {
                final java.nio.file.Path dir = scene.outside.getParent().resolve("media-write");
                String[] names = new String[3];
                for (int i = 0; i < 3; i++) names[i] = AcpOutputImages.store(dir, ("old " + i).getBytes(StandardCharsets.UTF_8));
                List<byte[]> reply = new ArrayList<>();
                for (int i = 0; i < 3; i++) reply.add(("fresh " + i).getBytes(StandardCharsets.UTF_8));
                AcpOutputImages.FAIL_ON_WRITE.set(2); // the first blob is written, the second fails
                try { AcpOutputImages.storeAll(dir, reply); throw new AssertionError("stored through a failed write"); }
                catch (IOException failed) { /* expected */ }
                finally { AcpOutputImages.FAIL_ON_WRITE.set(0); }
                List<String> left = new ArrayList<>();
                try (java.nio.file.DirectoryStream<java.nio.file.Path> entries = Files.newDirectoryStream(dir)) { for (java.nio.file.Path entry : entries) left.add(entry.getFileName().toString()); }
                java.util.Collections.sort(left);
                List<String> expected = new ArrayList<>(Arrays.asList(names));
                java.util.Collections.sort(expected);
                eq(expected, left, "the first blob of the reply is gone again, every old one is there, no temporary file is left");
            } finally { scene.close(); }
        });

        check("media store: while a store has a blob moved aside, a reader waits and reads it back after a rollback, and the route's open answers busy at once", () -> {
            Scene scene = new Scene();
            try {
                java.nio.file.Path media = scene.session.toPath().resolve("media");
                byte[][] blobs = new byte[256][];
                String[] names = new String[256];
                for (int i = 0; i < 256; i++) {
                    blobs[i] = ("blob " + i).getBytes(StandardCharsets.UTF_8);
                    names[i] = AcpOutputImages.store(media, blobs[i]);
                    Files.setLastModifiedTime(media.resolve(names[i]), java.nio.file.attribute.FileTime.fromMillis(1_000_000L + i * 1000L));
                }
                File other = new File(scene.session.getParentFile(), "other-session");
                other.mkdirs();
                java.nio.file.Path otherMedia = other.toPath().resolve("media");
                String otherDigest = AcpOutputImages.store(otherMedia, "elsewhere".getBytes(StandardCharsets.UTF_8));
                final String digest = names[0]; // the oldest: the store below drops it, which moves it aside
                final java.util.concurrent.CountDownLatch inside = new java.util.concurrent.CountDownLatch(1), go = new java.util.concurrent.CountDownLatch(1);
                final java.util.concurrent.atomic.AtomicReference<Throwable> writerFailed = new java.util.concurrent.atomic.AtomicReference<>(), readerFailed = new java.util.concurrent.atomic.AtomicReference<>();
                final java.util.concurrent.atomic.AtomicReference<String> read = new java.util.concurrent.atomic.AtomicReference<>();
                AcpOutputImages.testHold = () -> { inside.countDown(); try { go.await(); } catch (InterruptedException stop) { throw new IllegalStateException(stop); } throw new IllegalStateException("injected: roll the store back"); };
                Thread writer = new Thread(() -> {
                    try { AcpOutputImages.storeAll(media, java.util.Collections.singletonList("a new blob".getBytes(StandardCharsets.UTF_8))); }
                    catch (Throwable failed) { writerFailed.set(failed); }
                });
                Thread reader = new Thread(() -> {
                    try { AcpWorkFiles.Opened file = AcpOutputImages.openMedia(scene.session, digest, () -> { }); try { read.set(new String(file.head(100), StandardCharsets.UTF_8)); } finally { file.close(); } }
                    catch (Throwable failed) { readerFailed.set(failed); }
                });
                try {
                    writer.start();
                    expect(inside.await(10, TimeUnit.SECONDS), "the store reached its hold");
                    expect(!Files.exists(media.resolve(digest)), "the oldest blob is moved aside while the store is under way");
                    expect(within(10, () -> AcpOutputImages.tryOpenMedia(scene.session, digest, () -> { }), "the route's open of a blob during a store") == null, "the route's open does not wait: busy");
                    AcpWorkFiles.Opened elsewhere = within(10, () -> AcpOutputImages.tryOpenMedia(other, otherDigest, () -> { }), "the open of another session's blob during a store");
                    expect(elsewhere != null, "a store in one session does not make another session's fetch busy");
                    elsewhere.close();
                    reader.start();
                    long end = System.nanoTime() + 10_000_000_000L;
                    while (AcpOutputImages.waiting(scene.session) == 0 && System.nanoTime() < end) Thread.sleep(10);
                    expect(AcpOutputImages.waiting(scene.session) == 1 && read.get() == null, "the reader is waiting for the lock, it did not see the name missing");
                } finally {
                    AcpOutputImages.testHold = null;
                    go.countDown();
                    writer.join(10_000);
                    reader.join(10_000);
                }
                expect(writerFailed.get() instanceof IllegalStateException, "the store was rolled back: " + writerFailed.get());
                expect(readerFailed.get() == null && "blob 0".equals(read.get()), "the reader read the restored blob: " + readerFailed.get() + " " + read.get());
                AcpWorkFiles.Opened again = AcpOutputImages.tryOpenMedia(scene.session, digest, () -> { });
                expect(again != null, "with no store under way the route's open gets the blob");
                again.close();
            } finally { AcpOutputImages.testHold = null; scene.close(); }
        });

        check("race: opens of one folder at once all succeed, and a FIFO or a file in the place of a folder in the path is refused at once", () -> {
            Scene scene = new Scene();
            try {
                scene.put("d1/leaf.txt", "checked");
                final java.util.concurrent.atomic.AtomicInteger bad = new java.util.concurrent.atomic.AtomicInteger();
                List<java.util.concurrent.Future<?>> runs = new ArrayList<>();
                for (int t = 0; t < 8; t++) {
                    runs.add(POOL.submit(() -> {
                        for (int i = 0; i < 40; i++) {
                            try {
                                AcpWorkFiles.Opened opened = AcpWorkFiles.open(scene.session, "work", "d1/leaf.txt", () -> { });
                                try { if (!new String(opened.head(100), StandardCharsets.UTF_8).equals("checked")) bad.incrementAndGet(); } finally { opened.close(); }
                            } catch (IOException refused) { bad.incrementAndGet(); }
                        }
                    }));
                }
                for (java.util.concurrent.Future<?> run : runs) run.get(60, TimeUnit.SECONDS);
                expect(bad.get() == 0, bad.get() + " of 320 opens of the same folder at once were refused or wrong");
                swapForFifo(scene.work.resolve("p"));
                Files.write(scene.work.resolve("f"), "x".getBytes(StandardCharsets.UTF_8));
                long start = System.nanoTime();
                for (String name : new String[] {"p/leaf.txt", "f/leaf.txt"}) {
                    Object outcome = within(10, () -> {
                        try { return AcpWorkFiles.open(scene.session, "work", name, () -> { }); }
                        catch (AcpWorkFiles.Refused refused) { return refused; }
                    }, "the open of " + name);
                    expect(outcome instanceof AcpWorkFiles.Refused, name + " must be refused: " + outcome);
                }
                expect((System.nanoTime() - start) / 1_000_000L < 3_000, "a FIFO in the path made the open wait");
                long end = System.nanoTime() + 3_000_000_000L;
                while (openerStuck() && System.nanoTime() < end) Thread.sleep(50);
                expect(!openerStuck(), "an open is waiting on the FIFO");
            } finally { scene.close(); }
        });

        check("race: closing a pinned folder waits for an open that is under way, and refuses one that comes after (its descriptor number is not given away under an open)", () -> {
            Scene scene = new Scene();
            try {
                scene.put("a.txt", "checked");
                final AcpWorkFiles.Pinned pinned = AcpWorkFiles.pin(scene.work.toFile());
                final java.util.concurrent.CountDownLatch inside = new java.util.concurrent.CountDownLatch(1), release = new java.util.concurrent.CountDownLatch(1);
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("open")) {
                        inside.countDown();
                        try { release.await(); } catch (InterruptedException stop) { throw new IllegalStateException(stop); }
                    }
                };
                final AtomicBoolean opened = new AtomicBoolean(), closed = new AtomicBoolean();
                Thread opening = new Thread(() -> { try { pinned.open("a.txt", () -> { }).close(); opened.set(true); } catch (IOException refused) { /* not expected */ } });
                opening.start();
                expect(inside.await(10, java.util.concurrent.TimeUnit.SECONDS), "the open reached its gap");
                Thread closing = new Thread(() -> { pinned.close(); closed.set(true); });
                closing.start();
                Thread.sleep(300);
                expect(!closed.get(), "close waits while an open is under way");
                release.countDown();
                opening.join(10_000);
                closing.join(10_000);
                expect(opened.get() && closed.get(), "the open finished, then the close");
                boolean refused = false;
                try { pinned.open("a.txt", () -> { }).close(); } catch (AcpWorkFiles.Refused expected) { refused = true; }
                expect(refused, "no open starts on a closed folder");
            } finally { AcpWorkFiles.testGap = null; scene.close(); }
        });

        check("race: a folder swapped for a link after the walk's NOFOLLOW check lists none of the names outside the task folder", () -> {
            Scene scene = new Scene();
            try {
                scene.put("top.txt", "top");
                scene.put("sub/a.txt", "a");
                scene.put("control/b.txt", "b");
                List<String> before = paths(AcpWorkFiles.list(scene.session, null, false));
                expect(before.equals(List.of("control/b.txt", "sub/a.txt", "top.txt")), "without a swap: " + before);
                AtomicBoolean swapped = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("dir") && path.endsWith("/work/sub") && swapped.compareAndSet(false, true)) {
                        try { swapForLink(scene.work.resolve("sub"), scene.outside); } catch (IOException failed) { throw new IllegalStateException(failed); }
                    }
                };
                Map<String, Object> listing = AcpWorkFiles.list(scene.session, null, false);
                expect(swapped.get(), "the cue never fired for sub");
                List<String> after = paths(listing);
                expect(after.equals(List.of("control/b.txt", "top.txt")), "with the swap: " + after);
                for (String name : after) expect(!name.contains("leak"), "a name from outside the task folder: " + name);
            } finally { scene.close(); }
        });

        check("race: a deeper folder swapped for a link is dropped too, and its sibling files are kept", () -> {
            Scene scene = new Scene();
            try {
                scene.put("a/keep.txt", "k");
                scene.put("a/b/c.txt", "c");
                AtomicBoolean swapped = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("dir") && path.endsWith("/work/a/b") && swapped.compareAndSet(false, true)) {
                        try { swapForLink(scene.work.resolve("a/b"), scene.outside); } catch (IOException failed) { throw new IllegalStateException(failed); }
                    }
                };
                List<String> names = paths(AcpWorkFiles.list(scene.session, null, true));
                expect(swapped.get(), "the cue never fired for a/b");
                expect(names.equals(List.of("a/keep.txt")), "listed: " + names);
            } finally { scene.close(); }
        });

        check("race: the task folder itself swapped for a link between the folder check and the walk lists nothing", () -> {
            Scene scene = new Scene();
            try {
                scene.put("real.txt", "r");
                AtomicBoolean swapped = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("dir") && path.endsWith("/session/work") && swapped.compareAndSet(false, true)) {
                        try { swapForLink(scene.work, scene.outside); } catch (IOException failed) { throw new IllegalStateException(failed); }
                    }
                };
                Map<String, Object> listing = AcpWorkFiles.list(scene.session, null, false);
                expect(swapped.get(), "the cue never fired for the task folder");
                expect(paths(listing).isEmpty(), "listed: " + paths(listing));
            } finally { scene.close(); }
        });

        check("race: a noise folder swapped for a link is counted as empty, not as the folder it points to, and a folder inside it likewise", () -> {
            Scene scene = new Scene();
            try {
                scene.put("node_modules/direct.js", "d");
                scene.put("node_modules/pkg/inner.js", "i");
                scene.put("build/out.js", "o");
                scene.put("dist/one.js", "1");
                Map<String, Object> plain = AcpWorkFiles.list(scene.session, null, false);
                expect(String.valueOf(generated(plain, "node_modules")).contains("\"files\":2"), "without a swap: " + generated(plain, "node_modules"));
                AtomicBoolean first = new AtomicBoolean(), second = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    try {
                        if (what.equals("dir") && path.endsWith("/work/build") && first.compareAndSet(false, true)) swapForLink(scene.work.resolve("build"), scene.outside);
                        if (what.equals("dir") && path.endsWith("/work/node_modules/pkg") && second.compareAndSet(false, true)) swapForLink(scene.work.resolve("node_modules/pkg"), scene.outside);
                    } catch (IOException failed) { throw new IllegalStateException(failed); }
                };
                Map<String, Object> listing = AcpWorkFiles.list(scene.session, null, false);
                expect(first.get() && second.get(), "the cues fired: " + first.get() + " " + second.get());
                expect(String.valueOf(generated(listing, "build")).contains("\"files\":0"), "build, swapped, outside holds 5 files: " + generated(listing, "build"));
                expect(String.valueOf(generated(listing, "node_modules")).contains("\"files\":1"), "node_modules with pkg swapped: " + generated(listing, "node_modules"));
                expect(String.valueOf(generated(listing, "dist")).contains("\"files\":1"), "dist is untouched: " + generated(listing, "dist"));
            } finally { scene.close(); }
        });

        check("race: a FIFO swapped in for a file between its lstat and its open does not hold the scan: the listing returns and the next one is not blocked", () -> {
            Scene scene = new Scene();
            try {
                scene.put("f.txt", "some text to scan");
                scene.put("g.txt", "more text");
                AtomicBoolean swapped = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("open") && path.endsWith("/work/f.txt") && swapped.compareAndSet(false, true)) {
                        try { swapForFifo(scene.work.resolve("f.txt")); } catch (Exception failed) { throw new IllegalStateException(failed); }
                    }
                };
                long start = System.nanoTime();
                Map<String, Object> listing = within(20, () -> AcpWorkFiles.list(scene.session, null, false), "the listing");
                long took = (System.nanoTime() - start) / 1_000_000L;
                expect(swapped.get(), "the cue never fired for f.txt");
                expect(listing != null && paths(listing).contains("g.txt"), "the other file is listed: " + listing);
                expect(took < 1_500, "the listing took " + took + " ms: no open waits for a writer");
                Map<String, Object> next = within(10, () -> AcpWorkFiles.list(scene.session, null, false), "the next listing");
                expect(next != null && paths(next).equals(List.of("g.txt")), "the FIFO is no file for the next listing: " + next);
                long end = System.nanoTime() + 5_000_000_000L;
                while (openerStuck() && System.nanoTime() < end) Thread.sleep(50);
                expect(!openerStuck(), "the open that waited on the FIFO was never released");
            } finally { scene.close(); }
        });

        check("race: a FIFO swapped in between the lstat and the open of the file route is refused, the caller's release runs once, and the open is released", () -> {
            Scene scene = new Scene();
            try {
                scene.put("pipe.txt", "text");
                AtomicBoolean swapped = new AtomicBoolean();
                AcpWorkFiles.testGap = (what, path) -> {
                    if (what.equals("open") && path.endsWith("/pipe.txt") && swapped.compareAndSet(false, true)) {
                        try { swapForFifo(scene.work.resolve("pipe.txt")); } catch (Exception failed) { throw new IllegalStateException(failed); }
                    }
                };
                final int[] released = {0};
                long start = System.nanoTime();
                Object outcome = within(20, () -> {
                    try { return AcpWorkFiles.open(scene.session, "work", "pipe.txt", () -> released[0]++); }
                    catch (AcpWorkFiles.Refused refused) { return refused; }
                }, "the open");
                long took = (System.nanoTime() - start) / 1_000_000L;
                expect(swapped.get(), "the cue never fired for pipe.txt");
                expect(outcome instanceof AcpWorkFiles.Refused, "the open must be refused: " + outcome);
                expect(released[0] == 1, "released " + released[0] + " times");
                expect(took < 1_500, "the refusal took " + took + " ms: no open waits for a writer");
                long end = System.nanoTime() + 5_000_000_000L;
                while (openerStuck() && System.nanoTime() < end) Thread.sleep(50);
                expect(!openerStuck(), "the open that waited on the FIFO was never released");
            } finally { scene.close(); }
        });

        check("race: a regular file still opens at once through the bounded open, and its bytes are the file's", () -> {
            Scene scene = new Scene();
            try {
                scene.put("ok.txt", "plain bytes");
                long start = System.nanoTime();
                AcpWorkFiles.Opened opened = AcpWorkFiles.open(scene.session, "work", "ok.txt", () -> { });
                try {
                    expect(opened.length() == 11, "length " + opened.length());
                    expect(new String(opened.head(64), StandardCharsets.UTF_8).equals("plain bytes"), "bytes");
                } finally { opened.close(); }
                expect((System.nanoTime() - start) / 1_000_000L < 1500, "a regular file must not wait");
            } finally { scene.close(); }
        });

        check("open: an Opened frees the descriptor it only borrows, once, whether it is closed once or twice (the Android branch's FileInputStream(FileDescriptor) leaves it open)", () -> {
            int[] freed = {0}, after = {0};
            AcpWorkFiles.Opened opened = new AcpWorkFiles.Opened(new java.io.ByteArrayInputStream(new byte[3]), 3, () -> after[0]++, () -> freed[0]++);
            opened.close();
            opened.close();
            expect(freed[0] == 1 && after[0] == 1, "released " + freed[0] + " times, after " + after[0]);
        });

        if (failures > 0) {
            System.out.println(failures + " FAILED");
            System.exit(1);
        }
        System.out.println("ALL PASS");
        System.exit(0);
    }
}
