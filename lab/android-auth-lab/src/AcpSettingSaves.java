package com.vokativ.phoneagent.authlab;

import android.os.Handler;
import android.os.Looper;

import java.util.ArrayDeque;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * The settings saved for one session (model, effort, a mode, an option): one ordered queue per session for the whole process ({@link AcpApp#saves}),
 * not one per screen. A save the person submitted always runs to its answer, in the order tapped, even when the screen is left; a screen opened again for
 * the same session sees what is still pending ({@link #pending}) and keeps Send off until it is answered, so a message never overtakes a save. A failure
 * that ends while no screen is resumed is kept ({@link #takeFailure}) and shown the next time the session's screen is resumed. Nothing here holds an activity: the
 * screen that is resumed attaches one callback, runs on the main thread, and detaches it when it pauses.
 */
final class AcpSettingSaves {
    /** One save, run on a thread of its own, in order: the notice to show when it did not take, null when it did, {@link #DROPPED} when the paired device changed meanwhile. It must not touch any screen. */
    interface Job { String run(); }

    /** What a {@link Job} returns when the device it was submitted for is no longer the paired one: its answer is nobody's here, so no notice is kept or shown and nothing is remembered. */
    static final String DROPPED = "\u0000dropped";

    private static final ExecutorService THREADS = Executors.newCachedThreadPool(new ThreadFactory() {
        @Override public Thread newThread(Runnable task) {
            Thread thread = new Thread(task, "setting-saves");
            thread.setDaemon(true);
            return thread;
        }
    });
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private final ArrayDeque<Runnable> queue = new ArrayDeque<>();
    private boolean draining;
    private int pending;
    private String failure;
    private Runnable screen;

    /** Saves submitted and not yet answered (the count drops on the main thread, together with the callback). */
    synchronized int pending() { return pending; }

    /** The notice of a save that failed while no screen was there to show it, once; null when there is none. */
    synchronized String takeFailure() { String text = failure; failure = null; return text; }

    /** The open screen's callback, run on the main thread whenever a save is answered (it reads {@link #pending} and {@link #takeFailure}); the newest screen wins. */
    synchronized void attach(Runnable onChange) { screen = onChange; }

    /** Detaches {@code onChange} if it is still the attached one (an older screen going away does not unhook a newer one). Main thread. */
    synchronized void detach(Runnable onChange) { if (screen == onChange) screen = null; }

    /**
     * Queues a save behind the ones before it. Main thread: the caller shows the new {@link #pending} itself. {@code onAccepted} runs on the main thread
     * only when the save took, whether or not a screen is still there, so it must not touch one.
     */
    void submit(final Job job, final Runnable onAccepted) {
        Runnable task = new Runnable() { @Override public void run() {
            final String problem = job.run();
            MAIN.post(new Runnable() { @Override public void run() { answered(problem, onAccepted); } });
        } };
        synchronized (this) {
            pending++;
            queue.add(task);
            if (draining) return;
            draining = true;
        }
        THREADS.execute(new Runnable() { @Override public void run() { drain(); } });
    }

    private void drain() {
        while (true) {
            Runnable task;
            synchronized (this) {
                task = queue.poll();
                if (task == null) { draining = false; return; }
            }
            task.run();
        }
    }

    private void answered(String problem, Runnable onAccepted) {
        Runnable show;
        boolean dropped = DROPPED.equals(problem);
        synchronized (this) {
            pending--;
            if (problem != null && !dropped) failure = problem;
            show = screen;
        }
        if (problem == null && onAccepted != null) onAccepted.run();
        if (show != null) show.run();
    }
}
