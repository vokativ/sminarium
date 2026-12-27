package com.vokativ.phoneagent.authlab;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.provider.Settings;
import org.json.JSONObject;
import java.io.IOException;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

/**
 * The Linux mode watch (area 3, backlog §21): while the user's "Linux mode watch" switch is on and AgentService is up, a
 * probe of agentd on 127.0.0.1:8765 runs on its own thread, and the "Needs you" channel carries one notice when Linux mode
 * stops answering, whose tap opens the Terminal app. The decisions are in LinuxModeWatch (no Android there, tested on a
 * plain JVM); this class is the glue: the stored switch, the thread, the notice, the health fields.
 *
 * The switch lives in device-protected storage like Always on and is off by default in the lab (the product turns it on for
 * Linux-mode users). There is no screen for it yet: AuthLabActivity action=linuxmode sets it.
 *
 * Never started by the main thread's work and never blocking it: one single-thread scheduler, each probe scheduled after the
 * last one finished, so there is one probe in flight at most. The thread lives from AgentService's start to its destroy
 * (start/stop), so with the service down nothing is probed. The scheduler's clock stands still while the CPU is suspended: no
 * wake lock and no alarm is used, and a suspended phone is probed again after it wakes.
 *
 * This app never restarts, force-stops or otherwise controls the Terminal app: it can only post a notice whose tap opens it
 * (a notification's PendingIntent may start another app's activity from the background).
 *
 * Only on a device whose LinuxCapability is SUPPORTED: elsewhere (or when that cannot be read) the saved switch is kept but no
 * probe runs and no notice is shown; each round asks again.
 */
final class LinuxMode {
    /** Linux mode is not offered to users for now (owner, 20 November 2026, #140 R6-41, #141 R7-09). */
    static final boolean OFFERED = false;
    /** The Terminal app on Android 15+ (AOSP packages/modules/Virtualization TerminalApp; the tablet's process is u0a266 of this package). */
    static final String TERMINAL = "com.android.virtualization.terminal";
    private static final int NOTICE_ID = 4; // AgentService 1, AlwaysOn's unlock notice 2 and stopped notice 3
    private static final String PREFS = "linuxmode", WATCH = "watch", LAST_REACHABLE_BOOT = "last_reachable_boot", ANNOUNCED = "announced";

    private static volatile Context app;
    private static volatile LinuxModeWatch watch;
    // One switch at a time; held across the commit, which the state lock below must never wait for (start() and stop() run on the main thread).
    private static final Object SWITCH = new Object();
    // Guarded by LinuxMode.class.
    private static boolean enabled;
    private static long storedBoot = -1;
    private static LinuxModeWatch.Notice storedAnnounced = LinuxModeWatch.Notice.NONE;
    private static ScheduledThreadPoolExecutor executor;
    private static LinuxModeWatch.Cancel activeCancel;
    private static String postFailure; // why the last post failed (to log each reason once), null after a post that worked
    private static volatile boolean hidden; // the device is not known to support Linux mode (LinuxCapability): no watch runs and the health record says off

    private LinuxMode() { }

    /** Loads the switch and what was last stored. Application.onCreate only (through AlwaysOn.init). */
    static void init(Context context) {
        app = context.getApplicationContext() != null ? context.getApplicationContext() : context;
        LongSupplier clock = new LongSupplier() { @Override public long getAsLong() { return System.currentTimeMillis(); } };
        synchronized (LinuxMode.class) {
            try {
                SharedPreferences prefs = prefs(app);
                enabled = prefs.getBoolean(WATCH, false);
                storedBoot = prefs.getLong(LAST_REACHABLE_BOOT, -1);
                storedAnnounced = LinuxModeWatch.Notice.valueOf(prefs.getString(ANNOUNCED, LinuxModeWatch.Notice.NONE.name()));
            } catch (Throwable ignored) { } // an unreadable store: the switch is off, nothing is announced
            watch = new LinuxModeWatch(clock, enabled, enabled ? storedBoot : -1, enabled ? storedAnnounced : LinuxModeWatch.Notice.NONE);
        }
    }

    /**
     * The user's switch. Writes it with commit(), then starts the probes when the service is up (off: stops them and removes
     * the notice). Idempotent: turning it on when it is on changes nothing (a running watch keeps its state and schedule);
     * off and then on starts "since you turned it on" over. Does storage IO: call it off the main thread. Returns false, with
     * nothing changed, when the write failed.
     */
    static boolean setEnabled(Context context, boolean value) {
        synchronized (SWITCH) {
            boolean previous;
            long previousBoot;
            LinuxModeWatch.Notice previousAnnounced;
            synchronized (LinuxMode.class) { previous = enabled; previousBoot = storedBoot; previousAnnounced = storedAnnounced; }
            if (previous == value) return true;
            try {
                if (!prefs(context).edit().putBoolean(WATCH, value).putLong(LAST_REACHABLE_BOOT, -1).putString(ANNOUNCED, LinuxModeWatch.Notice.NONE.name()).commit()) {
                    undo(context, previous, previousBoot, previousAnnounced);
                    return false;
                }
            } catch (Throwable error) {
                undo(context, previous, previousBoot, previousAnnounced);
                return false;
            }
            synchronized (LinuxMode.class) {
                enabled = value;
                storedBoot = -1;
                storedAnnounced = LinuxModeWatch.Notice.NONE;
                if (value) {
                    watch.enable();
                    startLocked();
                } else {
                    stopLocked();
                    watch.disable();
                    cancelNotice(context);
                }
            }
        }
        AlwaysOn.logEvent(value ? "linux_mode_watch_on" : "linux_mode_watch_off", null);
        return true;
    }

    /** A failed commit() leaves the new value in SharedPreferences' memory, where a later commit would persist it: put the old one back. */
    private static void undo(Context context, boolean previous, long previousBoot, LinuxModeWatch.Notice previousAnnounced) {
        try {
            prefs(context).edit().putBoolean(WATCH, previous).putLong(LAST_REACHABLE_BOOT, previousBoot).putString(ANNOUNCED, previousAnnounced.name()).apply();
        } catch (Throwable ignored) { }
    }

    /** AgentService is up (it reached the foreground): probe now, then on the schedule, if the switch is on. Idempotent. Any thread. */
    static void start() {
        synchronized (LinuxMode.class) { startLocked(); }
    }

    /** AgentService is going down: stop probing. The notice, if posted, stays: it was true at the last probe. Idempotent. Any thread. */
    static void stop() {
        synchronized (LinuxMode.class) { stopLocked(); }
    }

    private static void startLocked() {
        if (!enabled || executor != null || !AlwaysOn.foreground || app == null) return;
        ScheduledThreadPoolExecutor created = new ScheduledThreadPoolExecutor(1, new ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, "linuxmode-watch");
                thread.setDaemon(true);
                return thread;
            }
        });
        executor = created;
        watch.reset();
        created.execute(new Probe(created));
    }

    private static void stopLocked() {
        if (executor == null) return;
        if (activeCancel != null) activeCancel.cancel(); // a probe in flight ends at once: an old probe cannot run on beside a new one
        activeCancel = null;
        executor.shutdownNow();
        executor = null;
        watch.reset();
    }

    /** One probe, then the next one scheduled. Runs only on the scheduler's thread, so never two at once. stop() cancels the probe in flight (its socket is closed) and its answer is dropped. */
    private static final class Probe implements Runnable {
        private final ScheduledThreadPoolExecutor mine;

        Probe(ScheduledThreadPoolExecutor mine) { this.mine = mine; }

        @Override public void run() {
            // The device's own capability first (a child process, so it is read here and never on the main thread). A device that
            // cannot run Linux mode, or whose capability cannot be read, runs no watch and shows no notice even with the switch on:
            // the switch stays as saved and the question is asked again soon.
            if (capability(app).state() != LinuxCapability.State.SUPPORTED) {
                synchronized (LinuxMode.class) {
                    if (executor != mine) return;
                    if (!hidden) { hidden = true; watch.reset(); cancelNotice(app); }
                    try {
                        mine.schedule(this, LinuxCapability.UNKNOWN_TTL_MS, TimeUnit.MILLISECONDS);
                    } catch (RejectedExecutionException ignored) { } // stop() raced the end of this check
                }
                return;
            }
            boolean reachable;
            long boot = bootCount(app);
            LinuxModeWatch.Cancel cancel = new LinuxModeWatch.Cancel();
            synchronized (LinuxMode.class) {
                if (executor != mine) return;
                hidden = false;
                activeCancel = cancel;
            }
            try {
                reachable = LinuxModeWatch.answers(LinuxModeWatch.HOST, LinuxModeWatch.PORT, LinuxModeWatch.PROBE_TIMEOUT_MS, cancel);
            } catch (Throwable error) {
                reachable = false;
            }
            synchronized (LinuxMode.class) {
                if (executor != mine) return;
                activeCancel = null;
                try {
                    apply(reachable, boot);
                } catch (Throwable error) {
                    AlwaysOn.logEvent("linux_mode_failed", String.valueOf(error));
                }
                try {
                    mine.schedule(this, watch.nextDelayMs(), TimeUnit.MILLISECONDS);
                } catch (RejectedExecutionException ignored) { } // stop() raced the end of this probe
            }
        }
    }

    /** Under the class lock: records one probe and does what the watch says about the notice and the stored boot. */
    private static void apply(boolean reachable, long boot) {
        LinuxModeWatch.State before = watch.state();
        watch.boot(boot);
        LinuxModeWatch.Act act = watch.record(reachable);
        if (act == LinuxModeWatch.Act.CLEAR) cancelNotice(app);
        else if (act == LinuxModeWatch.Act.POST && !postNotice(app, watch.notice())) watch.retract(); // not shown: not announced, tried again at the next probe
        LinuxModeWatch.State after = watch.state();
        if (after != before) {
            AlwaysOn.logEvent("linux_mode", after.text() + (act == LinuxModeWatch.Act.POST ? " " + watch.notice().name().toLowerCase(java.util.Locale.ROOT) : ""));
        }
        persistLocked();
    }

    /** Under the class lock: stores what a new process of the app needs to carry on (the boot of the last answer, the outage announced), when it changed. */
    private static void persistLocked() {
        long boot = watch.lastReachableBoot();
        LinuxModeWatch.Notice announced = watch.announced();
        if (boot == storedBoot && announced == storedAnnounced) return;
        storedBoot = boot;
        storedAnnounced = announced;
        try { prefs(app).edit().putLong(LAST_REACHABLE_BOOT, boot).putString(ANNOUNCED, announced.name()).apply(); } catch (Throwable ignored) { }
    }

    // --- Notice ---

    /** The Terminal app's launch intent (needs the manifest's queries entry), or null when it is not installed or turned off. Never run by code of ours: only a notification tap does. */
    private static Intent terminalIntent(Context context) {
        return context.getPackageManager().getLaunchIntentForPackage(TERMINAL);
    }

    /** The component a tap on the notice opens (for the lab's status output), or null. */
    static String launchTarget(Context context) {
        try {
            Intent launch = terminalIntent(context);
            return launch == null || launch.getComponent() == null ? null : launch.getComponent().flattenToShortString();
        } catch (Throwable ignored) {
            return null;
        }
    }

    /**
     * Posts the notice. True only if it was shown to Android: notifications enabled (on Android 13+ that includes the permission),
     * the channel not blocked, and notify() did not throw. Under the class lock. A failure is logged once per reason, not on every
     * retry (the next failed probe tries again, every 30 seconds).
     */
    private static boolean postNotice(Context context, LinuxModeWatch.Notice kind) {
        try {
            NotificationManager notifications = context.getSystemService(NotificationManager.class);
            if (!notifications.areNotificationsEnabled()) return postFailed("notifications are off");
            AlwaysOn.ensureChannels(context);
            NotificationChannel channel = notifications.getNotificationChannel(AlwaysOn.CHANNEL_NEEDS_YOU);
            if (channel != null && channel.getImportance() == NotificationManager.IMPORTANCE_NONE) return postFailed("the Needs you channel is blocked");
            Intent launch = terminalIntent(context);
            String title, text;
            switch (kind) {
                case NEVER_REACHABLE:
                    title = "Linux mode is not reachable";
                    text = "It has not answered since you turned it on. " + (launch != null ? "Tap to open the Terminal app." : "Open the Terminal app.");
                    break;
                case NOT_RUNNING:
                    title = "Linux mode is not running";
                    text = launch != null ? "Tap to start it." : "Open the Terminal app to start it.";
                    break;
                default:
                    title = "Linux mode stopped";
                    text = launch != null ? "Tap to restart." : "Open the Terminal app to restart it.";
                    break;
            }
            Notification.Builder builder = new Notification.Builder(context, AlwaysOn.CHANNEL_NEEDS_YOU)
                .setSmallIcon(android.R.drawable.stat_notify_error)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true);
            // A plain launch (NEW_TASK, as getLaunchIntentForPackage sets it): it brings the Terminal app to the front or starts it, never clears or restarts its task.
            if (launch != null) builder.setContentIntent(PendingIntent.getActivity(context, 0, launch, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
            notifications.notify(NOTICE_ID, builder.build());
            postFailure = null;
            return true;
        } catch (Throwable error) {
            return postFailed(String.valueOf(error));
        }
    }

    private static boolean postFailed(String reason) {
        if (!reason.equals(postFailure)) AlwaysOn.logEvent("notice_failed", "linux_mode: " + reason);
        postFailure = reason;
        return false;
    }

    private static void cancelNotice(Context context) {
        try { context.getSystemService(NotificationManager.class).cancel(NOTICE_ID); } catch (Throwable ignored) { }
    }

    // --- Status ---

    /**
     * Adds the watch to the status record (health "service"): linux_mode is off, unknown (switch on, nothing answered or
     * failed twice yet, or the service is down), reachable or unreachable. While the switch is off that is all there is;
     * on, also linux_mode_since (epoch ms of the last change of linux_mode) and linux_mode_failures (probes that failed in a
     * row; one failure leaves the state as it was). A device that is not known to support Linux mode reports off, whatever
     * the saved switch says: no watch runs there. In memory only, never throws.
     */
    static void addStatus(JSONObject status) {
        LinuxModeWatch current = watch;
        boolean notRunning = current == null || hidden;
        LinuxModeWatch.State state = notRunning ? LinuxModeWatch.State.OFF : current.state();
        AlwaysOn.put(status, "linux_mode", state.text());
        if (state == LinuxModeWatch.State.OFF) return;
        AlwaysOn.put(status, "linux_mode_since", current.since());
        AlwaysOn.put(status, "linux_mode_failures", current.failures());
    }

    private static long bootCount(Context context) {
        try { return Settings.Global.getInt(context.getContentResolver(), Settings.Global.BOOT_COUNT, -1); } catch (Throwable ignored) { return -1; }
    }

    // --- Capability ---

    private static final Object CAPABILITY_LOCK = new Object();
    private static LinuxCapability capability; // guarded by CAPABILITY_LOCK; a new process reads the facts afresh

    /** This device's Linux mode capability (one per process, with a short-lived answer). Its state() reads facts: never call that on the main thread. */
    static LinuxCapability capability(Context context) {
        synchronized (CAPABILITY_LOCK) {
            if (capability == null) {
                final Context holder = context.getApplicationContext() != null ? context.getApplicationContext() : context;
                capability = new LinuxCapability(new AndroidFacts(holder), new LongSupplier() { @Override public long getAsLong() { return android.os.SystemClock.elapsedRealtime(); } });
            }
            return capability;
        }
    }

    /** The facts of docs/LINUX_VM_MODE.md from public APIs (ToolsLabActivity.vmProbe is the lab's copy): package manager, getprop, ActivityManager, StatFs. */
    private static final class AndroidFacts implements LinuxCapability.Probe {
        private static final String VM_PROPERTY = "ro.boot.hypervisor.vm.supported", FEATURE = "android.software.virtualization_framework";
        private static final long GETPROP_TIMEOUT_MS = 3000;
        private final Context context;

        AndroidFacts(Context context) { this.context = context; }

        @Override public int sdk() { return android.os.Build.VERSION.SDK_INT; }

        @Override public boolean virtualizationFeature() { return context.getPackageManager().hasSystemFeature(FEATURE); }

        @Override public String nonProtectedVmProperty() throws IOException {
            Process process = new ProcessBuilder("/system/bin/getprop", VM_PROPERTY).redirectErrorStream(true).start();
            try {
                if (!process.waitFor(GETPROP_TIMEOUT_MS, TimeUnit.MILLISECONDS)) throw new IOException("getprop did not finish");
                if (process.exitValue() != 0) throw new IOException("getprop failed");
                byte[] buffer = new byte[256];
                int length = Math.max(0, process.getInputStream().read(buffer)); // a property value is a few bytes
                return new String(buffer, 0, length, java.nio.charset.StandardCharsets.UTF_8).trim();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IOException("interrupted");
            } finally {
                process.destroyForcibly();
            }
        }

        @Override public boolean terminalInstalled() {
            try {
                context.getPackageManager().getPackageInfo(TERMINAL, android.content.pm.PackageManager.MATCH_DISABLED_COMPONENTS);
                return true;
            } catch (android.content.pm.PackageManager.NameNotFoundException absent) {
                return false;
            }
        }

        @Override public long totalRamBytes() {
            android.app.ActivityManager.MemoryInfo memory = new android.app.ActivityManager.MemoryInfo();
            context.getSystemService(android.app.ActivityManager.class).getMemoryInfo(memory);
            return memory.totalMem;
        }

        @Override public long totalDataBytes() { return new android.os.StatFs(android.os.Environment.getDataDirectory().getPath()).getTotalBytes(); }
    }

    private static SharedPreferences prefs(Context context) {
        return context.createDeviceProtectedStorageContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }
}
