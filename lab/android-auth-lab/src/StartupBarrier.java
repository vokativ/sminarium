package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;

/**
 * The startup sweep's verdict, in one place for every way a process of the app can be admitted (docs/ACP.md 9.7): a local sign-in or lab session,
 * a job, the vault commands, and the ACP broker. Two separate facts: the sweep has finished (the server may bind, the broker may be built and
 * given the verdict), and the sweep confirmed that nothing of an earlier instance is left (no survivors, no error, the login-link directory
 * emptied). Only the second admits a local session: a survivor shares the UID, and a later sweep would kill the session started beside it.
 * The verdict is set before the latch counts down, so whoever passed the wait reads the final value. A later sweep that finds nothing (the
 * broker's retry of a quarantine) confirms it; one that fails never takes a confirmed verdict back. Plain Java: the workstation tests run it.
 */
final class StartupBarrier {
    private final CountDownLatch finished = new CountDownLatch(1);
    private volatile boolean contained;

    /**
     * One sweep's result. processesGone: no survivor and no error. The orphaned login-link files and their .tmp siblings are cleared only after
     * that, before any harness can be admitted; a removal that fails keeps the verdict false (fail closed). True when the verdict is confirmed.
     * Synchronized with finish: the initial sweep and the broker's retry (AuthLabApplication.sweepAgain) never clear the directory at the same time, and
     * a finish never counts the latch down in the middle of a settle, so whoever passed the wait reads the final verdict.
     */
    synchronized boolean settle(boolean processesGone, final File loginLinkDir) {
        return settle(processesGone, new BooleanSupplier() {
            @Override public boolean getAsBoolean() { return LoginLinkChannel.clearOrphans(loginLinkDir); }
        });
    }

    /** settle with the clearing given: the workstation test counts and holds it. */
    synchronized boolean settle(boolean processesGone, BooleanSupplier clearOrphans) {
        if (contained) return processesGone;
        boolean confirmed = processesGone && clearOrphans.getAsBoolean();
        if (confirmed) contained = true;
        return confirmed;
    }

    /** The sweep has finished, whatever it found. */
    synchronized void finish() { finished.countDown(); }

    boolean done() { return finished.getCount() == 0; }

    /** True only once the sweep confirmed containment. Meaningful once done(); false until then. */
    boolean contained() { return contained; }

    /** Waits for the sweep to finish (the server and the broker bind then, with the verdict). False on timeout. */
    boolean await(long timeout, TimeUnit unit) throws InterruptedException { return finished.await(timeout, unit); }

    /** The admission of a local session, a job or a vault command: the sweep finished in time and confirmed containment. False refuses. */
    boolean awaitContained(long timeout, TimeUnit unit) throws InterruptedException { return finished.await(timeout, unit) && contained; }
}
