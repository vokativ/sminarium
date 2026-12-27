package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import java.io.File;
import java.util.List;

import com.vokativ.phoneagent.lab.HarnessEnv;

/**
 * Where the Play build gets its parts from ({@link AgentParts}). The one implementation, PlayModuleStore, is in src-play/ and is compiled in only by
 * build.py --play: the lab build and a build from the open sources hold none of Google's delivery library and have every agent inside. All calls are made on
 * the main thread, and {@link AgentDownload} is called there.
 */
abstract class ModuleStore {
    private static final Class<?> IMPLEMENTATION = implementation();
    /** True in the Google Play build only. */
    static final boolean PLAY = IMPLEMENTATION != null;

    private static Class<?> implementation() {
        try { return Class.forName("com.vokativ.phoneagent.authlab.PlayModuleStore"); } catch (ClassNotFoundException notPlay) { return null; }
    }

    /** The application's attachBaseContext, every process: lets Google's library finish a module Play has downloaded but not yet installed. No-op elsewhere. */
    static void attach(Context base) {
        if (!PLAY) return;
        try {
            IMPLEMENTATION.getDeclaredMethod("install", Context.class).invoke(null, base);
        } catch (ReflectiveOperationException | RuntimeException failed) {
            android.util.Log.w("ModuleStore", "split support not attached: " + failed.getClass().getName()); // the files in the library folder decide anyway
        }
    }

    private static ModuleStore store; // main thread, with download
    private static AgentDownload download;
    private static boolean held; // guarded by AuthLabActivity.LOCK
    /** A download this app asked for and whose end it has not seen: its parts, written before the request and removed when the device is given back. */
    private static final String PREFS = "agent_download", PENDING = "pending";

    /** Before a request: a restart of the app before its end must hold the device again ({@link #atStart}). */
    static boolean remember(Context context, List<String> splits) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(PENDING, String.join(",", splits)).commit();
    }

    /** The process's one download and, behind it, the one connection to Play. Main thread, the Play build only. */
    static AgentDownload download(Context context) {
        if (download != null) return download;
        final Context app = context.getApplicationContext();
        final Handler main = new Handler(Looper.getMainLooper());
        download = new AgentDownload(new AgentDownload.Host() {
            @Override public void hold() { synchronized (AuthLabActivity.LOCK) { held = true; } }
            @Override public void free() { ModuleStore.free(); app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().remove(PENDING).commit(); }
            @Override public boolean here(List<String> splits) { return AgentParts.allHere(splits, HarnessEnv.nativeDir(app)); }
            @Override public void later(Runnable task, long millis) { main.postDelayed(task, millis); }
            @Override public void cancelInstall() { store.cancel(); }
            @Override public void ask() { store.find(); }
        });
        try {
            store = (ModuleStore) IMPLEMENTATION.getDeclaredConstructor(Context.class, AgentDownload.class).newInstance(app, download);
        } catch (ReflectiveOperationException broken) {
            throw new IllegalStateException("The Play build's module store cannot be made", broken);
        }
        return download;
    }

    /** After {@link #download}. */
    static ModuleStore store() { return store; }

    /** Guarded by AuthLabActivity.LOCK, part of AuthLabActivity.busyReason(): a download from Play has the device. */
    static boolean holdsDevice() { return held; }

    /** Takes the device for a download; false while a session, a job or a conversation has it. */
    static boolean reserve() {
        synchronized (AuthLabActivity.LOCK) {
            if (AuthLabActivity.busyReason() != null || JobSessions.acpHoldsDevice()) return false;
            return held = true;
        }
    }

    static void free() {
        synchronized (AuthLabActivity.LOCK) {
            if (!held) return;
            held = false;
        }
        JobSessions.deviceFreed();
    }

    /**
     * The app's process started, before anything is admitted. Play goes on with a download when the app is gone, so when a download it asked for has not
     * ended, nothing starts until Play has said what became of it.
     */
    static void atStart(final Context app) {
        if (!PLAY || app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(PENDING, null) == null) return;
        synchronized (AuthLabActivity.LOCK) { held = true; }
        new Handler(Looper.getMainLooper()).post(new Runnable() { @Override public void run() {
            AgentDownload now = download(app);
            if (now.state() == null) now.starting();
        } });
    }

    /** Whether this agent's programs are on this device: always in a build that is not from Play. */
    static boolean onDevice(Context context, String harness) { return !PLAY || AgentParts.ready(harness, HarnessEnv.nativeDir(context)); }

    /** Null, or the sentence for an agent that was not downloaded to this device. */
    static String missing(Context context, String harness) { return onDevice(context, harness) ? null : PartsWording.notHereError(AcpWording.harnessName(harness)); }

    /** Whether a device that is to run agents still has to download something first. */
    static boolean needsDownload(Context context) {
        if (!PLAY) return false;
        File dir = HarnessEnv.nativeDir(context);
        return !AgentParts.anyReady(dir);
    }

    /** One request for all these splits; the answers go to the {@link AgentDownload}. */
    abstract void request(List<String> splits);
    /** Reports a download that is already running (the app was closed meanwhile), or that there is none. */
    abstract void find();
    /** Shows Play's own question for the phase CONFIRM; false when it could not be shown. */
    abstract boolean confirm(Activity activity, int requestCode);
    abstract void cancel();
}
