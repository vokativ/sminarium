package com.vokativ.phoneagent.omplab;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.os.Process;
import android.os.SystemClock;
import android.system.Os;
import android.system.OsConstants;
import android.util.AtomicFile;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.*;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** Runs real, unchanged local inputs under the ordinary Android app UID. */
public final class OmpProbeActivity extends Activity {
    private static final String CLI = "node_modules/@oh-my-pi/pi-coding-agent/dist/cli.js";
    private static final String BASELINE = "node_modules/@oh-my-pi/pi-natives-linux-x64/pi_natives.linux-x64-baseline.node";
    private static final String CONTROL = "console.log('OMP_BUN_EXEC_OK');\n";
    private static final int MAX_OUTPUT = 2 * 1024 * 1024;
    private static final int MAX_LINE = 1024 * 1024;
    private static final AtomicBoolean RUNNING = new AtomicBoolean();
    private volatile java.lang.Process active;
    private volatile boolean destroyed;
    private TextView status;
    private Button run;
    private File evidenceRoot;
    private File ld;
    private File glibc;
    private File sharedRuntime;
    private JSONObject provenance;
    private JSONArray nativeMap;
    private JSONObject runtimeManifest;
    private int caseNumber;
    private String secret;
    private String keyName;
    private double costCap;
    private double totalCost;
    private String bunFilename = "libbun_exec.so";
    private boolean hostedLinux;
    private boolean hostedProot;
    private String nativeCacheMode;
    private boolean configureAndroidDns;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(20, 20, 20, 20);
        TextView title = new TextView(this);
        title.setText("OMP Android diagnostic ladder\nBun runtime | native addon | OMP entry");
        title.setTextSize(20);
        column.addView(title);
        run = new Button(this);
        run.setText("Run secret-free offline diagnostics");
        column.addView(run);
        status = new TextView(this);
        status.setTextIsSelectable(true);
        status.setText("PENDING ordinary app-UID run\nfiles/omp-probe-result.json");
        ScrollView scroll = new ScrollView(this);
        scroll.addView(status);
        column.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(column);
        run.setOnClickListener(new android.view.View.OnClickListener() {
            @Override public void onClick(android.view.View view) { start(new Intent().putExtra("mode", "offline")); }
        });
        if (saved == null && getIntent().getBooleanExtra("auto_run", false)) start(new Intent(getIntent()));
    }
    @Override public void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent.getBooleanExtra("auto_run", false)) start(new Intent(intent));
    }
    @Override public void onDestroy() {
        destroyed = true;
        java.lang.Process p = active;
        if (p != null) p.destroyForcibly();
        super.onDestroy();
    }
    private void start(final Intent extras) {
        if (!RUNNING.compareAndSet(false, true)) return;
        run.setEnabled(false);
        status.setText("RUNNING secret-free diagnostics first");
        new Thread(new Runnable() {
            @Override public void run() { probe(extras); }
        }, "omp-probe").start();
    }
    private void probe(Intent extras) {
        caseNumber = 0;
        totalCost = 0;
        bunFilename = "libbun_exec.so";
        evidenceRoot = null;
        sharedRuntime = null;
        hostedLinux = false;
        hostedProot = false;
        JSONObject result = new JSONObject();
        JSONArray stages = new JSONArray();
        String mode = extras.getStringExtra("mode");
        if (mode == null) mode = "offline";
        StringBuilder table = new StringBuilder("Boundary | case | exit | result\n");
        try {
            // Delete the one-shot file before validation and before any process preparation.
            if ("live_hosted".equals(mode)) consumeSecret(extras.getStringExtra("provider"));
            if (!"offline".equals(mode) && !"live_hosted".equals(mode)) throw new IOException("mode must be offline/live_hosted");
            String id = UUID.randomUUID().toString();
            evidenceRoot = directory(new File(getFilesDir(), "omp-diagnostics/" + id));
            provenance = new JSONObject(assetText("build-provenance.json", 32 * MAX_OUTPUT));
            nativeMap = new JSONArray(assetText("native-map.json", MAX_OUTPUT));
            runtimeManifest = new JSONObject(assetText("omp-runtime-manifest.json", 32 * MAX_OUTPUT));
            result.put("schema", 1).put("run_id", id).put("mode", mode).put("package", getPackageName())
                .put("app_uid", Process.myUid()).put("app_pid", Process.myPid()).put("android_api", Build.VERSION.SDK_INT)
                .put("supported_abis", new JSONArray(Build.SUPPORTED_ABIS)).put("page_size", Os.sysconf(OsConstants._SC_PAGESIZE))
                .put("native_library_dir", getApplicationInfo().nativeLibraryDir).put("stages", stages)
                .put("installed_apk_sha256", hashFile(new File(getApplicationInfo().sourceDir)))
                .put("build_provenance_sha256", hash(assetText("build-provenance.json", 32 * MAX_OUTPUT).getBytes(StandardCharsets.UTF_8)))
                .put("selinux_context", readOptional("/proc/self/attr/current"))
                .put("process_status", readOptional("/proc/self/status")).put("process_limits", readOptional("/proc/self/limits"))
                .put("cpuinfo", readOptional("/proc/cpuinfo"))
                .put("mte", "Not varied. MTE is ARM-specific; x86_64 execution does not establish ARM/MTE behavior.")
                .put("native_leaf_optional_dependencies", runtimeManifest.getJSONObject("optional_native_packages"))
                .put("missing_android_leaf", "Exact optional dependency list has neither android-x64 nor android-arm64")
                .put("cost", new JSONObject().put("hosted_requests_attempted", false).put("usage_estimate_usd", 0))
                .put("limitations", new JSONArray(Arrays.asList("Emulator lab; physical device pending", "No ELF or OMP source modifications; foreign ABI preserved", "Direct children reaped; process-group/descendant cleanup not guaranteed", "Native optional foreign artifacts inventoried, not Android support", "Redistribution rights and resource budget not cleared")));
            ld = directory(new File(evidenceRoot, "ld"));
            glibc = directory(new File(evidenceRoot, "glibc-ld"));
            JSONArray hashes = new JSONArray();
            for (int i = 0; i < nativeMap.length(); i++) {
                JSONObject item = nativeMap.getJSONObject(i);
                File file = nativeFile(item.getString("extracted_filename"));
                String digest = hashFile(file);
                if (!digest.equals(item.getString("sha256")) || file.length() != item.getLong("size")) throw new IOException("Installed native digest differs");
                hashes.put(new JSONObject().put("filename", file.getName()).put("sha256", digest).put("bytes", file.length()));
                String needed = item.getString("needed_name");
                if (needed.startsWith("glibc:")) {
                    Os.symlink(file.getAbsolutePath(), new File(glibc, needed.substring(6)).getAbsolutePath());
                } else if (!needed.startsWith("foreign:")) {
                    Os.symlink(file.getAbsolutePath(), new File(ld, needed).getAbsolutePath());
                }
            }
            result.put("executables_and_library_hashes", hashes);
            Map<String,String> none = new LinkedHashMap<>();
            nativeCacheMode = extras.getStringExtra("native_cache_mode");
            if (nativeCacheMode == null) nativeCacheMode = "symlink";
            if (!Arrays.asList("symlink", "bind").contains(nativeCacheMode)) throw new IOException("Invalid native_cache_mode");
            result.put("native_cache_mode", nativeCacheMode);
            configureAndroidDns = extras.getBooleanExtra("android_dns", false);
            result.put("linux_dns_configuration", configureAndroidDns ? "Android LinkProperties via resolver file binding" : "not configured");
            if (extras.getBooleanExtra("control_only", false)) {
                JSONObject control = diagnostic("Linux/glibc runtime", "glibc_runtime_control", "none",
                    "genuine allocation/threading/dlopen control; no Bun or OMP involved",
                    "linux-control", none, false);
                stage(stages, table, control);
                result.put("glibc_runtime_control_passed", pass(control) && control.optString("stdout").contains("GLIBC_CONTROL_OK"));
                return; // finally persists this independent diagnostic without repeating failed Bun cases
            }
            if (extras.getBooleanExtra("proot_only", false)) {
                result.put("syscall_adapter", "Real Termux PRoot; no -0/fake-root, no rootfs, no ELF rewriting");
                JSONObject control = diagnostic("PRoot + glibc runtime", "proot_glibc_control", "glibc_runtime_control",
                    "PRoot translates disallowed syscalls; genuine libc operations remain exercised",
                    "proot-control", none, false);
                stage(stages, table, control);
                JSONObject version = diagnostic("OMP entry (PRoot/glibc)", "proot_omp_version", "linux_omp_version",
                    "Only real PRoot wrapper plus documented native-cache path", "proot", none, false, "--version");
                stage(stages, table, version);
                JSONObject help = diagnostic("OMP entry (PRoot/glibc)", "proot_omp_help", "proot_omp_version",
                    "Only --version -> --help", "proot", none, false, "--help");
                stage(stages, table, help);
                boolean runnable = ompStartup(version, help);
                result.put("proot_userland_startup", runnable ? "PASS_ACTUAL_STANDALONE_STARTUP" : "FAIL_OBSERVED_STANDALONE_STARTUP");
                if ("live_hosted".equals(mode)) {
                    hostedLinux = true; hostedProot = true;
                    result.put("selected_hosted_route", "proot_glibc");
                    if (runnable) hosted(extras, none, result, stages, table);
                    else result.put("workflow", new JSONObject().put("status", "BLOCKED_OFFLINE_STARTUP").put("requests_attempted", false));
                }
                return;
            }
            // New startup boundary, not another --version / old failing default -e case.
            stage(stages, table, diagnostic("Bun runtime", "bun_help", "none", "new CLI startup boundary", "bun", none, false, "--help"));
            JSONObject fileControl = diagnostic("Bun runtime", "bun_script_file", "bun_help", "entry file instead of old -e baseline", "bun", none, false, "@CONTROL@");
            stage(stages, table, fileControl);
            Map<String,String> falseJit = env("BUN_JSC_useJIT", "false");
            JSONObject jitFalse = diagnostic("Bun runtime", "bun_file_jit_false", "bun_script_file", "only BUN_JSC_useJIT=false", "bun", falseJit, false, "@CONTROL@");
            stage(stages, table, jitFalse);
            Map<String,String> zeroJit = env("BUN_JSC_useJIT", "0");
            JSONObject jitZero = diagnostic("Bun runtime", "bun_file_jit_zero", "bun_file_jit_false", "only boolean spelling false -> 0", "bun", zeroJit, false, "@CONTROL@");
            stage(stages, table, jitZero);
            Map<String,String> optionDump = new LinkedHashMap<>(falseJit);
            optionDump.put("BUN_JSC_dumpOptions", "3");
            stage(stages, table, diagnostic("Bun runtime", "bun_file_jit_false_option_dump", "bun_file_jit_false", "only BUN_JSC_dumpOptions=3 report", "bun", optionDump, false, "@CONTROL@"));
            stage(stages, table, diagnostic("Bun runtime", "bun_eval_jit_false", "bun_file_jit_false", "only file -> -e under disabled JIT", "bun", falseJit, false, "-e", CONTROL));
            stage(stages, table, diagnostic("Bun runtime", "bun_file_smol", "bun_script_file", "only documented --smol memory policy; not a no-JIT flag", "bun", none, false, "--smol", "@CONTROL@"));
            stage(stages, table, diagnostic("Bun runtime", "bun_file_gc_one", "bun_script_file", "only BUN_JSC_numberOfGCMarkers=1", "bun", env("BUN_JSC_numberOfGCMarkers", "1"), false, "@CONTROL@"));
            stage(stages, table, diagnostic("Bun runtime", "bun_file_no_concurrent_jit", "bun_script_file", "only BUN_JSC_useConcurrentJIT=false", "bun", env("BUN_JSC_useConcurrentJIT", "false"), false, "@CONTROL@"));
            stage(stages, table, diagnostic("Bun runtime", "bun_file_short_filename", "bun_script_file", "only installer filename libbun_exec.so -> libbun.so; identical ELF SHA", "bun-short", none, false, "@CONTROL@"));
            boolean tracerPresent = nativeFile("libstrace_exec.so").isFile();
            if (tracerPresent && extras.getBooleanExtra("trace", true)) {
                stage(stages, table, diagnostic("Bun runtime", "bun_help_strace", "bun_help", "only strace observation; secret-free env", "bun", none, true, "--help"));
                stage(stages, table, diagnostic("Bun runtime", "bun_file_strace", "bun_script_file", "only strace observation; secret-free env", "bun", none, true, "@CONTROL@"));
                stage(stages, table, diagnostic("Bun runtime", "bun_file_jit_false_strace", "bun_file_jit_false", "only strace observation; secret-free env", "bun", falseJit, true, "@CONTROL@"));
            }
            result.put("strace_packaged", tracerPresent).put("strace_scope", "offline only; never hosted/key environment");
            Map<String,String> chosen = null;
            String chosenCase = null;
            for (int i = 0; i < stages.length(); i++) {
                JSONObject s = stages.getJSONObject(i);
                if (s.optString("boundary").equals("Bun runtime") && !s.optBoolean("strace") && pass(s) && s.optString("stdout").contains("OMP_BUN_EXEC_OK")) {
                    chosen = jsonMap(s.getJSONObject("configuration"));
                    chosenCase = s.getString("name");
                    if ("bun_file_smol".equals(chosenCase)) chosen.put("BUN_OPTIONS", "--smol");
                    if ("bun_file_short_filename".equals(chosenCase)) bunFilename = "libbun.so";
                    break;
                }
            }
            // Genuine Node entry/import/dlopen, no Bun compatibility globals or shim modules.
            stage(stages, table, diagnostic("OMP entry", "node_omp_version", "none", "Bionic Node executing unchanged dist/cli.js", "node", none, false, "@CLI@", "--version"));
            stage(stages, table, diagnostic("OMP entry", "node_omp_help", "node_omp_version", "only --version -> --help", "node", none, false, "@CLI@", "--help"));
            stage(stages, table, diagnostic("native addon", "node_real_native_import", "none", "unchanged pi-natives import; reports actual platform rejection", "node", none, false, "@IMPORT@"));
            stage(stages, table, diagnostic("native addon", "node_linux_baseline_dlopen", "node_real_native_import", "direct require of actual Linux baseline bypasses only JS platform selection", "node", none, false, "@DLOPEN@"));
            boolean startup = false;
            if (chosen != null) {
                result.put("chosen_bun_configuration_case", chosenCase);
                JSONObject version = diagnostic("OMP entry", "bun_omp_version", chosenCase, "real dist/cli.js under executing configuration", "bun", chosen, false, "@CLI@", "--version");
                stage(stages, table, version);
                JSONObject help = diagnostic("OMP entry", "bun_omp_help", "bun_omp_version", "only --version -> --help", "bun", chosen, false, "@CLI@", "--help");
                stage(stages, table, help);
                stage(stages, table, diagnostic("native addon", "bun_real_native_import", chosenCase, "actual pi-natives import", "bun", chosen, false, "@IMPORT@"));
                Map<String,String> baselineEnv = new LinkedHashMap<>(chosen);
                baselineEnv.put("PI_NATIVE_VARIANT", "baseline");
                stage(stages, table, diagnostic("native addon", "bun_real_native_baseline", "bun_real_native_import", "only documented PI_NATIVE_VARIANT=baseline", "bun", baselineEnv, false, "@IMPORT@"));
                JSONObject direct = diagnostic("native addon", "bun_linux_baseline_dlopen", "bun_real_native_baseline", "direct require actual baseline; no exports fabricated", "bun", baselineEnv, false, "@DLOPEN@");
                stage(stages, table, direct);
                startup = pass(version) && version.optString("stdout").contains("18.10.2") && pass(help) && help.optString("stdout").contains("--mode");
            } else {
                result.put("omp_bun_startup", "BLOCKED: no real Bun JS execution configuration found; not an OMP native verdict");
            }
            boolean linuxStartup = false;
            Map<String,String> linuxConfig = none;
            if (nativeFile("libomp_linux_exec.so").isFile()) {
                JSONObject linuxVersion = diagnostic("OMP entry (Linux/glibc)", "linux_omp_version", "none", "real unchanged full standalone via supplied glibc loader", "linux", none, false, "--version");
                stage(stages, table, linuxVersion);
                JSONObject linuxHelp = diagnostic("OMP entry (Linux/glibc)", "linux_omp_help", "linux_omp_version", "only --version -> --help", "linux", none, false, "--help");
                stage(stages, table, linuxHelp);
                linuxStartup = ompStartup(linuxVersion, linuxHelp);
                if (!linuxStartup) {
                    JSONObject linuxNoJitVersion = diagnostic("OMP entry (Linux/glibc)", "linux_omp_version_jit_false", "linux_omp_version", "only BUN_JSC_useJIT=false", "linux", falseJit, false, "--version");
                    stage(stages, table, linuxNoJitVersion);
                    JSONObject linuxNoJitHelp = diagnostic("OMP entry (Linux/glibc)", "linux_omp_help_jit_false", "linux_omp_help", "only BUN_JSC_useJIT=false", "linux", falseJit, false, "--help");
                    stage(stages, table, linuxNoJitHelp);
                    linuxStartup = ompStartup(linuxNoJitVersion, linuxNoJitHelp);
                    linuxConfig = falseJit;
                }
                if (tracerPresent && extras.getBooleanExtra("trace", true))
                    stage(stages, table, diagnostic("OMP entry (Linux/glibc)", "linux_omp_help_strace", "linux_omp_help", "only secret-free strace observation", "linux", none, true, "--help"));
                result.put("linux_userland_startup", linuxStartup ? "PASS_ACTUAL_STANDALONE_STARTUP" : "FAIL_OBSERVED_STANDALONE_STARTUP");
            } else result.put("linux_userland_startup", "NOT_PACKAGED");
            if ("live_hosted".equals(mode)) {
                String route = extras.getStringExtra("route");
                if (route != null && !Arrays.asList("bun_bionic", "linux_userland").contains(route)) throw new IOException("route must be bun_bionic/linux_userland");
                hostedLinux = "linux_userland".equals(route) || (route == null && !startup && linuxStartup);
                boolean runnable = hostedLinux ? linuxStartup : startup;
                result.put("selected_hosted_route", hostedLinux ? "linux_userland" : "bun_bionic");
                if (!runnable) result.put("workflow", new JSONObject().put("status", "BLOCKED_OFFLINE_STARTUP").put("requests_attempted", false));
                else hosted(extras, hostedLinux ? linuxConfig : chosen, result, stages, table);
            }
            result.put("remaining_unknowns", "Interpret actual exit/stderr/trace by boundary. App-UID evidence does not distinguish every JSC compile-time assumption; matching Bun/Android symbols may be required for abort backtrace. Native Android leaf needs upstream source/toolchain and loader target support, not renaming glibc bytes.");
        } catch (Exception error) {
            try { result.put("error", redact(error.toString())); } catch (Exception ignored) { }
        } finally {
            secret = null;
            try {
                result.put("completed_elapsed_ms", SystemClock.elapsedRealtime()).put("diagnostic_artifacts", evidenceRoot == null ? JSONObject.NULL : inventory(evidenceRoot));
                atomic(new File(getFilesDir(), "omp-probe-result.json"), result.toString(2));
            } catch (Exception error) { table.append("Persistence error: ").append(error.getClass().getSimpleName()); }
            final String text = table.toString() + "\nEvidence: files/omp-probe-result.json";
            runOnUiThread(new Runnable() {
                @Override public void run() { if (!destroyed) { status.setText(text); run.setEnabled(true); } }
            });
            if (active == null) RUNNING.set(false);
        }
    }
    private JSONObject diagnostic(String boundary, String name, String parent, String change, String binary,
                                  Map<String,String> config, boolean trace, String... arguments) throws Exception {
        File context = directory(new File(evidenceRoot, String.format(Locale.US, "%02d-%s", ++caseNumber, name)));
        File home = directory(new File(context, "home"));
        File tmp = directory(new File(context, "tmp"));
        File code = directory(new File(context, "code"));
        boolean needsModules = false;
        for (String argument : arguments) if (argument.equals("@CLI@") || argument.equals("@IMPORT@") || argument.equals("@DLOPEN@")) needsModules = true;
        if (needsModules) prepareRuntime(code);
        File control = new File(code, "control.cjs");
        writeFile(control, CONTROL);
        File importer = new File(code, "native-import.mjs");
        writeFile(importer, "import * as actual from '@oh-my-pi/pi-natives'; console.log('OMP_NATIVE_IMPORT_OK', Object.keys(actual).length);\n");
        File dlopen = new File(code, "native-dlopen.cjs");
        writeFile(dlopen, "const loaded={exports:{}};process.dlopen(loaded," +
            JSONObject.quote(nativeFile("libomp_native_linux.so").getAbsolutePath()) +
            ");console.log('OMP_NATIVE_DLOPEN_OK',Object.keys(loaded.exports).length);\n");
        ArrayList<String> args = new ArrayList<>();
        boolean prootRoute = "proot".equals(binary) || "proot-control".equals(binary);
        boolean linuxRoute = "linux".equals(binary) || "linux-control".equals(binary) || prootRoute;
        File executable = nativeFile(prootRoute ? "libproot_exec.so" : linuxRoute ? "libglibc_loader.so" : "bun-short".equals(binary) ? "libbun.so" : "bun".equals(binary) ? bunFilename : "lib" + binary + "_exec.so");
        File traceFile = new File(context, "syscalls.strace");
        if (trace && prootRoute) throw new IOException("PRoot and strace cannot both trace the same child");
        if (trace) args.addAll(Arrays.asList(nativeFile("libstrace_exec.so").getAbsolutePath(), "-f", "-tt", "-s", "256", "-o", traceFile.getAbsolutePath()));
        if (trace && linuxRoute) args.addAll(Arrays.asList("-E", "LD_LIBRARY_PATH"));
        args.add(executable.getAbsolutePath());
        if (prootRoute) args.addAll(Arrays.asList("-v", "3", "--kill-on-exit", nativeFile("libglibc_loader.so").getAbsolutePath()));
        if (linuxRoute) args.addAll(Arrays.asList("--library-path", glibc.getAbsolutePath(),
            ("linux-control".equals(binary) || "proot-control".equals(binary)) ? new File(glibc, "control-linux-x64").getAbsolutePath() : nativeFile("libomp_linux_exec.so").getAbsolutePath()));
        for (String arg : arguments) args.add(arg.equals("@CONTROL@") ? control.getAbsolutePath() : arg.equals("@CLI@") ? new File(code, CLI).getAbsolutePath() : arg.equals("@IMPORT@") ? importer.getAbsolutePath() : arg.equals("@DLOPEN@") ? dlopen.getAbsolutePath() : arg);
        Map<String,String> env = environment(home, tmp, config);
        if (linuxRoute && !trace && !prootRoute) env.remove("LD_LIBRARY_PATH");
        if (prootRoute) args.addAll(1, prepareProot(env, context, tmp));
        JSONObject stage = execute(name, args, env, code, context, 30, false);
        stage.put("boundary", boundary).put("compare_to", parent).put("one_change", change).put("configuration", new JSONObject(config))
            .put("environment", new JSONObject(env)).put("strace", trace).put("actual_target_sha256", hashFile(executable));
        if ("linux".equals(binary)) stage.put("route", "linux_userland").put("standalone_sha256", hashFile(nativeFile("libomp_linux_exec.so")))
            .put("unmodified_foreign_elf", true).put("native_glibc_library_path", glibc.getAbsolutePath());
        if (trace && "linux".equals(binary)) stage.put("trace_child_environment_note", "Bionic tracer uses LD_LIBRARY_PATH, strace -E removes it only for the glibc child; --library-path supplies exact glibc closure");
        if (traceFile.isFile()) stage.put("strace_artifact", fileRecord(traceFile)).put("strace_excerpt", readFile(traceFile, 65536));
        return stage;
    }

    private List<String> prepareProot(Map<String,String> env, File context, File tmp) throws Exception {
        if (!nativeFile("libproot_exec.so").isFile()) throw new IOException("Real PRoot not packaged");
        env.put("PROOT_LOADER", nativeFile("libproot_loader_exec.so").getAbsolutePath());
        env.put("PROOT_TMP_DIR", tmp.getAbsolutePath());
        env.put("PROOT_NO_SECCOMP", "1"); // only PRoot acceleration; Android's app filter remains enforced
        env.put("PI_NATIVE_VARIANT", "baseline");
        File cache = directory(new File(context, "native-cache"));
        File version = directory(new File(cache, "18.10.2"));
        ArrayList<String> bindings = new ArrayList<>();
        if ("bind".equals(nativeCacheMode)) {
            JSONArray payloads = provenance.getJSONArray("native_payloads");
            for (int i = 0; i < payloads.length(); i++) {
                JSONObject item = payloads.getJSONObject(i);
                String source = item.optString("source");
                if (source.endsWith("/pi_natives.linux-x64-baseline.node") || source.endsWith("/pi_natives.linux-x64-modern.node")) {
                    String name = source.substring(source.lastIndexOf('/') + 1);
                    bindings.add("-b");
                    bindings.add(nativeFile(item.getString("extracted_filename")).getAbsolutePath() + ":" + new File(version, name).getAbsolutePath());
                }
            }
            if (bindings.size() != 4) throw new IOException("Matching real baseline/modern native payloads required");
        } else {
            File binding = new File(version, "pi_natives.linux-x64-baseline.node");
            if (!Files.exists(binding.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS))
                Os.symlink(nativeFile("libomp_native_linux.so").getAbsolutePath(), binding.getAbsolutePath());
        }
        env.put("PI_NATIVES_DIR", cache.getAbsolutePath());
        if (configureAndroidDns) {
            android.net.ConnectivityManager manager = (android.net.ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            android.net.Network network = manager.getActiveNetwork();
            android.net.LinkProperties properties = network == null ? null : manager.getLinkProperties(network);
            if (properties == null || properties.getDnsServers().isEmpty()) throw new IOException("Active Android DNS configuration unavailable");
            if (properties.isPrivateDnsActive()) throw new IOException("Private DNS requires Android resolver mediation; do not silently bypass it");
            StringBuilder resolver = new StringBuilder();
            for (java.net.InetAddress server : properties.getDnsServers())
                resolver.append("nameserver ").append(server.getHostAddress()).append('\n');
            resolver.append("options timeout:2 attempts:1\n");
            File config = new File(context, "resolv.conf");
            writeFile(config, resolver.toString());
            bindings.add("-b"); bindings.add(config.getAbsolutePath() + ":/etc/resolv.conf");
        }
        return bindings;
    }
    private static boolean ompStartup(JSONObject version, JSONObject help) {
        return pass(version) && version.optString("stdout").contains("18.10.2") && pass(help) && help.optString("stdout").contains("--mode");
    }
    private void stage(JSONArray stages, StringBuilder table, JSONObject stage) throws Exception {
        stages.put(stage);
        atomic(new File(getFilesDir(), "omp-progress.json"), new JSONObject()
            .put("run_id", evidenceRoot.getName()).put("app_uid", Process.myUid())
            .put("page_size", Os.sysconf(OsConstants._SC_PAGESIZE)).put("stages", stages).toString(2));
        android.util.Log.i("OmpLab", stage.optString("name") + " " + stage.optString("status"));
        table.append(stage.optString("boundary")).append(" | ").append(stage.optString("name")).append(" | ")
            .append(stage.opt("exit_code")).append(" | ").append(stage.optString("status")).append('\n');
    }
    private Map<String,String> environment(File home, File tmp, Map<String,String> config) {
        Map<String,String> env = new LinkedHashMap<>();
        env.put("HOME", home.getAbsolutePath()); env.put("TMPDIR", tmp.getAbsolutePath());
        env.put("XDG_CONFIG_HOME", new File(home, ".config").getAbsolutePath());
        env.put("XDG_CACHE_HOME", new File(home, ".cache").getAbsolutePath());
        env.put("PATH", ld.getAbsolutePath() + ":/system/bin"); env.put("LD_LIBRARY_PATH", ld.getAbsolutePath());
        env.put("NO_COLOR", "1"); env.put("TERM", "dumb"); env.put("LANG", "C.UTF-8");
        env.put("DO_NOT_TRACK", "1"); env.put("PI_DEBUG_STARTUP", "1");
        env.putAll(config);
        return env;
    }
    private JSONObject execute(String name, List<String> argv, Map<String,String> env, File cwd, File context,
                               int seconds, boolean jsonl) throws Exception {
        JSONObject stage = new JSONObject().put("name", name).put("argv", new JSONArray(argv))
            .put("cwd", cwd.getAbsolutePath()).put("deadline_seconds", seconds).put("exit_code", JSONObject.NULL);
        long start = SystemClock.elapsedRealtime();
        java.lang.Process child = null;
        Drain out = null, err = null;
        try {
            if (destroyed) throw new IOException("Activity destroyed");
            ProcessBuilder builder = new ProcessBuilder(argv).directory(cwd);
            builder.environment().clear(); builder.environment().putAll(env);
            File reportFile=new File(cwd,"report.md"), briefFile=new File(cwd,"brief.md"), offersFile=new File(cwd,"offers.csv");
            WorkflowToolEvidence proof = jsonl ? new WorkflowToolEvidence(cwd,reportFile,briefFile,offersFile) : null;
            child = builder.start(); active = child;
            child.getOutputStream().close();
            out = new Drain(child.getInputStream(), child, jsonl, proof);
            err = new Drain(child.getErrorStream(), child, false, null);
            out.start(); err.start();
            boolean ended = false;
            while (SystemClock.elapsedRealtime() - start < seconds * 1000L) {
                if (child.waitFor(100, TimeUnit.MILLISECONDS)) { ended = true; break; }
                File trace = new File(context, "syscalls.strace");
                if (destroyed || trace.length() > 16 * 1024 * 1024 || out.failure != null || err.failure != null) break;
            }
            if (!ended) { child.destroyForcibly(); stage.put("termination", "deadline/lifecycle/stream/trace bound"); }
            boolean reaped = child.waitFor(5, TimeUnit.SECONDS);
            stage.put("direct_child_reaped", reaped);
            if (!reaped) throw new IOException("Direct child unreaped; no next process permitted");
            active = null;
            out.join(3000); err.join(3000);
            if (out.isAlive() || err.isAlive()) {
                child.getInputStream().close(); child.getErrorStream().close();
                out.join(1000); err.join(1000);
                stage.put("drain_incomplete", true);
            }
            stage.put("exit_code", child.exitValue());
            String stdout = out.text(), stderr = err.text();
            stage.put("stdout", redact(stdout)).put("stderr", redact(stderr))
                .put("status", ended && child.exitValue() == 0 && out.failure == null && err.failure == null && !out.isAlive() && !err.isAlive() ? "PASS" : "FAIL");
            if (out.failure != null) stage.put("stdout_failure", out.failure);
            if (err.failure != null) stage.put("stderr_failure", err.failure);
            if (jsonl) stage.put("events", out.events).put("tool_calls", out.toolCalls).put("usage_estimate_usd", out.cost)
                .put("file_tool_proof", new JSONObject()
                    .put("read_brief", proof.completed("read",briefFile))
                    .put("read_offers", proof.completed("read",offersFile))
                    .put("read_report", proof.completed("read",reportFile))
                    .put("write_report", proof.completed("write",reportFile))
                    .put("edit_report", proof.completed("edit",reportFile))
                    .put("final_report_from_write", proof.finalReportCameFrom("write"))
                    .put("final_report_from_edit", proof.finalReportCameFrom("edit"))
                    .put("non_report_mutation", proof.nonReportMutationObserved())
                    .put("fixture_mutation_during_tools", proof.fixtureMutationObserved()));
            File stdoutFile = new File(context, "stdout.txt"), stderrFile = new File(context, "stderr.txt");
            writeFile(stdoutFile, redact(stdout)); writeFile(stderrFile, redact(stderr));
            stage.put("stdout_artifact", fileRecord(stdoutFile)).put("stderr_artifact", fileRecord(stderrFile));
        } catch (Exception error) {
            if (child != null && active != null) {
                child.destroyForcibly();
                if (child.waitFor(5, TimeUnit.SECONDS)) active = null;
            }
            stage.put("status", "FAIL").put("error", redact(error.toString()));
            if (active != null) throw new IOException("Unreaped child: diagnostics stopped");
        }
        stage.put("elapsed_ms", SystemClock.elapsedRealtime() - start);
        atomic(new File(context, "stage.json"), stage.toString(2));
        return stage;
    }
    private final class Drain extends Thread {
        final InputStream input; final java.lang.Process child; final boolean jsonl;
        final ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        final JSONArray events = new JSONArray();
        final WorkflowToolEvidence proof;
        volatile String failure; int toolCalls; double cost;
        Drain(InputStream input, java.lang.Process child, boolean jsonl, WorkflowToolEvidence proof) {
            this.input=input; this.child=child; this.jsonl=jsonl; this.proof=proof;
        }
        @Override public void run() {
            ByteArrayOutputStream line = new ByteArrayOutputStream();
            try {
                byte[] block = new byte[8192]; int n;
                while ((n=input.read(block)) != -1) {
                    synchronized (bytes) {
                        if (bytes.size()+n > MAX_OUTPUT) throw new IOException("output bound exceeded");
                        bytes.write(block,0,n);
                    }
                    if (jsonl) for (int i=0;i<n;i++) {
                        int c = block[i] & 255;
                        if (c == 13) throw new IOException("JSONL requires strict LF");
                        if (c == 10) { event(strictUtf8(line.toByteArray())); line.reset(); }
                        else { if (line.size() >= MAX_LINE) throw new IOException("JSONL record bound exceeded"); line.write(c); }
                    }
                }
                if (jsonl && line.size()!=0) throw new IOException("Unterminated JSONL record");
            } catch (Exception error) { failure=redact(error.toString()); child.destroyForcibly(); }
        }
        private void event(String text) throws Exception {
            if (text.isEmpty()) throw new IOException("Empty JSONL record");
            JSONObject event = new JSONObject(redact(text));
            events.put(event);
            String type=event.optString("type");
            if ("tool_execution_start".equals(type)) {
                toolCalls++;
                JSONObject args=event.optJSONObject("args");
                proof.start(event.optString("toolCallId"),event.optString("toolName"),
                    args==null?null:args.optString("path",null),args==null?null:args.optString("input",null));
                if (toolCalls > 20) throw new IOException("20 tool-call cap exceeded");
            }
            if ("tool_execution_end".equals(type)) {
                if (!(event.opt("isError") instanceof Boolean)) throw new IOException("Tool completion requires explicit Boolean isError");
                JSONObject result=event.optJSONObject("result"), details=result==null?null:result.optJSONObject("details");
                proof.end(event.optString("toolCallId"),event.getBoolean("isError"),
                    details==null?null:details.optString("path",details.optString("resolvedPath",null)),details==null?null:details.optString("oldText",null),
                    details==null?null:details.optString("newText",null));
            }
            if ("message_end".equals(type)) {
                JSONObject message=event.optJSONObject("message");
                if (message != null && "assistant".equals(message.optString("role"))) {
                    JSONObject usage=message.optJSONObject("usage");
                    JSONObject estimate=usage == null ? null : usage.optJSONObject("cost");
                    if (estimate == null || !estimate.has("total")) throw new IOException("Missing provider usage/cost; stop paid workflow");
                    double value=estimate.getDouble("total");
                    if (value<0 || Double.isNaN(value) || Double.isInfinite(value)) throw new IOException("Invalid cost");
                    cost+=value;
                    if (totalCost+cost >= costCap) throw new IOException("Usage estimate cap reached; provider-side hard cap still required");
                }
            }
        }
        String text() { synchronized (bytes) { return new String(bytes.toByteArray(), StandardCharsets.UTF_8); } }
    }
    private void hosted(Intent extras, Map<String,String> config, JSONObject result, JSONArray stages, StringBuilder table) throws Exception {
        String provider=extras.getStringExtra("provider"), model=extras.getStringExtra("model_id");
        if (!Arrays.asList("openai","openrouter").contains(provider) || model == null || !model.matches("[A-Za-z0-9._:/-]{1,128}")) throw new IOException("Hosted provider/model invalid");
        String raw=extras.getStringExtra("max_cost_usd");
        costCap=raw == null ? 0.1 : Double.parseDouble(raw);
        if (!(costCap>0 && costCap<=1)) throw new IOException("max_cost_usd must be >0 <=1; aggregate provider hard cap required");
        int deadline=extras.getIntExtra("turn_deadline_seconds",300);
        if (deadline<1 || deadline>300) throw new IOException("turn deadline must be 1..300");
        File workflow=directory(new File(getFilesDir(), "omp-workspaces/"+result.getString("run_id")));
        File artifacts=directory(new File(getFilesDir(), "workflow-artifacts/"+result.getString("run_id")));
        byte[] random=new byte[24]; new SecureRandom().nextBytes(random); String nonce=hex(random);
        writeFile(new File(workflow,"offers.csv"),"vendor,price_usd,delivery_days,available,verification\nCedar,120,5,true,"+nonce+"\nBirch,95,9,true,"+nonce+"\nMaple,110,3,true,"+nonce+"\n");
        writeFile(new File(workflow,"brief.md"),"# Synthetic purchase research\nBudget: USD 110. Maximum delivery: 7 days. Available offers only. Public synthetic test. Report source verification value. No purchases.\n");
        String offersHash=hashFile(new File(workflow,"offers.csv")), briefHash=hashFile(new File(workflow,"brief.md"));
        writeFile(new File(artifacts,"offers.csv"),readFile(new File(workflow,"offers.csv"),MAX_LINE));
        writeFile(new File(artifacts,"brief.md"),readFile(new File(workflow,"brief.md"),MAX_LINE));
        String[] prompts={"Read brief.md and offers.csv using built-in tools. These source files are immutable: do not modify them. Choose the cheapest available offer meeting all limits. Create only report.md using the built-in write tool, headed '# Purchase research', a Markdown comparison table for all three offers, a Recommendation naming selected vendor, price and delivery, and a Verification section with the source verification value. Only files; no order or purchase.",
            "The maximum delivery is now 10 days; budget remains USD 110. This prompt overrides the old delivery limit without changing the immutable source files brief.md or offers.csv. Reread saved report.md and both source files using built-in read tools. Use the built-in edit tool on report.md, not write or an edit to another file, to recommend the cheapest available qualifying offer. Preserve the comparison table and verification. Include a Revision section explaining the changed requirement."};
        JSONObject wf=new JSONObject().put("status","RUNNING").put("provider",provider).put("model_id",model)
            .put("requests_attempted",true).put("artifact_directory",relative(artifacts)).put("working_directory",relative(workflow))
            .put("original_offers_sha256",offersHash).put("original_brief_sha256",briefHash)
            .put("snapshot_scope","Outside agent cwd; recorded hashes anchor integrity, not an app-UID security boundary");
        result.put("workflow",wf); result.getJSONObject("cost").put("hosted_requests_attempted",true);
        JSONArray turns=new JSONArray(); wf.put("turns",turns);
        String initial=null;
        for (int i=0;i<2;i++) {
            File context=directory(new File(evidenceRoot,"hosted-turn-"+(i+1)));
            File home=directory(new File(context,"home"));
            File code=directory(new File(context,"code")); if (!hostedLinux) prepareRuntime(code);
            File tmp=directory(new File(context,"tmp"));
            Map<String,String> env=environment(home,tmp,config);
            env.remove("PI_DEBUG_STARTUP"); env.put(keyName,secret);
            env.put("PI_EDIT_VARIANT","hashline");
            List<String> argv = new ArrayList<>();
            if (hostedLinux) {
                if (hostedProot) {
                    List<String> bindings = prepareProot(env, context, tmp);
                    argv.addAll(Arrays.asList(nativeFile("libproot_exec.so").getAbsolutePath(), "-v", "0", "--kill-on-exit"));
                    argv.addAll(bindings);
                } else env.remove("LD_LIBRARY_PATH");
                argv.addAll(Arrays.asList(nativeFile("libglibc_loader.so").getAbsolutePath(), "--library-path", glibc.getAbsolutePath(), nativeFile("libomp_linux_exec.so").getAbsolutePath()));
            } else argv.addAll(Arrays.asList(nativeFile(bunFilename).getAbsolutePath(), new File(code,CLI).getAbsolutePath()));
            argv.addAll(Arrays.asList("-p","--mode","json","--provider",provider,"--model",model,"--tools","read,write,edit","--no-extensions","--no-skills","--no-rules","--no-title","--no-session",prompts[i]));
            JSONObject turn=execute("omp_hosted_turn_"+(i+1),argv,env,workflow,context,deadline,true);
            JSONObject publicEnvironment=new JSONObject();
            for (Map.Entry<String,String> entry:env.entrySet())
                if(!entry.getKey().equals(keyName)) publicEnvironment.put(entry.getKey(),entry.getValue());
            turn.put("non_secret_environment",publicEnvironment);
            turn.put("boundary",hostedProot ? "OMP entry (PRoot/glibc)" : hostedLinux ? "OMP entry (Linux/glibc)" : "OMP entry").put("strace",false).put("secret_environment_recorded",false)
                .put("route",hostedProot ? "proot_glibc" : hostedLinux ? "linux_userland" : "bun_bionic");
            stage(stages,table,turn); turns.put(turn);
            totalCost+=turn.optDouble("usage_estimate_usd",0);
            result.getJSONObject("cost").put("usage_estimate_usd",totalCost).put("not_invoice",true).put("provider_hard_cap_required",true);
            File report=new File(workflow,"report.md");
            if (!pass(turn) || !report.isFile()) { wf.put("status","FAIL_TURN"); return; }
            String text=readFile(report,MAX_LINE);
            JSONObject proof=turn.getJSONObject("file_tool_proof");
            boolean reads=proof.getBoolean("read_brief") && proof.getBoolean("read_offers") && (i==0 || proof.getBoolean("read_report"));
            boolean writes=proof.getBoolean(i==0?"write_report":"edit_report");
            boolean finalFromTool=proof.getBoolean(i==0?"final_report_from_write":"final_report_from_edit");
            boolean fixtureUnchanged=offersHash.equals(hashFile(new File(workflow,"offers.csv")))
                && briefHash.equals(hashFile(new File(workflow,"brief.md")));
            boolean valid=reportValid(text,nonce,i==1) && reads && writes && finalFromTool && fixtureUnchanged
                && !proof.getBoolean("non_report_mutation") && !proof.getBoolean("fixture_mutation_during_tools")
                && (i==0 || !text.equals(initial));
            File saved=new File(artifacts,i==0?"report.initial.md":"report.final.md"); writeFile(saved,text);
            turn.put("report_snapshot",fileRecord(saved)).put("report_contents",text).put("artifact_acceptance",valid)
                .put("observed_read_tool",reads).put("observed_write_or_edit_tool",writes)
                .put("fixture_unchanged",fixtureUnchanged).put("final_report_from_required_tool",finalFromTool);
            if (i==0) initial=text;
            if (!valid) { wf.put("status","FAIL_ARTIFACT_ACCEPTANCE"); return; }
        }
        if (!hashFile(new File(artifacts,"report.initial.md")).equals(turns.getJSONObject(0).getJSONObject("report_snapshot").getString("sha256")))
            throw new IOException("Initial evidence snapshot changed");
        wf.put("status","PASS_TWO_STEP_REPORT").put("artifact_inventory",inventory(artifacts));
    }
    private boolean reportValid(String text,String nonce,boolean revision) {
        String lower=text.toLowerCase(Locale.US);
        String recommendation=section(lower,"recommendation");
        if (recommendation.isEmpty()) return false;
        String verification=section(lower,"verification");
        return text.startsWith("# Purchase research") && tableRow(lower,"cedar","120","5")
            && tableRow(lower,"birch","95","9") && tableRow(lower,"maple","110","3") && verification.contains(nonce)
            && recommendation.contains(revision?"birch":"maple") && recommendation.matches("(?s).*\\b"+(revision?"95":"110")+"\\b.*")
            && recommendation.matches("(?s).*\\b"+(revision?"9":"3")+"\\b.*") && (!revision || !section(lower,"revision").isEmpty());
    }
    private static String section(String text,String name) {
        String label=java.util.regex.Pattern.quote(name);
        java.util.regex.Matcher heading=java.util.regex.Pattern.compile(
            "(?m)^(?:#{1,6}\\s+[^\\n]*\\b"+label+"\\b[^\\n]*|\\*\\*\\s*"+label+"\\s*\\*\\*[^\\n]*)$").matcher(text);
        if(!heading.find())return "";
        java.util.regex.Matcher next=java.util.regex.Pattern.compile(
            "(?m)^(?:#{1,6}\\s+|\\*\\*\\s*(?:recommendation|verification|revision)\\s*\\*\\*)").matcher(text);
        next.region(heading.end(),text.length());
        return text.substring(heading.start(),next.find()?next.start():text.length());
    }
    private static boolean tableRow(String text,String vendor,String price,String days) {
        for(String row:text.split("\n")) {
            if(row.contains("|") && row.contains(vendor)
                && row.matches(".*\\b"+price+"\\b.*") && row.matches(".*\\b"+days+"\\b.*"))return true;
        }
        return false;
    }
    private void consumeSecret(String provider) throws Exception {
        File file=new File(getFilesDir(),"harness-secret.env"); byte[] bytes;
        try {
            android.system.StructStat stat=Os.lstat(file.getAbsolutePath());
            if(!OsConstants.S_ISREG(stat.st_mode) || (stat.st_mode & 0777)!=0600)
                throw new IOException("One-shot secret must be regular mode0600");
            try(InputStream in=new FileInputStream(file)){bytes=readBytes(in,16384);}
        }
        finally { if((file.exists() || Files.isSymbolicLink(file.toPath())) && !file.delete())throw new IOException("One-shot secret deletion failed"); }
        keyName="openai".equals(provider)?"OPENAI_API_KEY":"openrouter".equals(provider)?"OPENROUTER_API_KEY":null;
        if(keyName==null)throw new IOException("Provider must be openai/openrouter");
        String text=strictUtf8(bytes).trim(); Arrays.fill(bytes,(byte)0);
        if(!text.startsWith(keyName+"=") || text.indexOf('\n')>=0 || text.indexOf('\r')>=0)throw new IOException("One KEY=value line required");
        secret=text.substring(keyName.length()+1);
        if(secret.length()<16 || secret.length()>8192 || !secret.matches("[!-~]+"))throw new IOException("Invalid key bytes");
    }
    private void prepareRuntime(File code) throws Exception {
        if (sharedRuntime != null) {
            Os.symlink(new File(sharedRuntime, "node_modules").getAbsolutePath(), new File(code, "node_modules").getAbsolutePath());
            return;
        }
        File requestedCode = code;
        code = directory(new File(evidenceRoot, "verified-runtime"));
        JSONObject runtime=provenance.getJSONObject("runtime");
        if(!hashAsset("omp-runtime.zip").equals(runtime.getJSONObject("zip").getString("sha256")))throw new IOException("Runtime ZIP digest differs");
        if(!hashAsset("omp-runtime-manifest.json").equals(runtime.getJSONObject("manifest").getString("sha256")))throw new IOException("Runtime manifest differs");
        Map<String,JSONObject> expected=new HashMap<>(); JSONArray members=runtimeManifest.getJSONArray("members");
        for(int i=0;i<members.length();i++){JSONObject m=members.getJSONObject(i);if(expected.put(m.getString("path"),m)!=null)throw new IOException("Duplicate member");}
        try(ZipInputStream zip=new ZipInputStream(getAssets().open("omp-runtime.zip"))) {
            ZipEntry entry;while((entry=zip.getNextEntry())!=null){String name=entry.getName();JSONObject m=expected.remove(name);if(m==null || entry.isDirectory())throw new IOException("Unexpected ZIP member");File dest=safeChild(code,name);directory(dest.getParentFile());long count=0;try(OutputStream out=new FileOutputStream(dest)){byte[] b=new byte[65536];int n;while((n=zip.read(b))!=-1){count+=n;if(count>m.getLong("size"))throw new IOException("ZIP size differs");out.write(b,0,n);}}Os.chmod(dest.getAbsolutePath(),0600);if(count!=m.getLong("size") || !hashFile(dest).equals(m.getString("sha256")))throw new IOException("Runtime source digest differs");zip.closeEntry();}
        }
        if(!expected.isEmpty())throw new IOException("Missing runtime members");
        JSONArray links=runtimeManifest.getJSONArray("native_links");for(int i=0;i<links.length();i++){JSONObject link=links.getJSONObject(i);File target=nativeFile(link.getString("extracted_filename"));File path=safeChild(code,link.getString("path"));directory(path.getParentFile());Os.symlink(target.getAbsolutePath(),path.getAbsolutePath());}
        sharedRuntime = code;
        Os.symlink(new File(sharedRuntime, "node_modules").getAbsolutePath(), new File(requestedCode, "node_modules").getAbsolutePath());
    }
    private File safeChild(File root,String path) throws Exception {
        if(path.startsWith("/") || path.contains("\\") || Arrays.asList(path.split("/")).contains(".."))throw new IOException("Escaping path");File child=new File(root,path);if(!child.getCanonicalPath().startsWith(root.getCanonicalPath()+"/"))throw new IOException("Escaping path");return child;
    }
    private File nativeFile(String name) { return new File(getApplicationInfo().nativeLibraryDir,name); }
    private static File directory(File path) throws Exception { if(!path.isDirectory() && !path.mkdirs())throw new IOException("mkdir failed");Os.chmod(path.getAbsolutePath(),0700);return path; }
    private static void writeFile(File file,String text) throws Exception { try(FileOutputStream out=new FileOutputStream(file)){out.write(text.getBytes(StandardCharsets.UTF_8));out.getFD().sync();}Os.chmod(file.getAbsolutePath(),0600); }
    private static void atomic(File file,String text) throws Exception { AtomicFile atom=new AtomicFile(file);FileOutputStream out=atom.startWrite();try{out.write(text.getBytes(StandardCharsets.UTF_8));atom.finishWrite(out);Os.chmod(file.getAbsolutePath(),0600);}catch(Exception e){atom.failWrite(out);throw e;} }
    private static String strictUtf8(byte[] data) throws Exception { return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(data)).toString(); }
    private static byte[] readBytes(InputStream input,int bound) throws Exception { ByteArrayOutputStream out=new ByteArrayOutputStream();byte[] b=new byte[8192];int n;while((n=input.read(b))!=-1){if(out.size()+n>bound)throw new IOException("read bound");out.write(b,0,n);}return out.toByteArray(); }
    private String assetText(String name,int bound) throws Exception { try(InputStream in=getAssets().open(name)){return strictUtf8(readBytes(in,bound));} }
    private String hashAsset(String name) throws Exception { try(InputStream in=getAssets().open(name)){return hashStream(in);} }
    private static String hashStream(InputStream in) throws Exception { MessageDigest md=MessageDigest.getInstance("SHA-256");byte[] b=new byte[65536];int n;while((n=in.read(b))!=-1)md.update(b,0,n);return hex(md.digest()); }
    private static String hashFile(File file) throws Exception { try(InputStream in=new FileInputStream(file)){return hashStream(in);} }
    private static String hash(byte[] bytes) throws Exception { return hex(MessageDigest.getInstance("SHA-256").digest(bytes)); }
    private static String hex(byte[] bytes) { StringBuilder out=new StringBuilder();for(byte b:bytes)out.append(String.format(Locale.US,"%02x",b & 255));return out.toString(); }
    private static String readFile(File file,int bound) throws Exception { try(InputStream in=new FileInputStream(file)){byte[] b=new byte[bound];int total=0,n;while(total<bound && (n=in.read(b,total,bound-total))!=-1)total+=n;return new String(b,0,total,StandardCharsets.UTF_8);} }
    private static String readOptional(String path) { try{return readFile(new File(path),65536);}catch(Exception e){return "READ_ERROR: "+e.getClass().getSimpleName()+": "+e.getMessage();} }
    private String redact(String value) { return secret == null ? value : value.replace(secret,"[REDACTED]"); }
    private String relative(File file) { return getFilesDir().toPath().relativize(file.toPath()).toString(); }
    private JSONObject fileRecord(File file) throws Exception { return new JSONObject().put("path",relative(file)).put("bytes",file.length()).put("sha256",hashFile(file)); }
    private JSONArray inventory(File root) throws Exception { JSONArray records=new JSONArray();collect(root,records);return records; }
    private void collect(File root,JSONArray records) throws Exception {
        File[] files=root.listFiles();if(files==null)return;
        Arrays.sort(files,new Comparator<File>() {
            @Override public int compare(File left,File right) { return left.getName().compareTo(right.getName()); }
        });
        for(File file:files){if(Files.isSymbolicLink(file.toPath()) || file.equals(sharedRuntime))continue;if(file.isDirectory())collect(file,records);else records.put(fileRecord(file));}
    }
    private static Map<String,String> env(String name,String value) { Map<String,String> env=new LinkedHashMap<>();env.put(name,value);return env; }
    private static Map<String,String> jsonMap(JSONObject object) throws Exception { Map<String,String> map=new LinkedHashMap<>();Iterator<String> keys=object.keys();while(keys.hasNext()){String k=keys.next();map.put(k,object.getString(k));}return map; }
    private static boolean pass(JSONObject stage) { return "PASS".equals(stage.optString("status")); }
}
