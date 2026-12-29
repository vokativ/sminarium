package com.vokativ.phoneagent.authlab;

import android.app.ActivityManager;
import android.app.ApplicationExitInfo;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.usage.UsageStatsManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.PowerManager;
import android.provider.Settings;
import org.json.JSONObject;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * "Always on": the user's switch that keeps AgentService, and with it the job server, running while no session does.
 * Holds the flag, the notification channels and the two notices that ask for the user (stopped, unlock), the status
 * record that the job server reports as health "service", and the small event log that says why the service was ever
 * down. The flag and the log live in device-protected storage, which exists before the first unlock; nothing here
 * ever stores prompts, harness output or tokens.
 *
 * The flag only decides whether the service may stay up with no session; AgentService owns that rule.
 */
final class AlwaysOn {
    static final String CHANNEL_SESSIONS = "sessions", CHANNEL_NEEDS_YOU = "needs_you";
    private static final int UNLOCK_NOTICE_ID = 2, STOPPED_NOTICE_ID = 3;
    private static final String PREFS = "alwayson", ENABLED = "enabled", BOOT_COUNT = "boot_count", EXIT_TIME = "last_exit_time",
        OUTAGE = "last_outage";
    private static final String EVENTS = "alwayson-events.jsonl";
    private static final int MAX_EVENTS = 200;
    private static final int UNKNOWN = -1;
    // File IO of the event log happens here, never on the caller's thread (the main thread logs too).
    private static final Executor LOG = Executors.newSingleThreadExecutor(new ThreadFactory() {
        @Override public Thread newThread(Runnable task) {
            Thread thread = new Thread(task, "alwayson-log");
            thread.setDaemon(true);
            return thread;
        }
    });
    private static final String[] LIMITS = {"notifications_enabled", "background_restricted", "standby_bucket", "ignoring_battery_optimisations",
        "low_power_standby", "device_secure", "vpn_up"};

    // Written by AgentService on its lifecycle; read by status().
    static volatile long since;
    static volatile String startReason;
    static volatile boolean foreground, startRefused, serverFailed;

    private static volatile boolean enabled;
    private static volatile Context app;
    private static volatile JSONObject lastOutage;
    private static volatile boolean bootStartMissed;

    private AlwaysOn() { }

    /** The user's switch, as loaded by init and written by setEnabled. */
    static boolean isEnabled() { return enabled; }

    /** Loads the flag from device-protected storage and creates the notification channels. Application.onCreate only. */
    static void init(Context context) {
        app = context.getApplicationContext() != null ? context.getApplicationContext() : context;
        try { enabled = prefs(app).getBoolean(ENABLED, false); } catch (Throwable ignored) { }
        try { ensureChannels(app); } catch (Throwable ignored) { }
        try { LinuxMode.init(app); } catch (Throwable ignored) { }
    }

    /**
     * Writes the flag with commit(), then starts the service (on) or lets it stop when no session needs it (off).
     * Does storage IO: call it off the main thread. Returns false, with the flag in memory unchanged and a save_failed
     * event logged, when the write failed (a full disk must neither claim success nor bring Always on back after a restart).
     */
    static boolean setEnabled(Context context, boolean value) {
        // One switch at a time; a failed commit() leaves the new value in SharedPreferences' memory, and a later successful
        // commit (recordStart) would persist it: put the old value back.
        synchronized (AlwaysOn.class) {
            boolean previous = enabled;
            try {
                if (!prefs(context).edit().putBoolean(ENABLED, value).commit()) {
                    undo(context, previous);
                    logEvent("save_failed", "commit returned false");
                    return false;
                }
            } catch (Throwable error) {
                undo(context, previous);
                logEvent("save_failed", error.getClass().getName());
                return false;
            }
            enabled = value;
        }
        logEvent(value ? "enabled" : "disabled", null);
        if (value) {
            startRefused = false;
            startIfEnabled(context, "enable");
        } else {
            cancelNotices(context);
            AgentService.stopIfIdle();
        }
        return true;
    }

    private static void undo(Context context, boolean previous) {
        try { prefs(context).edit().putBoolean(ENABLED, previous).apply(); } catch (Throwable ignored) { }
    }

    /**
     * Asks Android to start AgentService when the flag is on. Reasons: boot, update, open, enable, sticky, session.
     * A refusal (Android 12+ background start limits, or a replayed boot broadcast) is recorded and shown as the
     * "Sminarium is stopped" notice, whose tap starts the service. Never throws.
     */
    static void startIfEnabled(Context context, String reason) {
        if (!enabled || Role.isPhone(context)) return;
        try {
            context.startForegroundService(new Intent(context, AgentService.class).putExtra("reason", reason));
        } catch (Throwable error) {
            startRefused = true;
            logEvent("start_refused", reason + ": " + error);
            postStoppedNotice(context);
        }
    }

    // --- Notices ---

    /** Idempotent. The sessions channel is the service's own notice; needs_you carries the two notices that ask for the user. */
    static void ensureChannels(Context context) {
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        NotificationChannel sessions = new NotificationChannel(CHANNEL_SESSIONS, "Sminarium status", NotificationManager.IMPORTANCE_LOW);
        sessions.setShowBadge(false);
        NotificationChannel needsYou = new NotificationChannel(CHANNEL_NEEDS_YOU, "Needs you", NotificationManager.IMPORTANCE_DEFAULT);
        needsYou.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        notifications.createNotificationChannel(sessions);
        notifications.createNotificationChannel(needsYou);
    }

    /** "Sminarium is stopped / Tap to start it.": the tap starts AgentService (a notification tap may start a foreground service). */
    static void postStoppedNotice(Context context) {
        try {
            ensureChannels(context);
            PendingIntent start = PendingIntent.getForegroundService(context, 0,
                new Intent(context, AgentService.class).putExtra("reason", "open"), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            Notification notice = new Notification.Builder(context, CHANNEL_NEEDS_YOU)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("Sminarium is stopped")
                .setContentText("Tap to start it.")
                .setContentIntent(start)
                .setAutoCancel(true)
                .build();
            context.getSystemService(NotificationManager.class).notify(STOPPED_NOTICE_ID, notice);
        } catch (Throwable error) {
            logEvent("notice_failed", "stopped: " + error);
        }
    }

    /** Shown after a restart while the phone is locked: the service cannot start until the first unlock. No secrets, public on the lock screen. */
    static void postUnlockNotice(Context context) {
        try {
            ensureChannels(context);
            String text = "This device restarted. Unlock it once. Sminarium starts by itself.";
            Notification notice = new Notification.Builder(context, CHANNEL_NEEDS_YOU)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("Unlock to start Sminarium")
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .build();
            context.getSystemService(NotificationManager.class).notify(UNLOCK_NOTICE_ID, notice);
        } catch (Throwable error) {
            logEvent("notice_failed", "unlock: " + error);
        }
    }

    static void cancelNotices(Context context) {
        try {
            NotificationManager notifications = context.getSystemService(NotificationManager.class);
            notifications.cancel(UNLOCK_NOTICE_ID);
            notifications.cancel(STOPPED_NOTICE_ID);
        } catch (Throwable ignored) { }
    }

    // --- Status ---

    /**
     * The status record (also health "service"). Computed on demand from in-memory state and cheap system reads; each
     * limit is read on its own, and an unreadable one is null. State is "degraded" (with degraded_reason) while the
     * service runs but Android limits it: the app is background-restricted or Low Power Standby pauses it. Never throws.
     */
    static JSONObject status(Context context) {
        JSONObject status = new JSONObject();
        try {
            boolean on = enabled, session = AgentService.sessionRunning();
            boolean sweepDone = AuthLabApplication.sweepDone(), serverReady = JobSessions.running();
            Object restricted = limit(context, "background_restricted"), standby = limit(context, "low_power_standby");
            String degradedReason = Boolean.TRUE.equals(restricted) ? "background_restricted"
                : Boolean.TRUE.equals(standby) ? "low_power_standby" : null;
            String state;
            if (!on && !session) state = "off";
            else if (startRefused || (serverFailed && !serverReady) || degradedReason != null) state = "degraded";
            else if (session) state = "working";
            else if (foreground && sweepDone && serverReady) state = "ready";
            else state = "starting";
            long started = since;
            put(status, "always_on", on);
            put(status, "state", state);
            put(status, "degraded_reason", degradedReason == null || "off".equals(state) ? JSONObject.NULL : degradedReason);
            put(status, "since", started > 0 ? (Object) started : JSONObject.NULL);
            put(status, "start_reason", startReason == null ? JSONObject.NULL : startReason);
            put(status, "server_ready", serverReady);
            put(status, "sweep_done", sweepDone);
            put(status, "last_outage", lastOutage == null ? JSONObject.NULL : lastOutage);
            put(status, "boot_start_missed_suspected", bootStartMissed);
            LinuxMode.addStatus(status);
            JSONObject limits = new JSONObject();
            for (String key : LIMITS) {
                put(limits, key, "background_restricted".equals(key) ? restricted : "low_power_standby".equals(key) ? standby : limit(context, key));
            }
            put(status, "limits", limits);
            put(status, "battery", battery(context));
        } catch (Throwable ignored) { }
        return status;
    }

    /**
     * The host's battery for the phone's health view (docs/PHONE_FLOW.md part 4, item 5): {@code level} 0 to 100 and {@code charging}
     * (a charger or a dock is connected). Both are null where the sticky battery broadcast cannot be read. Never throws.
     */
    private static JSONObject battery(Context context) {
        JSONObject battery = new JSONObject();
        Object level = JSONObject.NULL, charging = JSONObject.NULL;
        try {
            Intent sticky = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (sticky != null) {
                int raw = sticky.getIntExtra("level", -1), scale = sticky.getIntExtra("scale", -1);
                if (raw >= 0 && scale > 0) level = Math.min(100, raw * 100 / scale);
                charging = sticky.getIntExtra("plugged", 0) != 0;
            }
        } catch (Throwable ignored) { }
        put(battery, "level", level);
        put(battery, "charging", charging);
        return battery;
    }

    private static Object limit(Context context, String key) {
        try {
            switch (key) {
                case "notifications_enabled": return context.getSystemService(NotificationManager.class).areNotificationsEnabled();
                case "background_restricted": return context.getSystemService(ActivityManager.class).isBackgroundRestricted();
                case "standby_bucket": return context.getSystemService(UsageStatsManager.class).getAppStandbyBucket();
                case "ignoring_battery_optimisations":
                    return context.getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(context.getPackageName());
                case "low_power_standby": {
                    Boolean limiting = lowPowerStandby(context);
                    return limiting == null ? JSONObject.NULL : limiting;
                }
                case "device_secure": return context.getSystemService(KeyguardManager.class).isDeviceSecure();
                case "vpn_up": {
                    ConnectivityManager connectivity = context.getSystemService(ConnectivityManager.class);
                    Network network = connectivity.getActiveNetwork();
                    NetworkCapabilities capabilities = network == null ? null : connectivity.getNetworkCapabilities(network);
                    return capabilities != null && capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN);
                }
                default: break;
            }
        } catch (Throwable ignored) { }
        return JSONObject.NULL;
    }

    /** True when Low Power Standby is on and does not exempt this app; null below Android 13, where it does not exist. */
    static Boolean lowPowerStandby(Context context) {
        if (android.os.Build.VERSION.SDK_INT < 33) return null;
        PowerManager power = context.getSystemService(PowerManager.class);
        if (!power.isLowPowerStandbyEnabled()) return false;
        return android.os.Build.VERSION.SDK_INT >= 34 ? !power.isExemptFromLowPowerStandby() : Boolean.TRUE;
    }

    // --- Why the service was down ---

    /**
     * Called once per service start, off the main thread. Finds the newest exit record of an earlier process of this app
     * that has not been reported yet (or, with none, a changed boot count) and keeps it as last_outage; stores the boot
     * count; appends one start event to the log.
     */
    static void recordStart(Context context, String reason) {
        try {
            long now = System.currentTimeMillis();
            SharedPreferences prefs = prefs(context);
            int bootCount = Settings.Global.getInt(context.getContentResolver(), Settings.Global.BOOT_COUNT, UNKNOWN);
            int lastBootCount = prefs.getInt(BOOT_COUNT, UNKNOWN);
            boolean bootChanged = bootCount != UNKNOWN && lastBootCount != UNKNOWN && bootCount != lastBootCount;
            long reported = prefs.getLong(EXIT_TIME, 0);
            ApplicationExitInfo exit = previousExit(context);
            JSONObject outage = null;
            SharedPreferences.Editor edit = prefs.edit();
            if (exit != null && exit.getTimestamp() > reported) {
                outage = outage(exit, now);
                edit.putLong(EXIT_TIME, exit.getTimestamp());
            } else if (bootChanged) {
                boolean locked = "boot".equals(reason) && context.getSystemService(KeyguardManager.class).isDeviceSecure();
                outage = new JSONObject().put("from", JSONObject.NULL).put("to", now).put("cause", locked ? "restart_locked" : "unknown")
                    .put("exit", JSONObject.NULL);
            }
            if (outage != null) edit.putString(OUTAGE, outage.toString());
            else {
                String kept = prefs.getString(OUTAGE, null);
                outage = kept == null ? null : new JSONObject(kept);
            }
            // Under the switch lock: a commit between setEnabled's failed write and its undo would persist the rejected value.
            synchronized (AlwaysOn.class) { edit.putInt(BOOT_COUNT, bootCount).commit(); }
            lastOutage = outage;
            // Not within 2 minutes of the boot: BOOT_COMPLETED can lag the first unlock by up to 26 s (probe, Android 12), so an early open is no symptom.
            bootStartMissed = bootChanged && !"boot".equals(reason) && !"update".equals(reason)
                && android.os.SystemClock.elapsedRealtime() > 120_000;
            JSONObject event = event("start").put("reason", reason).put("boot_count", bootCount)
                .put("boot_start_missed_suspected", bootStartMissed);
            if (outage != null) event.put("last_outage", outage);
            append(event);
        } catch (Throwable error) {
            logEvent("record_failed", String.valueOf(error));
        }
    }

    /** Newest exit record that belongs to an earlier process of this app, or null. */
    private static ApplicationExitInfo previousExit(Context context) {
        List<ApplicationExitInfo> records = context.getSystemService(ActivityManager.class).getHistoricalProcessExitReasons(null, 0, 5);
        int self = android.os.Process.myPid();
        ApplicationExitInfo newest = null;
        for (ApplicationExitInfo info : records) {
            if (info.getPid() == self) continue;
            if (newest == null || info.getTimestamp() > newest.getTimestamp()) newest = info;
        }
        return newest;
    }

    private static JSONObject outage(ApplicationExitInfo info, long now) throws Exception {
        String description = info.getDescription() == null ? "" : info.getDescription();
        JSONObject exit = new JSONObject().put("reason", info.getReason()).put("status", info.getStatus())
            .put("importance", info.getImportance()).put("description", description.length() > 200 ? description.substring(0, 200) : description);
        return new JSONObject().put("from", info.getTimestamp()).put("to", now).put("cause", cause(info.getReason(), description)).put("exit", exit);
    }

    private static String cause(int reason, String description) {
        switch (reason) {
            case ApplicationExitInfo.REASON_USER_REQUESTED:
                // Before Android 14 an update is USER_REQUESTED with "installPackageLI", and force-stop has no bracket tag.
                return description.contains("installPackageLI") || description.contains("killDueToPackageUpdate") ? "update" : "user_stop";
            case ApplicationExitInfo.REASON_USER_STOPPED: return "user_stop";
            case ApplicationExitInfo.REASON_PERMISSION_CHANGE: return "permission_change"; // the user revoked a permission (Android kills the app)
            case 16: return "update"; // REASON_PACKAGE_UPDATED (API 34), the same value on older releases
            case ApplicationExitInfo.REASON_CRASH:
            case ApplicationExitInfo.REASON_CRASH_NATIVE:
            case ApplicationExitInfo.REASON_ANR: return "crash";
            case ApplicationExitInfo.REASON_LOW_MEMORY:
            case ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE: return "memory";
            case ApplicationExitInfo.REASON_OTHER: return description.contains("MemoryLimiter") ? "memory" : "killed_by_phone";
            case ApplicationExitInfo.REASON_SIGNALED:
            case ApplicationExitInfo.REASON_FREEZER:
            case ApplicationExitInfo.REASON_UNKNOWN: return "killed_by_phone";
            default: return "unknown";
        }
    }

    // --- Event log: files/alwayson-events.jsonl in device-protected storage, newest 200 lines ---

    static JSONObject event(String name) throws Exception {
        return new JSONObject().put("time", System.currentTimeMillis()).put("event", name);
    }

    /**
     * One event with an optional short detail (an exception class, or an Android/system exception text; never a prompt,
     * output or token). Queued on a single background thread, so the caller never does file IO. Never throws.
     */
    static void logEvent(String name, String detail) {
        try {
            final JSONObject event = eventWithDetail(name, detail);
            LOG.execute(new Runnable() { @Override public void run() { append(event); } });
        } catch (Throwable ignored) { }
    }

    /** Like logEvent, but writes on the caller's thread before returning: for a dying process (the crash handler). Never throws. */
    static void logEventNow(String name, String detail) {
        try { append(eventWithDetail(name, detail)); } catch (Throwable ignored) { }
    }

    private static JSONObject eventWithDetail(String name, String detail) throws Exception {
        JSONObject event = event(name);
        if (detail != null) event.put("detail", detail.length() > 300 ? detail.substring(0, 300) : detail);
        return event;
    }

    static synchronized void append(JSONObject event) {
        try {
            Context context = app;
            if (context == null) return;
            File file = new File(context.createDeviceProtectedStorageContext().getFilesDir(), EVENTS);
            List<String> lines = new ArrayList<>();
            if (file.isFile()) lines.addAll(Files.readAllLines(file.toPath(), StandardCharsets.UTF_8));
            lines.add(event.toString());
            while (lines.size() > MAX_EVENTS) lines.remove(0);
            File temporary = new File(file.getPath() + ".tmp");
            Files.write(temporary.toPath(), lines, StandardCharsets.UTF_8);
            Files.move(temporary.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (Throwable ignored) { } // nowhere left to report it
    }

    static JSONObject put(JSONObject object, String key, Object value) {
        try { object.put(key, value); } catch (Exception ignored) { }
        return object;
    }

    private static SharedPreferences prefs(Context context) {
        return context.createDeviceProtectedStorageContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }
}
