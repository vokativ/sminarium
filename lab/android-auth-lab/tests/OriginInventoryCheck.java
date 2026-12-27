package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;

/** OriginInventory on a JVM (tests/test_pba_browser.py runs it): the cap under the lock, an over-cap file loaded whole. Prints PASS/FAIL lines. */
public final class OriginInventoryCheck {
    private static int failures;

    private static void check(String name, boolean ok) {
        System.out.println((ok ? "PASS " : "FAIL ") + name);
        if (!ok) failures++;
    }

    private static final BooleanSupplier OPEN = new BooleanSupplier() { @Override public boolean getAsBoolean() { return false; } };

    private static final OriginInventory.Writer PLAIN = new OriginInventory.Writer() {
        @Override public void write(File file, byte[] bytes) throws Exception { Files.write(file.toPath(), bytes); }
    };

    private static void fill(File file, int count) throws Exception {
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < count; i++) text.append("https://o").append(i).append(".example\n");
        Files.write(file.toPath(), text.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static int lines(File file) throws Exception {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).split("\n").length;
    }

    public static void main(String[] args) throws Exception {
        File dir = Files.createTempDirectory("origin-inventory").toFile();
        File file = new File(dir, "browser-origins.txt");

        // Two callbacks at 299 origins: the first is still writing when the second asks; only one may be admitted.
        fill(file, 299);
        final CountDownLatch inWrite = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicInteger writes = new AtomicInteger();
        final OriginInventory racing = new OriginInventory(file, new OriginInventory.Writer() {
            @Override public void write(File f, byte[] bytes) throws Exception {
                writes.incrementAndGet();
                inWrite.countDown();
                release.await(5, TimeUnit.SECONDS); // the sync of a slow disk
                Files.write(f.toPath(), bytes);
            }
        });
        check("299 recorded origins load", racing.size() == 299 && !racing.unreadable());
        final boolean[] admitted = new boolean[2];
        final boolean[] failed = new boolean[2];
        Thread first = new Thread(new Runnable() { @Override public void run() { admitted[0] = racing.admit("https://first.example", OPEN, new boolean[1]); } });
        Thread second = new Thread(new Runnable() { @Override public void run() { admitted[1] = racing.admit("https://second.example", OPEN, failed); } });
        first.start();
        inWrite.await(5, TimeUnit.SECONDS);
        second.start();
        Thread.sleep(200); // the second reaches the lock while the first holds it
        release.countDown();
        first.join(); second.join();
        check("two callbacks at 299: exactly one is admitted", admitted[0] != admitted[1]);
        check("the refused one is a cap refusal, not a write failure", !failed[0]);
        check("the inventory holds 300 origins", racing.size() == 300 && lines(file) == 300);
        check("only the admitted origin was written", writes.get() == 1);
        String admittedOrigin = admitted[0] ? "https://first.example" : "https://second.example";
        check("the admitted origin is on disk", new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).contains(admittedOrigin + "\n"));
        check("an origin already recorded is admitted at the cap", racing.admit(admittedOrigin, OPEN, new boolean[1]) && racing.admit("https://o0.example", OPEN, new boolean[1]));
        check("a new origin at the cap is refused", !racing.admit("https://third.example", OPEN, new boolean[1]) && racing.size() == 300);

        // Taint is read under the lock, before membership: a tainted browser serves no origin, recorded or not.
        check("tainted refuses a recorded origin", !racing.admit("https://o0.example", new BooleanSupplier() { @Override public boolean getAsBoolean() { return true; } }, new boolean[1]));

        // A file past the cap is loaded whole and never truncated.
        fill(file, 305);
        OriginInventory over = new OriginInventory(file, PLAIN);
        check("an over-cap file keeps all 305 origins", over.size() == 305 && !over.unreadable());
        check("its snapshot lists every origin to wipe", over.snapshot().size() == 305 && over.snapshot().contains("https://o304.example"));
        check("an over-cap inventory admits nothing new", !over.admit("https://new.example", OPEN, new boolean[1]) && over.size() == 305);
        check("an over-cap file is not rewritten shorter by loading", lines(file) == 305);
        List<String> wiped = new ArrayList<String>(over.snapshot().subList(0, 10));
        check("forget removes the wiped origins and writes the rest", over.forget(wiped) && over.size() == 295 && lines(file) == 295);
        check("a wipe covering everything empties the file", over.forget(over.snapshot()) && over.isEmpty() && Files.readAllBytes(file.toPath()).length == 0);
        check("an origin admitted after a snapshot survives its forget", forgetKeepsLater(file));

        // A file the browser cannot read as origins is not reused.
        Files.write(file.toPath(), "https://ok.example\nnot an origin\n".getBytes(StandardCharsets.UTF_8));
        check("a line that is not an https origin makes the inventory unreadable", new OriginInventory(file, PLAIN).unreadable());
        check("a missing file is an empty inventory", new OriginInventory(new File(dir, "none.txt"), PLAIN).isEmpty());

        // A failed write admits nothing.
        final OriginInventory broken = new OriginInventory(new File(dir, "none.txt"), new OriginInventory.Writer() {
            @Override public void write(File f, byte[] bytes) throws Exception { throw new java.io.IOException("disk full"); }
        });
        boolean[] writeFailed = new boolean[1];
        check("a failed write admits nothing and reports it", !broken.admit("https://x.example", OPEN, writeFailed) && writeFailed[0] && broken.isEmpty());

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    private static boolean forgetKeepsLater(File file) throws Exception {
        fill(file, 3);
        OriginInventory inventory = new OriginInventory(file, PLAIN);
        List<String> snapshot = inventory.snapshot();
        boolean admitted = inventory.admit("https://later.example", OPEN, new boolean[1]);
        return admitted && inventory.forget(snapshot) && inventory.size() == 1 && inventory.snapshot().get(0).equals("https://later.example");
    }
}
