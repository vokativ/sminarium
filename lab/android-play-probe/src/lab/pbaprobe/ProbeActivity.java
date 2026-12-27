package lab.pbaprobe;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;

import com.google.android.play.core.splitcompat.SplitCompat;
import com.google.android.play.core.splitinstall.SplitInstallManager;
import com.google.android.play.core.splitinstall.SplitInstallManagerFactory;
import com.google.android.play.core.splitinstall.SplitInstallRequest;
import com.google.android.play.core.splitinstall.SplitInstallSessionState;
import com.google.android.play.core.splitinstall.SplitInstallStateUpdatedListener;
import com.google.android.play.core.splitinstall.model.SplitInstallSessionStatus;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * The Play probe (docs/PRODUCT_PACKAGING.md section 8.8). One screen, no buttons: what it does comes from the launch intent.
 *
 *   am start -n PKG/lab.pbaprobe.ProbeActivity --es checkpoint X                       read-only: where are the programs, do they run
 *   am start -n PKG/lab.pbaprobe.Driver --es step request --es modules a,b --es trial T   ONE SplitInstallRequest for the modules a and b
 *   am start -n PKG/lab.pbaprobe.Driver --es step uninstall --es modules a --es trial T    deferredUninstall, only when a is installed
 *
 * Commands are taken only through the Driver alias, which requires android.permission.DUMP (adb shell has it, apps do not), so no
 * other app can change the module state during a trial; the launcher and every other caller get a report.
 *
 * Every finding is one JSON line, logged under the tag "pbaprobe" and appended to files/probe-report.jsonl; run_probe.py reads the log.
 * Each session state change is logged, so one request for several modules shows whether Play asks once or once per module
 * (REQUIRES_USER_CONFIRMATION lines; the dialog is started from this activity, a person answers it), and a report after leaving the
 * app shows whether the download went on (getSessionStates). The probe changes nothing outside its own package.
 */
public final class ProbeActivity extends Activity implements SplitInstallStateUpdatedListener {
    static final String TAG = "pbaprobe";
    static final String LINKER = "/system/bin/linker64";
    static final int CONFIRM = 7;
    /** The activity-alias that takes commands (build.py's manifest): exported only to holders of android.permission.DUMP, i.e. adb shell. */
    static final String DRIVER = "lab.pbaprobe.Driver";
    /** One fixture program per module, lib<module>_exec.so (build.py MODULES; a name in two modules would collide in nativeLibraryDir). */
    static final String[] PROGRAMS = {"libinstalltime_exec.so", "libondemand_exec.so", "libcore_exec.so", "libagenta_exec.so",
            "libagentb_exec.so", "libagentc_exec.so", "libagentd_exec.so"};

    private SplitInstallManager manager;
    private TextView view;
    private final StringBuilder shown = new StringBuilder();
    private int confirmations;

    @Override
    protected void attachBaseContext(Context base) {
        super.attachBaseContext(base);
        SplitCompat.installActivity(this);
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        view = new TextView(this);
        view.setTextIsSelectable(true);
        view.setPadding(32, 32, 32, 32);
        setContentView(view);
        manager = SplitInstallManagerFactory.create(this);
        manager.registerListener(this);
        // A recreated activity (the system restoring it) keeps its old intent: never run a command twice, only report.
        if (state == null) handle(getIntent());
        else report("recreated");
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handle(intent);
    }

    @Override
    protected void onDestroy() {
        manager.unregisterListener(this);
        super.onDestroy();
    }

    private void handle(Intent intent) {
        String step = intent.getStringExtra("step");
        String checkpoint = intent.getStringExtra("checkpoint");
        boolean driver = intent.getComponent() != null && DRIVER.equals(intent.getComponent().getClassName());
        if (!driver || step == null || "report".equals(step)) {
            // The launcher (and any other app) only gets a read-only report; commands come through the DUMP-protected alias.
            report(checkpoint == null || checkpoint.isEmpty() ? "report" : checkpoint);
        } else if ("request".equals(step)) {
            String modules = intent.getStringExtra("modules");
            request(modules == null || modules.isEmpty() ? "ondemand" : modules, intent.getStringExtra("trial"));
        } else if ("uninstall".equals(step)) {
            String modules = intent.getStringExtra("modules");
            uninstall(java.util.Arrays.asList((modules == null || modules.isEmpty() ? "installtime" : modules).split(",")),
                    intent.getStringExtra("trial"));
        } else {
            emit(line("unknown_step").putSafe("step", step));
        }
    }

    private void uninstall(java.util.List<String> names, String trial) {
        java.util.Set<String> installed = manager.getInstalledModules();
        emit(line("uninstall").putSafe("trial", trial).putSafe("modules", new JSONArray(names)).putSafe("installed_before", new JSONArray(installed)));
        if (!installed.containsAll(names)) {
            // No baseline: a removal trial needs the module present first.
            emit(line("uninstall_skipped").putSafe("trial", trial).putSafe("reason", "not installed"));
            return;
        }
        manager.deferredUninstall(names)
                .addOnSuccessListener(ignored -> emit(line("uninstall_accepted").putSafe("trial", trial)
                        .putSafe("installed_after", new JSONArray(manager.getInstalledModules()))))
                .addOnFailureListener(error -> emit(line("uninstall_failed").putSafe("trial", trial).putSafe("error", String.valueOf(error))));
    }

    private void request(String modules, String trial) {
        SplitInstallRequest.Builder builder = SplitInstallRequest.newBuilder();
        JSONArray names = new JSONArray();
        for (String name : modules.split(",")) {
            builder.addModule(name.trim());
            names.put(name.trim());
        }
        emit(line("request").putSafe("trial", trial).putSafe("modules", names));
        manager.startInstall(builder.build())
                .addOnSuccessListener(session -> emit(line("request_accepted").putSafe("trial", trial).putSafe("session", session)))
                .addOnFailureListener(error -> emit(line("request_failed").putSafe("trial", trial).putSafe("error", String.valueOf(error))));
    }

    @Override
    public void onStateUpdate(SplitInstallSessionState state) {
        Line line = state(line("state"), state);
        if (state.status() == SplitInstallSessionStatus.REQUIRES_USER_CONFIRMATION) {
            confirmations++;
            line.putSafe("confirmation_number", confirmations);
            try {
                line.putSafe("dialog_shown", manager.startConfirmationDialogForResult(state, this, CONFIRM));
            } catch (Exception error) {
                line.putSafe("dialog_error", String.valueOf(error));
            }
        }
        emit(line);
        if (state.status() == SplitInstallSessionStatus.INSTALLED) {
            SplitCompat.installActivity(this);
            report("after_installed_" + state.sessionId());
        }
    }

    @Override
    protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (code == CONFIRM) emit(line("confirmation_result").putSafe("result_code", result));
    }

    /** Where the programs are and whether each starts, by every path that holds it and both launch methods. */
    private void report(String checkpoint) {
        ApplicationInfo info = getApplicationInfo();
        Line head = line("report").putSafe("checkpoint", checkpoint)
                .putSafe("build_id", buildId())
                .putSafe("installed_modules", new JSONArray(manager.getInstalledModules()))
                .putSafe("source_dir", info.sourceDir)
                .putSafe("split_source_dirs", info.splitSourceDirs == null ? new JSONArray() : new JSONArray(java.util.Arrays.asList(info.splitSourceDirs)))
                .putSafe("split_names", info.splitNames == null ? new JSONArray() : new JSONArray(java.util.Arrays.asList(info.splitNames)))
                .putSafe("extract_native_libs_flag", (info.flags & ApplicationInfo.FLAG_EXTRACT_NATIVE_LIBS) != 0)
                .putSafe("native_library_dir", info.nativeLibraryDir)
                .putSafe("native_library_dir_files", listing(new File(info.nativeLibraryDir)));
        List<File> found = new ArrayList<>();
        walk(getFilesDir(), 0, found);
        JSONArray app = new JSONArray();
        for (File file : found) app.put(file.getAbsolutePath() + " " + file.length());
        head.putSafe("files_dir_hits", app);
        emit(head);
        // The private split APKs (SplitCompat's emulated copies), read from inside the app: each program entry's compression.
        for (File file : found) {
            if (file.getName().endsWith(".apk")) emit(inspect(checkpoint, file));
        }
        manager.getSessionStates().addOnSuccessListener(states -> {
            for (SplitInstallSessionState state : states) emit(state(line("session").putSafe("checkpoint", checkpoint), state));
        });
        for (String program : PROGRAMS) {
            List<File> paths = new ArrayList<>();
            File inLibDir = new File(info.nativeLibraryDir, program);
            if (inLibDir.exists()) paths.add(inLibDir);
            for (File file : found) if (file.getName().equals(program)) paths.add(file);
            if (paths.isEmpty()) {
                emit(line("exec").putSafe("checkpoint", checkpoint).putSafe("program", program).putSafe("found", false));
                continue;
            }
            for (File path : paths) {
                exec(checkpoint, program, "direct", path.getAbsolutePath());
                exec(checkpoint, program, "linker64", LINKER, path.getAbsolutePath());
            }
        }
        emit(line("report_done").putSafe("checkpoint", checkpoint));
    }

    private void exec(String checkpoint, String program, String method, String... argv) {
        Line line = line("exec").putSafe("checkpoint", checkpoint).putSafe("program", program).putSafe("found", true)
                .putSafe("method", method).putSafe("argv", new JSONArray(java.util.Arrays.asList(argv)));
        Process process = null;
        try {
            process = new ProcessBuilder(argv).redirectErrorStream(true).start();
            // Drain on a thread, so a program that hangs with its output open cannot block the deadline below.
            final InputStream stream = process.getInputStream();
            final ByteArrayOutputStream out = new ByteArrayOutputStream();
            Thread reader = new Thread(() -> {
                byte[] buffer = new byte[4096];
                try {
                    for (int n; (n = stream.read(buffer)) > 0; ) {
                        synchronized (out) {
                            if (out.size() < 65536) out.write(buffer, 0, n);
                        }
                    }
                } catch (IOException ignored) {
                    // the stream closes when the process is killed
                }
            });
            reader.start();
            if (process.waitFor(10, TimeUnit.SECONDS)) {
                line.putSafe("exit", process.exitValue());
                reader.join(2000);   // read to EOF first: destroying the process closes the stream under the reader
            } else {
                line.putSafe("timeout", true);
            }
            process.destroyForcibly();
            process.waitFor(5, TimeUnit.SECONDS);
            reader.join(2000);
            synchronized (out) {
                line.putSafe("output", out.toString("UTF-8").trim());
            }
        } catch (IOException | InterruptedException error) {
            line.putSafe("error", String.valueOf(error));
            if (process != null) process.destroyForcibly();
        }
        emit(line);
    }

    /** The build id build.py writes into the base's assets (compared with provenance.json by run_probe.py). */
    private String buildId() {
        try (InputStream stream = getAssets().open("probe-build.txt")) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[256];
            for (int n; (n = stream.read(buffer)) > 0; ) out.write(buffer, 0, n);
            return out.toString("UTF-8").trim();
        } catch (IOException error) {
            return "unreadable: " + error;
        }
    }

    private static JSONArray listing(File directory) {
        JSONArray names = new JSONArray();
        File[] files = directory.listFiles();
        if (files != null) for (File file : files) names.put(file.getName() + " " + file.length());
        return names;
    }

    /** One private APK: every .so entry with its compression method and sizes (the delivered form, before any extraction). */
    private Line inspect(String checkpoint, File apk) {
        Line line = line("private_apk").putSafe("checkpoint", checkpoint).putSafe("path", apk.getAbsolutePath()).putSafe("size", apk.length());
        JSONArray entries = new JSONArray();
        try (java.util.zip.ZipFile zip = new java.util.zip.ZipFile(apk)) {
            java.util.Enumeration<? extends java.util.zip.ZipEntry> all = zip.entries();
            while (all.hasMoreElements()) {
                java.util.zip.ZipEntry entry = all.nextElement();
                if (!entry.getName().endsWith(".so")) continue;
                entries.put(entry.getName() + " " + (entry.getMethod() == java.util.zip.ZipEntry.STORED ? "stored" : "deflated")
                        + " " + entry.getCompressedSize() + "/" + entry.getSize());
            }
            line.putSafe("programs", entries);
        } catch (IOException error) {
            line.putSafe("error", String.valueOf(error));
        }
        return line;
    }

    /** Programs and split APKs under files/ (SplitCompat's copies of emulated splits live there). */
    private static void walk(File directory, int depth, List<File> found) {
        File[] files = directory.listFiles();
        if (files == null || depth > 8) return;
        for (File file : files) {
            if (file.isDirectory()) walk(file, depth + 1, found);
            else if (file.getName().endsWith("_exec.so") || file.getName().endsWith(".apk")) found.add(file);
        }
    }

    private static Line state(Line line, SplitInstallSessionState state) {
        return line.putSafe("session", state.sessionId()).putSafe("status", state.status())
                .putSafe("status_name", statusName(state.status())).putSafe("error_code", state.errorCode())
                .putSafe("modules", new JSONArray(state.moduleNames()))
                .putSafe("bytes", state.bytesDownloaded()).putSafe("total_bytes", state.totalBytesToDownload());
    }

    static String statusName(int status) {
        switch (status) {
            case SplitInstallSessionStatus.PENDING: return "PENDING";
            case SplitInstallSessionStatus.REQUIRES_USER_CONFIRMATION: return "REQUIRES_USER_CONFIRMATION";
            case SplitInstallSessionStatus.DOWNLOADING: return "DOWNLOADING";
            case SplitInstallSessionStatus.DOWNLOADED: return "DOWNLOADED";
            case SplitInstallSessionStatus.INSTALLING: return "INSTALLING";
            case SplitInstallSessionStatus.INSTALLED: return "INSTALLED";
            case SplitInstallSessionStatus.FAILED: return "FAILED";
            case SplitInstallSessionStatus.CANCELING: return "CANCELING";
            case SplitInstallSessionStatus.CANCELED: return "CANCELED";
            default: return "UNKNOWN_" + status;
        }
    }

    private Line line(String event) {
        return new Line().putSafe("event", event).putSafe("time_ms", System.currentTimeMillis());
    }

    private void emit(Line line) {
        String text = line.toString();
        Log.i(TAG, text);
        try (FileOutputStream out = new FileOutputStream(new File(getFilesDir(), "probe-report.jsonl"), true)) {
            out.write((text + "\n").getBytes(StandardCharsets.UTF_8));
        } catch (IOException error) {
            Log.w(TAG, "report file: " + error);
        }
        runOnUiThread(() -> {
            shown.append(text).append("\n\n");
            view.setText(shown);
        });
    }

    /** JSONObject whose put never throws (the keys are literals; a JSONException here is a bug, kept visible in the line). */
    static final class Line extends JSONObject {
        Line putSafe(String key, Object value) {
            try {
                put(key, value);
            } catch (JSONException error) {
                try {
                    put("put_error_" + key, String.valueOf(error));
                } catch (JSONException ignored) {
                    // a literal key cannot fail twice
                }
            }
            return this;
        }
    }
}
