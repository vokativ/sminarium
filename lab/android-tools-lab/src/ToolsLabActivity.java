package com.vokativ.phoneagent.toolslab;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.Base64;
import android.widget.ScrollView;
import android.widget.TextView;
import com.vokativ.phoneagent.lab.HarnessEnv;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * Tools lab: runs command-line tools packaged in this APK inside the app's own UID and SELinux domain,
 * the same context a harness has. Lab only; started over adb (the activity and the service require DUMP).
 *
 * Extras: action=selftest [groups=base,python,documents,media] | action=exec cmd=<base64 bash script>
 * Results: files/runs/<id>/output.log and status.json; files/runs/latest holds the newest id.
 *
 * Start with `am start` (the activity comes to the front) or with
 * `am start-foreground-service -n com.vokativ.phoneagent.toolslab/.ToolsLabActivity\$RunService` (no UI). Android freezes
 * the processes of a cached app, so a run started from the activity stalls once another app comes to the front; the
 * foreground service keeps it running.
 */
public final class ToolsLabActivity extends Activity {
    private static final Object LOCK = new Object();
    private static boolean busy;
    private TextView view;

    interface Display { void show(String text); }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        view = new TextView(this);
        view.setTextIsSelectable(true);
        view.setPadding(24, 24, 24, 24);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(view);
        setContentView(scroll);
        show("Tools lab ready.");
        if (saved == null) handle(getIntent());
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        handle(intent);
    }

    private void show(final String text) { runOnUiThread(new Runnable() { @Override public void run() { view.setText(text); } }); }

    private void handle(Intent intent) {
        start(this, intent, new Display() { @Override public void show(String text) { ToolsLabActivity.this.show(text); } }, null);
    }

    /** Runs the intent's action on a background thread, then done (if any). Returns false if nothing was started. */
    static boolean start(Context context, Intent intent, Display display, final Runnable done) {
        final String action = intent == null ? null : intent.getStringExtra("action");
        if (action == null) return false;
        final String groups = intent.getStringExtra("groups"), cmd = intent.getStringExtra("cmd");
        final String timeout = intent.getStringExtra("timeout");
        final Run run = new Run(context, display);
        synchronized (LOCK) {
            if (busy) { display.show("Busy"); return false; }
            busy = true;
        }
        new Thread(new Runnable() { @Override public void run() {
            try {
                String script;
                if ("vmprobe".equals(action)) { run.vmProbe(); return; }
                if ("selftest".equals(action)) script = "exec bash \"$LAB_ASSETS/selftest.sh\" " + (groups == null ? "base python documents media" : groups.replace(',', ' '));
                else if ("exec".equals(action) && cmd != null) script = new String(Base64.decode(cmd, Base64.DEFAULT), StandardCharsets.UTF_8);
                else throw new IOException("Unknown action");
                run.execute(action, script, timeout == null ? 1800 : Integer.parseInt(timeout));
            } catch (Exception error) {
                run.show("Error: " + error);
            } finally {
                synchronized (LOCK) { busy = false; }
                if (done != null) done.run();
            }
        } }, "tools-run").start();
        return true;
    }

    /** The same actions without UI, as a foreground service, which Android does not freeze while another app is in front. */
    public static final class RunService extends Service {
        // Main thread only. A start rejected while this service's run is active must not stop the service: it stops
        // when its last run finishes, with the newest start id, so a start accepted meanwhile is not cut short.
        private final Handler main = new Handler(Looper.getMainLooper());
        private int active, latestId;

        @Override public int onStartCommand(Intent intent, int flags, int id) {
            NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            manager.createNotificationChannel(new NotificationChannel("runs", "Tools lab runs", NotificationManager.IMPORTANCE_LOW));
            Notification notification = new Notification.Builder(this, "runs").setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("Tools lab run").build();
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            latestId = id;
            Display none = new Display() { @Override public void show(String text) { } };
            Runnable done = new Runnable() { @Override public void run() { main.post(new Runnable() { @Override public void run() {
                if (--active == 0) stopSelf(latestId);
            } }); } };
            if (start(this, intent, none, done)) active++;
            else if (active == 0) stopSelf(id);
            return START_NOT_STICKY;
        }

        @Override public IBinder onBind(Intent intent) { return null; }
    }

    /** One run: the activity's or the service's Context, plus where status text goes. */
    static final class Run extends ContextWrapper {
        private final Display display;

        Run(Context base, Display display) { super(base); this.display = display; }

        void show(String text) { display.show(text); }

        /** The Linux VM mode checks from docs/LINUX_VM_MODE.md, using only public APIs; result in files/vmprobe.json. */
        void vmProbe() throws Exception {
            JSONObject out = new JSONObject();
            out.put("manufacturer", android.os.Build.MANUFACTURER).put("brand", android.os.Build.BRAND)
                .put("model", android.os.Build.MODEL).put("device", android.os.Build.DEVICE)
                .put("sdk", android.os.Build.VERSION.SDK_INT).put("release", android.os.Build.VERSION.RELEASE)
                .put("security_patch", android.os.Build.VERSION.SECURITY_PATCH);
            android.content.pm.PackageManager pm = getPackageManager();
            out.put("feature_virtualization_framework", pm.hasSystemFeature("android.software.virtualization_framework"));
            for (String prop : new String[] {"ro.boot.hypervisor.vm.supported", "ro.boot.hypervisor.protected_vm.supported", "ro.boot.hypervisor.version"}) {
                Process p = new ProcessBuilder("/system/bin/getprop", prop).redirectErrorStream(true).start();
                String value = new String(readAll(p.getInputStream(), 65536), StandardCharsets.UTF_8).trim();
                p.waitFor();
                out.put(prop, value);
            }
            String terminal = "com.android.virtualization.terminal";
            try {
                android.content.pm.PackageInfo info = pm.getPackageInfo(terminal, android.content.pm.PackageManager.MATCH_DISABLED_COMPONENTS);
                out.put("terminal_installed", true).put("terminal_enabled", info.applicationInfo.enabled)
                    .put("terminal_version", String.valueOf(info.versionName));
            } catch (android.content.pm.PackageManager.NameNotFoundException e) {
                out.put("terminal_installed", false);
            }
            android.app.ActivityManager.MemoryInfo memory = new android.app.ActivityManager.MemoryInfo();
            ((android.app.ActivityManager) getSystemService(ACTIVITY_SERVICE)).getMemoryInfo(memory);
            android.os.StatFs data = new android.os.StatFs(android.os.Environment.getDataDirectory().getPath());
            out.put("ram_bytes", memory.totalMem).put("data_bytes", data.getTotalBytes());
            boolean capable = out.getBoolean("feature_virtualization_framework") && "1".equals(out.getString("ro.boot.hypervisor.vm.supported"))
                && out.getBoolean("terminal_installed") && memory.totalMem >= 4_000_000_000L && data.getTotalBytes() >= 16_000_000_000L;
            out.put("linux_mode_possible", capable).put("linux_mode_ready", capable && out.optBoolean("terminal_enabled"));
            write(new File(getFilesDir(), "vmprobe.json"), out.toString(2).getBytes(StandardCharsets.UTF_8));
            show(out.toString(2));
        }

        void execute(String action, String script, int timeoutSeconds) throws Exception {
            SimpleDateFormat format = new SimpleDateFormat("yyyyMMdd'T'HHmmss'Z'", Locale.ROOT);
            format.setTimeZone(TimeZone.getTimeZone("UTC"));
            String id = format.format(new Date()) + "-" + action;
            File runs = directory(new File(getFilesDir(), "runs")), dir = directory(new File(runs, id));
            write(new File(runs, "latest"), id.getBytes(StandardCharsets.UTF_8));
            JSONObject status = new JSONObject().put("id", id).put("state", "preparing");
            write(new File(dir, "status.json"), status.toString(2).getBytes(StandardCharsets.UTF_8));
            show("Run " + id + ": preparing");
            long started = System.nanoTime();
            // The packaged toolset and the tool environment shared with the auth lab (lab/android-lab-common).
            HarnessEnv tools = HarnessEnv.prepare(this, "native-map.json", "tree.zip");
            File usr = tools.usr;
            status.put("prepare_ms", (System.nanoTime() - started) / 1_000_000);
            File home = directory(new File(getFilesDir(), "home")), tmp = directory(new File(getFilesDir(), "tmp"));
            File work = directory(new File(dir, "work")), assets = directory(new File(getFilesDir(), "lab-assets"));
            write(new File(assets, "selftest.sh"), readAsset("selftest.sh"));
            ProcessBuilder builder = new ProcessBuilder(new File(usr, "bin/bash").getAbsolutePath(), "-c", script)
                .directory(work).redirectErrorStream(true).redirectOutput(new File(dir, "output.log"));
            Map<String, String> env = builder.environment();
            env.clear();
            env.putAll(tools.toolEnv(home, tmp));
            env.put("TERM", "dumb"); env.put("USR", usr.getAbsolutePath()); env.put("LAB_ASSETS", assets.getAbsolutePath());
            env.put("LAB_NATIVE_DIR", tools.nativeDir.getAbsolutePath()); env.put("LAB_WORK", work.getAbsolutePath());
            status.put("state", "running");
            write(new File(dir, "status.json"), status.toString(2).getBytes(StandardCharsets.UTF_8));
            show("Run " + id + ": running");
            Process process = builder.start();
            process.getOutputStream().close();
            boolean finished = process.waitFor(timeoutSeconds, TimeUnit.SECONDS);
            if (!finished) {
                process.destroy();
                if (!process.waitFor(5, TimeUnit.SECONDS)) { process.destroyForcibly(); process.waitFor(5, TimeUnit.SECONDS); }
            }
            // Nothing the run started may outlive it (as in the auth lab): the next run starts only after this sweep.
            List<Integer> survivors = new ArrayList<>();
            status.put("leftover_processes_stopped", ProcessSupervisor.stopAppProcesses(survivors)).put("survivors", survivors.size());
            status.put("state", "exited").put("timed_out", !finished).put("exit_code", finished ? process.exitValue() : -1)
                .put("seconds", (System.nanoTime() - started) / 1_000_000_000.0);
            write(new File(dir, "status.json"), status.toString(2).getBytes(StandardCharsets.UTF_8));
            show("Run " + id + ": exit " + status.opt("exit_code"));
        }

        private byte[] readAsset(String name) throws IOException { return com.vokativ.phoneagent.lab.LabFiles.readAsset(this, name); }
    }
}
