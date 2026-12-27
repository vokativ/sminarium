package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.concurrent.TimeUnit;

/**
 * StartupBarrier (src/StartupBarrier.java) and LoginLinkChannel.clearOrphans on a JVM: no broker is bound anywhere in this process, so what is
 * checked is the admission of a local session before the broker exists. A finished sweep that found survivors, or that could not clear the
 * login-link files, admits nothing; a confirmed one does, after the orphaned link files are gone. With a directory as the one argument it plays
 * the start of a new app process over that directory (the files were left by one that died) and prints "contained=<bool> left=<count>".
 * Prints "PASS name" or "FAIL name" and "ALL PASS" last. Not shipped.
 */
public final class StartupBarrierCheck {
    private static int failed;

    public static void main(String[] args) throws Exception {
        if (args.length == 1) {
            File dir = new File(args[0]);
            StartupBarrier barrier = new StartupBarrier();
            barrier.settle(true, dir);
            barrier.finish();
            boolean admitted = barrier.awaitContained(1, TimeUnit.SECONDS);
            String[] left = dir.list();
            System.out.println("contained=" + admitted + " left=" + (left == null ? 0 : left.length));
            return;
        }
        File dir = Files.createTempDirectory("startup-barrier-check").toFile();

        // Before the sweep has finished nothing is admitted, and after a finished sweep with survivors nothing is either.
        StartupBarrier running = new StartupBarrier();
        check("an unfinished sweep admits nothing", !running.awaitContained(50, TimeUnit.MILLISECONDS) && !running.done() && !running.contained());
        running.settle(false, dir);
        check("a verdict without finish is not done", !running.done());
        running.finish();
        check("finished with survivors or an error: done but not contained", running.done() && !running.contained());
        check("finished with survivors: a local admission is refused with no broker bound", !running.awaitContained(1, TimeUnit.SECONDS));
        check("the server may still bind (the wait for the sweep passes)", running.await(1, TimeUnit.SECONDS));

        // Survivors: the orphaned files are not touched (a live process may still be writing there).
        File link = LoginLinkChannel.file(dir, "20261102T000000Z-vibe");
        write(link, "{\"sign_in_url\": \"https://login.mistral.test/x?complete_token=0123456789abcdef\"}\n");
        write(new File(link.getPath() + ".tmp"), "partial");
        StartupBarrier survivors = new StartupBarrier();
        check("survivors: not confirmed", !survivors.settle(false, dir) && !survivors.contained());
        check("survivors: files are left alone", link.exists());

        // A file that cannot be removed fails closed.
        File stubborn = new File(dir, "stubborn");
        check("fixture: a non-empty directory in the channel directory", stubborn.mkdir() && new File(stubborn, "inner").createNewFile());
        StartupBarrier stuck = new StartupBarrier();
        check("a removal that fails keeps the verdict false", !stuck.settle(true, dir) && !stuck.contained());
        stuck.finish();
        check("and admits nothing", !stuck.awaitContained(1, TimeUnit.SECONDS));
        check("the other orphans are gone nevertheless", !link.exists() && !new File(link.getPath() + ".tmp").exists());
        check("clearOrphans reports the leftover", !LoginLinkChannel.clearOrphans(dir));
        new File(stubborn, "inner").delete();
        stubborn.delete();

        // A confirmed sweep clears the orphans first and then admits.
        write(link, "{\"sign_in_url\": \"https://login.mistral.test/x?complete_token=0123456789abcdef\"}\n");
        write(new File(link.getPath() + ".tmp"), "partial");
        StartupBarrier good = new StartupBarrier();
        check("no survivors, files cleared: confirmed", good.settle(true, dir) && good.contained());
        good.finish();
        check("the link files are gone when the admission opens", good.awaitContained(1, TimeUnit.SECONDS) && !link.exists() && dir.list().length == 0);
        check("a missing channel directory counts as clean", LoginLinkChannel.clearOrphans(new File(dir, "missing")) && LoginLinkChannel.clearOrphans(null));

        // A later sweep (the broker's retry of a quarantine) confirms; a failing one never takes a confirmation back.
        StartupBarrier retried = new StartupBarrier();
        retried.settle(false, dir);
        retried.finish();
        check("unconfirmed first", !retried.awaitContained(1, TimeUnit.SECONDS));
        check("the retry's clean sweep confirms", retried.settle(true, dir) && retried.awaitContained(1, TimeUnit.SECONDS));
        check("a later failing sweep does not undo it", !retried.settle(false, dir) && retried.contained());

        // The initial sweep and the broker's retry may call settle and finish from two threads (AuthLabApplication.sweep and sweepAgain).
        final java.util.concurrent.atomic.AtomicInteger calls = new java.util.concurrent.atomic.AtomicInteger(), inside = new java.util.concurrent.atomic.AtomicInteger();
        final java.util.concurrent.atomic.AtomicBoolean overlapped = new java.util.concurrent.atomic.AtomicBoolean();
        final StartupBarrier twice = new StartupBarrier();
        java.util.function.BooleanSupplier slowClear = () -> {
            if (inside.incrementAndGet() > 1) overlapped.set(true);
            calls.incrementAndGet();
            try { Thread.sleep(200); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            inside.decrementAndGet();
            return true;
        };
        Thread first = new Thread(() -> twice.settle(true, slowClear)), second = new Thread(() -> twice.settle(true, slowClear));
        first.start(); second.start();
        first.join(); second.join();
        check("two sweeps settling at once never clear the directory together; the later one finds the verdict confirmed", !overlapped.get() && calls.get() == 1 && twice.contained());

        final StartupBarrier midway = new StartupBarrier();
        final java.util.concurrent.CountDownLatch clearing = new java.util.concurrent.CountDownLatch(1), release = new java.util.concurrent.CountDownLatch(1);
        Thread settling = new Thread(() -> midway.settle(true, () -> {
            clearing.countDown();
            try { release.await(); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            return true;
        }));
        settling.start();
        clearing.await();
        Thread finisher = new Thread(midway::finish);
        finisher.start();
        Thread.sleep(300);
        boolean waited = !midway.done(); // the sweep may not report itself finished in the middle of another sweep's settle
        release.countDown();
        settling.join(); finisher.join();
        check("a finish waits for a settle in flight, so whoever passed the wait reads the final verdict", waited && midway.done() && midway.awaitContained(1, TimeUnit.SECONDS));
        if (failed > 0) {
            System.out.println(failed + " FAILED");
            System.exit(1);
        }
        System.out.println("ALL PASS");
    }

    private static void write(File file, String text) throws Exception { Files.write(file.toPath(), text.getBytes(StandardCharsets.UTF_8)); }

    private static void check(String name, boolean ok) {
        System.out.println((ok ? "PASS " : "FAIL ") + name);
        if (!ok) failed++;
    }
}
