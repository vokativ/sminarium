package com.vokativ.phoneagent.authlab;

import android.app.ActivityManager;
import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import org.json.JSONObject;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The always-on service (formerly SessionService; backlog §10 and area 2). Without a foreground service Android cuts
 * the app's network as soon as the screen is off or the lock screen shows (procState TPSL, blocked=APP_BACKGROUND),
 * and a cached app is frozen. This service of type specialUse, with its notification, keeps the app able to work, and
 * it hosts the job server.
 *
 * One rule: the service stays up while AlwaysOn.isEnabled() || a session is running. There are no modes. While a
 * session runs it also holds a partial wake lock so the CPU does not suspend; an idle service holds none.
 *
 * SessionRunner.run() calls begin() first and end() last; AlwaysOn starts the service when the user turns Always on on
 * and when the phone or the app restarts. begin() always asks for a start, so a session never assumes the service is up.
 * onStartCommand() promotes to the foreground before anything else (Android allows only a few seconds), then stops the
 * service again at once if neither the flag nor a session wants it. Only stopSelf with a start id is used, never
 * stopService (a pending start that is stopped before it reaches the foreground crashes the app).
 * One session at a time (SessionRunner), so there is one notification and one wake lock.
 * While the service is up and the user's Linux mode switch is on, LinuxMode probes agentd (started after the first start, stopped in onDestroy).
 */
public final class AgentService extends Service {
    private static final int NOTIFICATION_ID = 1;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    // Main thread only, except current (read by AlwaysOn.status): the session the service is for (null when idle),
    // its harness and start time, the running service and its last start id.
    private static volatile String current;
    private static volatile String currentHarness; // volatile: the dashboard reads both off the main thread
    private static volatile long currentStart;
    // Every session the service is for, oldest first (several tasks run at once, D86): id to harness and start. Main thread only; `current*` above is the oldest.
    private static final java.util.LinkedHashMap<String, String> ACTIVE = new java.util.LinkedHashMap<String, String>();
    private static final java.util.HashMap<String, Long> ACTIVE_START = new java.util.HashMap<String, Long>();
    private static volatile int activeCount;
    private static final java.util.concurrent.ConcurrentHashMap<String, CountDownLatch> LATCHES = new java.util.concurrent.ConcurrentHashMap<String, CountDownLatch>();
    private static AgentService instance;
    private static int lastStartId;
    private static volatile String outcome;
    // The notice's text line when a limit applies (Low Power Standby, battery Restricted); set off the main thread.
    private static volatile String limitLine;
    // Guarded by AgentService.class.
    private static PowerManager.WakeLock wakeLock;
    private static final WakeOwner WAKE_OWNER = new WakeOwner(); // whose session holds wakeLock: a late end() of an earlier one must not release it
    private static boolean serverStarting;
    // Any thread: the context for refreshLimits, and one limit refresh at a time.
    private static volatile Context appContext;
    private static final AtomicBoolean LIMITS_RUNNING = new AtomicBoolean();

    private boolean workerStarted;

    /**
     * Takes the wake lock and starts the foreground service for session id (harness names it in the notice: its key as
     * SessionRunner has it), waiting up to 5 s for it to reach the foreground unless called on the main thread. Never
     * throws: a refusal is reported in the returned record (stored in the session's status.json as
     * "foreground_service"), and the session runs on without the service.
     */
    static JSONObject begin(Context context, final String id, final String harness, long wakeLockMillis) {
        JSONObject record = new JSONObject();
        try {
            synchronized (AgentService.class) {
                if (wakeLock == null) {
                    PowerManager power = (PowerManager) context.getSystemService(POWER_SERVICE);
                    wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "phoneagent:session");
                    wakeLock.setReferenceCounted(false);
                }
                // The timeout is a backstop against a leak; end() releases it when the session finishes.
                wakeLock.acquire(wakeLockMillis);
                WAKE_OWNER.claim(id);
            }
            record.put("wake_lock", true);
        } catch (Exception error) {
            AlwaysOn.put(record, "wake_lock", String.valueOf(error));
        }
        AlwaysOn.put(record, "always_on", AlwaysOn.isEnabled());
        try {
            NotificationManager notifications = (NotificationManager) context.getSystemService(NOTIFICATION_SERVICE);
            AlwaysOn.ensureChannels(context);
            PowerManager power = (PowerManager) context.getSystemService(POWER_SERVICE);
            record.put("notifications_enabled", notifications.areNotificationsEnabled())
                .put("battery_optimisation_exempt", power.isIgnoringBatteryOptimizations(context.getPackageName()));
        } catch (Exception ignored) { }
        final CountDownLatch latch = new CountDownLatch(1);
        // Set on the main thread before the start request, so onStartCommand always finds its session.
        Runnable claim = new Runnable() { @Override public void run() {
            ACTIVE.put(id, harness); ACTIVE_START.put(id, System.currentTimeMillis()); LATCHES.put(id, latch); outcome = null;
            refreshCurrent();
        } };
        boolean mainThread = Looper.myLooper() == Looper.getMainLooper();
        if (mainThread) claim.run(); else MAIN.post(claim);
        refreshLimits(context);
        try {
            context.startForegroundService(new Intent(context, AgentService.class).putExtra("id", id).putExtra("reason", "session"));
        } catch (Throwable error) {
            // Android 12+: ForegroundServiceStartNotAllowedException when the app is in the background and not exempt.
            AlwaysOn.put(record, "state", "refused: " + error);
            MAIN.post(new Runnable() { @Override public void run() {
                if (!ACTIVE.containsKey(id)) return;
                ACTIVE.remove(id); ACTIVE_START.remove(id); LATCHES.remove(id);
                refreshCurrent();
                if (ACTIVE.isEmpty()) settle();
            } });
            return record;
        }
        if (mainThread) return AlwaysOn.put(record, "state", "requested");
        try {
            AlwaysOn.put(record, "state", latch.await(5, TimeUnit.SECONDS) ? outcome : "not started within 5 s");
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            AlwaysOn.put(record, "state", "interrupted");
        }
        return record;
    }

    /**
     * Releases the wake lock, if session id still owns it (a session that began after id took it over: its lock stays), and, if Always on
     * is off, stops the service when it is still for session id. Safe to call more than once.
     */
    static void end(final String id) {
        synchronized (AgentService.class) {
            if (WAKE_OWNER.release(id) && wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        }
        MAIN.post(new Runnable() { @Override public void run() {
            if (!ACTIVE.containsKey(id)) return;
            ACTIVE.remove(id); ACTIVE_START.remove(id); LATCHES.remove(id);
            refreshCurrent();
            if (ACTIVE.isEmpty()) settle();
            else refreshNotice();
        } });
        refreshLimits(null);
    }

    /** Stops the service if neither Always on nor a session wants it (AlwaysOn.setEnabled(false)). Any thread. */
    static void stopIfIdle() {
        MAIN.post(new Runnable() { @Override public void run() { settle(); } });
    }

    /**
     * Test only (AuthLabActivity action=alwayson state=notice_test): stops the running service and leaves the Always on
     * flag as it is, so a test can see the "Sminarium is stopped" notice's recovery. Nothing else.
     */
    static void stopForTest() {
        MAIN.post(new Runnable() { @Override public void run() { if (instance != null) instance.stopSelf(lastStartId); } });
    }

    /**
     * Re-reads the limit line (Low Power Standby, battery Restricted) on a short background thread, then posts the notice
     * again. Called when a session begins or ends and when status is asked for through the activity; not from health,
     * which stays cheap. A null context uses the last one seen. Any thread.
     */
    static void refreshLimits(Context context) {
        if (context != null) appContext = context.getApplicationContext() != null ? context.getApplicationContext() : context;
        final Context use = appContext;
        if (use == null || !LIMITS_RUNNING.compareAndSet(false, true)) return;
        new Thread(new Runnable() { @Override public void run() {
            try {
                limitLine = limitLine(use);
                MAIN.post(new Runnable() { @Override public void run() { refreshNotice(); } });
            } finally {
                LIMITS_RUNNING.set(false);
            }
        } }, "agent-limits").start();
    }

    /** Main thread: the oldest session is `current`, how many there are is activeCount. */
    private static void refreshCurrent() {
        activeCount = ACTIVE.size();
        if (ACTIVE.isEmpty()) { current = null; currentHarness = null; currentStart = 0; return; }
        String oldest = ACTIVE.keySet().iterator().next();
        current = oldest; currentHarness = ACTIVE.get(oldest); currentStart = ACTIVE_START.get(oldest);
    }

    static boolean sessionRunning() { return activeCount > 0; }

    /** How many sessions (tasks, jobs, sign-in checks) the service is for now. */
    static int sessionCount() { return activeCount; }

    /** The id of the session the service is for (null when idle), for the dashboard's verdict: a task, a job or a sign-in check. Never shown. */
    static String currentId() { return current; }

    /** The harness key of that session and when it started; null and 0 when idle. */
    static String currentHarnessKey() { return currentHarness; }

    static long currentStartMillis() { return currentStart; }

    /** Main thread: the state changed. Stop when nothing wants the service, else show the new state. Only the last start request is stopped, so a later begin() keeps the service. */
    private static void settle() {
        if (instance == null) return;
        if ((!AlwaysOn.isEnabled() || Role.isPhone(instance)) && ACTIVE.isEmpty()) instance.stopSelf(lastStartId);
        else refreshNotice();
    }

    /** Main thread. Posts the notice again: also brings back one the user swiped away (Android 14+). */
    private static void refreshNotice() {
        AgentService service = instance;
        if (service == null) return;
        try {
            service.getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, buildNotice(service));
        } catch (Throwable ignored) { }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        // First, whatever the intent (null after Android restarts the service): from static state only, no file IO.
        String result;
        try {
            Notification notice = buildNotice(this);
            if (Build.VERSION.SDK_INT >= 34) startForeground(NOTIFICATION_ID, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            else startForeground(NOTIFICATION_ID, notice);
            result = "foreground";
        } catch (Throwable error) {
            result = "refused: " + error;
        }
        instance = this;
        lastStartId = startId;
        String id = intent == null ? null : intent.getStringExtra("id");
        String reason = intent == null ? "sticky" : intent.getStringExtra("reason") == null ? "open" : intent.getStringExtra("reason");
        boolean foreground = "foreground".equals(result);
        AlwaysOn.foreground = foreground;
        AlwaysOn.startRefused = !foreground;
        if (id != null) {
            CountDownLatch latch = LATCHES.get(id);
            if (latch != null) {
                outcome = result;
                latch.countDown();
            }
        }
        boolean keepAlwaysOn = AlwaysOn.isEnabled() && !Role.isPhone(this);
        if (!foreground) {
            // A service started with startForegroundService that never reaches the foreground gets the app killed after
            // about 10 s (PR #17 review R2-1); a session runs on without it, as recorded.
            stopSelf(startId);
            if (keepAlwaysOn) AlwaysOn.postStoppedNotice(this);
            AlwaysOn.logEvent("foreground_refused", result);
            return START_NOT_STICKY;
        }
        AlwaysOn.cancelNotices(this);
        if (!keepAlwaysOn && ACTIVE.isEmpty()) {
            stopSelf(startId);
        } else {
            if (!workerStarted) {
                workerStarted = true;
                AlwaysOn.since = System.currentTimeMillis();
                AlwaysOn.startReason = reason;
                startWorker(getApplicationContext(), reason);
                LinuxMode.start(); // the Linux mode watch, when its switch is on: probes now, then every few minutes
            }
            // Also when Always on is turned on while a session's service is already up (a second start request).
            if (keepAlwaysOn) startServer(getApplicationContext());
        }
        return START_STICKY;
    }

    /** Off the main thread: the exit-info bookkeeping and the notice's limit line. */
    private static void startWorker(final Context context, final String reason) {
        new Thread(new Runnable() { @Override public void run() {
            AlwaysOn.recordStart(context, reason);
            limitLine = limitLine(context);
            MAIN.post(new Runnable() { @Override public void run() { refreshNotice(); } });
        } }, "agent-service").start();
    }

    /**
     * Off the main thread, while Always on is on: the job server, which binds after the startup sweep. One start loop at
     * a time. ensureServer returns false when the sweep did not finish in 30 s (nothing bound) and throws when the bind
     * fails: both are retried, every 30 s at most, for as long as Always on stays on; serverFailed (state degraded) shows
     * meanwhile. The loop retires, and a re-enable starts a new one, under one lock: the check "still wanted and not
     * running yet" and the clearing of serverStarting cannot be separated by a startServer call (setEnabled sets the flag
     * before it asks for a start).
     */
    private static void startServer(final Context context) {
        synchronized (AgentService.class) {
            if (serverStarting || JobSessions.running()) return;
            serverStarting = true;
        }
        new Thread(new Runnable() { @Override public void run() {
            boolean retired = false;
            try {
                boolean logged = false;
                while (true) {
                    synchronized (AgentService.class) {
                        if (!AlwaysOn.isEnabled() || Role.isPhone(context) || JobSessions.running()) { serverStarting = false; retired = true; return; }
                    }
                    String failure = "startup sweep did not finish";
                    try {
                        if (JobSessions.ensureServerIfAlwaysOn(context)) { AlwaysOn.serverFailed = false; continue; }
                        if (!AlwaysOn.isEnabled() || Role.isPhone(context)) continue;
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        return;
                    } catch (Throwable error) {
                        failure = String.valueOf(error);
                        Thread.sleep(30_000);
                    }
                    AlwaysOn.serverFailed = true;
                    if (!logged) { logged = true; AlwaysOn.logEvent("server_failed", failure); }
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            } finally {
                if (!retired) synchronized (AgentService.class) { serverStarting = false; }
            }
        } }, "agent-server").start();
    }

    private static String limitLine(Context context) {
        try {
            if (Boolean.TRUE.equals(AlwaysOn.lowPowerStandby(context))) return "Pauses when the screen is off. Open the app to fix.";
        } catch (Throwable ignored) { }
        try {
            if (context.getSystemService(ActivityManager.class).isBackgroundRestricted()) return "Android's battery setting is stopping it.";
        } catch (Throwable ignored) { }
        return null;
    }

    /** The notice for the current state; main thread, in-memory state only. Never the prompt or the task name. */
    private static Notification buildNotice(Context context) {
        try { AlwaysOn.ensureChannels(context); } catch (Throwable ignored) { } // a channel the user deleted comes back
        PendingIntent open = PendingIntent.getActivity(context, 0,
            new Intent(context, HostActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP), // the dashboard (note 34): the lab screen was a developer page
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder builder = new Notification.Builder(context, AlwaysOn.CHANNEL_SESSIONS)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentIntent(open)
            .setOnlyAlertOnce(true)
            .setOngoing(true);
        String limit = limitLine;
        if (ACTIVE.size() > 1) {
            java.util.Set<String> names = new java.util.LinkedHashSet<String>();
            for (String harness : ACTIVE.values()) names.add(harnessName(harness));
            builder.setContentTitle(ACTIVE.size() + " tasks are working")
                .setContentText(limit != null ? limit : android.text.TextUtils.join(", ", names))
                .setWhen(currentStart).setShowWhen(true).setUsesChronometer(true);
        } else if (current != null) {
            builder.setContentTitle(harnessName(currentHarness) + " is working")
                .setContentText(limit != null ? limit : "Started " + new SimpleDateFormat("HH:mm", Locale.getDefault()).format(new Date(currentStart)))
                .setWhen(currentStart).setShowWhen(true).setUsesChronometer(true);
        } else {
            builder.setContentTitle("Ready for tasks").setContentText(limit != null ? limit : "Send one from the phone you carry.");
        }
        if (Build.VERSION.SDK_INT >= 31) builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        return builder.build();
    }

    /** The name the user knows, from the harness key (SessionRunner, JobSessions). The one place that maps them. */
    private static String harnessName(String key) {
        if (key == null) return "Your agent";
        switch (key) {
            case "codex": return "Codex";
            case "claude": return "Claude Code";
            case "agy":
            case "antigravity": return "Antigravity";
            case "pi": return "Pi";
            case "omp": return "OMP";
            case "vibe": return "Mistral Vibe";
            default: return "Your agent";
        }
    }

    @Override public void onDestroy() {
        if (instance == this) {
            instance = null;
            AlwaysOn.foreground = false;
            AlwaysOn.since = 0;
            AlwaysOn.startReason = null;
            LinuxMode.stop();
            // A refreshNotice() between stopSelf and here re-posts the notice as a plain one (found on API 33): remove it.
            try { getSystemService(NotificationManager.class).cancel(NOTIFICATION_ID); } catch (Throwable ignored) { }
        }
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
