package com.vokativ.phoneagent.authlab;

import android.app.Application;
import android.content.Context;
import android.os.UserManager;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Always-on flag (AlwaysOn.init, device-protected storage only) and crash log (thread name and exception class, never
 * the message), then the startup sweep (backlog §9.3):
 * processes left by an earlier instance of the app, killed mid-session, still carry a session marker. Nothing of this
 * instance runs yet, so every marked process is stopped at once, without a grace period, and then, as a net for any
 * process whose environment could not be read, every other process of the app's UID. Sessions those processes
 * belonged to are marked failed (their status never reached a terminal state). The sweep runs off the main thread,
 * and only once the user has unlocked the phone (a process started at boot, before unlock, must not touch files/).
 * Anything that starts a session or binds the job server calls awaitStartupSweep() first, which starts the sweep if
 * nobody has, so it can never begin late and stop a live session's processes. The result, and any error, goes to
 * files/sessions/startup-sweep.json. With the owner's vault switch on (Vault.Gate), the sweep then seals every harness a
 * crash left open, once no process of the app is left; with it off, the sweep reads no harness home.
 */
public final class AuthLabApplication extends Application {
    /**
     * The start sweep's verdict (docs/ACP.md 9.7) lives in the barrier: confirmed only when the sweep finished with no survivors, no error and the orphaned
     * login-link files gone. It is set before the sweep counts as done, so whoever passed the wait reads the final value; false until then and if the sweep
     * thread died. The ACP broker starts with it, and every local admission (awaitStartupContained) refuses while it is false, whether or not the broker exists.
     */
    private static final StartupBarrier BARRIER = new StartupBarrier();
    private static final AtomicBoolean SWEEP_STARTED = new AtomicBoolean();
    private static volatile Context app;

    @Override protected void attachBaseContext(Context base) {
        super.attachBaseContext(base);
        ModuleStore.attach(this); // the Google Play build only
    }

    @Override public void onCreate() {
        super.onCreate();
        app = this;
        if (getProcessName().contains(":")) return; // the PDF screen's own process (AcpPdfActivity): no sweep, no crash log; the sweep stops the app's other processes
        AlwaysOn.init(this);
        final Thread.UncaughtExceptionHandler previous = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler(new Thread.UncaughtExceptionHandler() {
            @Override public void uncaughtException(Thread thread, Throwable error) {
                // Thread name and exception class only: a message can hold a credential or a prompt. Written on this thread
                // because the process is dying; diagnosis for "why was the agent down".
                AlwaysOn.logEventNow("crash", thread.getName() + ": " + error.getClass().getName());
                if (previous != null) previous.uncaughtException(thread, error);
            }
        });
        ensureSweep(this);
    }

    /** Starts the startup sweep once, if the user has unlocked the phone. Idempotent; any thread. */
    static void ensureSweep(Context context) {
        if (!context.getSystemService(UserManager.class).isUserUnlocked()) return;
        if (!SWEEP_STARTED.compareAndSet(false, true)) return;
        final Context app = context.getApplicationContext();
        final File files = app.getFilesDir();
        ModuleStore.atStart(app); // before the sweep ends, so before any admission
        new Thread(new Runnable() { @Override public void run() {
            try { sweep(app, files); } finally { BARRIER.finish(); }
        } }, "startup-sweep").start();
    }

    static boolean sweepDone() { return BARRIER.done(); }

    /** Whether the start sweep confirmed that no process of an earlier instance is left (survivors or an error: false). Meaningful once sweepDone(). */
    static boolean sweepContained() { return BARRIER.contained(); }

    /**
     * Removes the sign-out staging files a crash left (vault off, they hold the agent's other credentials). Null when none is left; otherwise the
     * status line, and the caller does not confirm containment, so no agent is admitted (the next app start, or the ACP broker's retry, tries again).
     */
    static String stagingSwept(File files) {
        try {
            SignOutFiles.clearStaging(files);
            return null;
        } catch (Exception error) {
            String block = SignOutFiles.stagingBlock();
            return block != null ? block : "agents not admitted: a sign-out staging path could not be cleared (" + error.getMessage() + ")";
        }
    }

    /** Why a local admission was refused: the sign-out staging block's status line, or the startup sweep's verdict. */
    static String notAdmitted() {
        String block = SignOutFiles.stagingBlock();
        return block != null ? block : "Startup sweep not finished or not confirmed";
    }

    /**
     * The same stop of every marked process and every other process of the app's UID, run again for a quarantine of the ACP broker that outlived a restart
     * (nothing but that quarantined session holds the device then). True when it found no survivors and no error.
     */
    static boolean sweepAgain() {
        List<Integer> survivors = new ArrayList<>();
        try {
            ProcessSupervisor.stopSession(null, 0, survivors);
            ProcessSupervisor.stopAppProcesses(survivors);
            boolean contained;
            contained = survivors.isEmpty();
            Context context = app;
            return BARRIER.settle(contained && (context == null || stagingSwept(context.getFilesDir()) == null),
                    context == null ? null : new File(context.getFilesDir(), LoginLinkChannel.DIR));
        } catch (Exception error) {
            return false;
        }
    }

    /**
     * Waits for the startup sweep (at most 30 s; a sweep that hangs must not block every session), starting it first if
     * it has not started. False on timeout (also while the phone is still locked): the caller must refuse, never go on.
     * Only the binding of the server and the broker uses this: they need the sweep to be over, not to have confirmed anything.
     */
    static boolean awaitStartupSweep() throws InterruptedException {
        if (app != null) ensureSweep(app);
        return BARRIER.await(30, TimeUnit.SECONDS);
    }

    /**
     * What every local admission calls (a sign-in, a lab session, a job, the vault commands): the startup sweep finished AND confirmed that nothing of an
     * earlier instance is left. False on timeout, while the phone is locked, and for a finished sweep that found survivors, failed or could not clear the
     * login-link files, until the broker's retry confirms it: the caller refuses. Independent of the broker: it holds before the broker is bound.
     */
    static boolean awaitStartupContained() throws InterruptedException {
        if (app != null) ensureSweep(app);
        if (!BARRIER.awaitContained(30, TimeUnit.SECONDS)) return false;
        // Every admission proves both sign-out staging paths clean (two lstat calls): a path the vault's seal reported, or one left since the
        // last check, blocks here; one that is gone lifts the block here.
        if (app != null) {
            try { SignOutFiles.clearStaging(app.getFilesDir()); } catch (Exception stillThere) { return false; }
        }
        return !SignOutFiles.stagingStuck();
    }

    private static void sweep(Context context, File files) {
        JSONObject result = new JSONObject();
        List<Integer> survivors = new ArrayList<>();
        boolean contained = false;
        try {
            result.put("stopped", ProcessSupervisor.stopSession(null, 0, survivors));
            result.put("unmarked_stopped", ProcessSupervisor.stopAppProcesses(survivors));
            result.put("survivors", new JSONArray(new LinkedHashSet<>(survivors)));
            contained = survivors.isEmpty();
        } catch (Exception error) {
            try { result.put("sweep_error", String.valueOf(error)); } catch (Exception ignored) { }
        }
        // Before any harness is admitted: the sign-in link of a login that died with the app (and its .tmp sibling) is a one-time token the next
        // harness could read. Only once no process is left that could still write one; a file that stays keeps the verdict false.
        String staging = contained ? stagingSwept(files) : null;
        boolean confirmed = BARRIER.settle(contained && staging == null, new File(files, LoginLinkChannel.DIR));
        try { result.put("login_link_cleared", contained && confirmed); } catch (Exception ignored) { }
        if (staging != null) try { result.put("status", staging); } catch (Exception ignored) { }
        try {
            // The vault looks for live processes itself (Vault.Gate.requireQuiet), whatever the stop above reported: a sweep
            // that found survivors, or failed, leaves the vault alone, and every session asks again before it touches it.
            JSONObject vault = Vault.Gate.sealAfterCrash(context);
            if (vault != null) result.put("vault", vault);
        } catch (Exception error) {
            try { result.put("vault", new JSONObject().put("error", String.valueOf(error))); } catch (Exception ignored) { }
        }
        try {
            result.put("sessions_closed", new JSONArray(SessionStore.closeOrphans(files)));
        } catch (Exception error) {
            try { result.put("close_error", String.valueOf(error)); } catch (Exception ignored) { }
        }
        try { SessionStore.writeStartupSweep(files, result); } catch (Exception ignored) { } // nowhere left to report it
    }
}
