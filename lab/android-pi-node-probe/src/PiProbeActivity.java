package com.vokativ.phoneagent.pilab;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.os.Process;
import android.os.SystemClock;
import android.system.Os;
import android.system.OsConstants;
import android.util.AtomicFile;
import android.util.Log;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TimeZone;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** App-UID Node/Pi launch instrument, deliberately not a product runtime. */
public final class PiProbeActivity extends Activity {
    private static final int OUTPUT_LIMIT = 65536;
    private static final int RECORD_LIMIT = 1024 * 1024;
    private static final AtomicBoolean RUNNING = new AtomicBoolean();
    private static final String CLI = "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js";
    private static final String PROMPT = "Use the read_synthetic_note tool to read the note with id synthetic-note-1. Then reply with only the verification code from that note.";
    private static final String[] COMMON = {"--no-session", "-ne", "-ns", "-np", "-nc", "--no-themes", "--no-mcp"};
    private static final String WORKFLOW_INITIAL = "This is a public synthetic file-only task; do not order or purchase anything. Use the built-in read tool to read brief.md and offers.csv. Choose the cheapest available offer meeting all limits. Use the built-in write tool to create report.md with heading '# Purchase research', a Markdown comparison table for ALL three offers (vendor, price in USD, delivery days and availability), a 'Recommendation' section naming the selected vendor, price and delivery, and a 'Verification' section containing the verification value from the source. Do not invent the verification value.";
    private static final String WORKFLOW_REVISION = "The maximum delivery is now 10 days; budget remains 110 USD. Use the built-in read tool to reread report.md, brief.md and offers.csv, then use the built-in edit tool to revise report.md to recommend the cheapest available offer under the new limit. Preserve the comparison table and source verification. Append or update a 'Revision' section explaining the changed delivery requirement. This remains a public synthetic file-only task, not a purchase.";
    private static final String[] LIMITATIONS = {
        "Emulator only; not physical-device evidence.",
        "live_local inference runs on a workstation llama.cpp server reached via adb reverse, not on-phone and not a hosted provider.",
        "RPC/tool PASS is not product readiness, Android support, Play approval or resource-budget clearance.",
        "Termux-built artifacts; transitive consumer redistribution rights are not cleared.",
        "Termux app, adb-shell/run-as execution and workstation execution do not establish normal Android app-process operation."
    };
    private static final String RUNTIME_SCRIPT =
        "const os=require('node:os'),fs=require('node:fs'),crypto=require('node:crypto');"
        + "const r={version:process.version,versions:{node:process.versions.node,v8:process.versions.v8,openssl:process.versions.openssl,icu:process.versions.icu,uv:process.versions.uv},"
        + "platform:process.platform,arch:process.arch,execPath:process.execPath,os_release:os.release(),cpu_count:os.cpus().length,totalmem:os.totalmem(),"
        + "time_zone:Intl.DateTimeFormat().resolvedOptions().timeZone,intl_check:new Intl.NumberFormat('en-US').format(12345.5),"
        + "random_uuid:crypto.randomUUID(),fetch_type:typeof fetch,proc_status:fs.readFileSync('/proc/self/status','utf8').split('\\n').filter(s=>/^(VmHWM|VmRSS):/.test(s))};"
        + "require('node:dns').lookup('127.0.0.1',(e,address,family)=>{r.dns_lookup=e?{error:e.message}:{address,family};console.log(JSON.stringify(r));if(e)process.exitCode=1;});";
    private final Object processLock = new Object();
    private volatile boolean destroyed;
    private java.lang.Process activeProcess;
    private Button button;
    private TextView status;
    private JSONObject provenance;
    private String provenanceDigest;
    private String provenanceError;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        int padding = (int) (16 * getResources().getDisplayMetrics().density);
        column.setPadding(padding, padding, padding, padding);
        TextView title = new TextView(this);
        title.setText("Pi + Termux Bionic Node Android app-process lab");
        title.setTextSize(20);
        column.addView(title);
        TextView summary = new TextView(this);
        try (InputStream in = getAssets().open("build-provenance.json")) {
            byte[] bytes = readBytes(in, 16 * RECORD_LIMIT);
            provenance = strictObject(bytes);
            provenanceDigest = hash(bytes);
        } catch (Exception e) { provenanceError = describe(e); }
        summary.setText(provenanceSummary());
        column.addView(summary);
        button = new Button(this);
        button.setText("Run offline ladder");
        column.addView(button);
        status = new TextView(this);
        status.setTextIsSelectable(true);
        status.setText("NOT RUN\nApp UID: " + Process.myUid() + "\nEvidence: files/pi-probe-result.json");
        ScrollView scroll = new ScrollView(this);
        scroll.addView(status);
        column.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(column);
        button.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) { startProbe(new Intent().putExtra("mode", "offline")); }
        });
        if (saved == null && getIntent().getBooleanExtra("auto_run", false)) startProbe(new Intent(getIntent()));
    }

    @Override public void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent.getBooleanExtra("auto_run", false)) startProbe(new Intent(intent));
    }

    private String provenanceSummary() {
        if (provenance == null) return "Build provenance BLOCKED: " + provenanceError;
        return "Declared: Termux Node 24.18.0-1 / Pi 1.1.0 / x86_64 / SDK 36\n"
            + "Build provenance SHA-256: " + provenanceDigest
            + "\nTermux-built libraries: redistribution rights NOT cleared. Emulator lab only.";
    }

    private void startProbe(final Intent extras) {
        if (!RUNNING.compareAndSet(false, true)) {
            status.append("\nRun already active or unreaped; no second child started.");
            return;
        }
        button.setEnabled(false);
        status.setText("RUNNING\n" + provenanceSummary());
        new Thread(new Runnable() {
            @Override public void run() { runProbe(extras); }
        }, "pi-lab-worker").start();
    }

    private void runProbe(Intent extras) {
        JSONObject result = new JSONObject();
        JSONArray stages = new JSONArray();
        String mode = extras.getStringExtra("mode");
        if (mode == null) mode = "offline";
        String scenario = extras.getStringExtra("scenario");
        if (scenario == null) scenario = "nonce";
        boolean workflow = "workflow".equals(scenario);
        String secret = null;
        File runtime = null;
        File ldpath = null;
        List<File> childDirectories = new ArrayList<>();
        String persistenceError = null;
        boolean passed = false;
        try {
            // One-shot key file: read and delete before any validation/preparation can fail.
            Secret consumed = "live_hosted".equals(mode) ? consumeSecret(extras.getStringExtra("provider")) : null;
            if (consumed != null) secret = consumed.value;
            result.put("schema", 1).put("package", getPackageName()).put("mode", mode).put("scenario", scenario)
                .put("run_id", UUID.randomUUID().toString()).put("started_utc", utc())
                .put("app_uid", Process.myUid()).put("app_pid", Process.myPid())
                .put("selinux_context", procText("/proc/self/attr/current", 4096).replace("\u0000", "").trim())
                .put("android_api", Build.VERSION.SDK_INT).put("android_release", Build.VERSION.RELEASE)
                .put("supported_abis", new JSONArray(Build.SUPPORTED_ABIS))
                .put("page_size", Os.sysconf(OsConstants._SC_PAGESIZE))
                .put("native_library_dir", getApplicationInfo().nativeLibraryDir)
                .put("build_provenance_sha256", provenanceDigest == null ? JSONObject.NULL : provenanceDigest)
                .put("limitations", new JSONArray(LIMITATIONS)).put("stages", stages);
            File apk = new File(getApplicationInfo().sourceDir);
            result.put("installed_apk_sha256", sha256(apk)).put("installed_apk_size", apk.length());
            if (!Arrays.asList("offline", "live_local", "live_hosted").contains(mode)) throw new IOException("Invalid mode");
            if (!Arrays.asList("nonce", "workflow").contains(scenario)) throw new IOException("Invalid scenario");
            if (workflow && "offline".equals(mode)) throw new IOException("workflow requires a live model mode");
            if (provenance == null) throw new IOException("Missing build provenance: " + provenanceError);
            int hold = extras.getIntExtra("hold_seconds", 0);
            if (hold < 0 || hold > 120) throw new IOException("hold_seconds must be 0..120");
            String model = extras.getStringExtra("model_id");
            String provider = null;
            String baseUrl = null;
            double costCap = 0.25;
            int turnSeconds = extras.getIntExtra("turn_deadline_seconds", workflow ? 300 : 600);
            String keyName = null;
            if (!"offline".equals(mode)) {
                if (model == null || !model.matches("^[A-Za-z0-9._:/-]{1,128}$")) throw new IOException("Invalid model_id");
                if (turnSeconds < 1 || turnSeconds > 1200) throw new IOException("turn_deadline_seconds must be 1..1200");
                if ("live_local".equals(mode)) {
                    provider = "lablocal";
                    baseUrl = extras.getStringExtra("base_url");
                    if (baseUrl == null || !baseUrl.matches("^http://127\\.0\\.0\\.1:[0-9]{2,5}/v1$")) throw new IOException("Invalid loopback base_url");
                } else {
                    provider = extras.getStringExtra("provider");
                    if (!Arrays.asList("openai", "anthropic", "google", "openrouter").contains(provider)) throw new IOException("Invalid hosted provider");
                    Object rawCap = extras.hasExtra("max_cost_usd") ? extras.getExtras().get("max_cost_usd") : null;
                    costCap = rawCap == null ? 0.25 : rawCap instanceof Number
                        ? ((Number) rawCap).doubleValue() : Double.parseDouble(String.valueOf(rawCap));
                    if (Double.isNaN(costCap) || costCap <= 0 || costCap > 1.0) throw new IOException("max_cost_usd must be >0 and <=1.0");
                }
            }
            File lab = ensureDirectory(new File(getFilesDir(), "pi-lab"));
            ldpath = prepareNative(lab, result);
            runtime = prepareRuntime(result);
            if (consumed != null) {
                keyName = consumed.name;
                result.put("hosted_key", new JSONObject().put("variable_name", keyName).put("length", secret.length())
                    .put("private_file_deleted_before_pi_start", true));
                result.put("max_cost_usd", costCap);
            }
            JSONObject version = execute("node_version", nodeArgs("--version"), 20, null,
                childContext(lab, ldpath, mode, childDirectories), null);
            if (isPass(version) && !version.optString("stdout").trim().equals("v24.18.0")) fail(version, "Node version differs from pinned declared version");
            recordStage(stages, version);
            JSONObject node = isPass(version) ? execute("node_runtime", nodeArgs("-e", RUNTIME_SCRIPT), 20, null,
                childContext(lab, ldpath, mode, childDirectories), null) : blocked("node_runtime", "node_version did not pass");
            if (isPass(node)) {
                try {
                    JSONObject observed = strictObject(node.getString("stdout").trim().getBytes(StandardCharsets.UTF_8));
                    node.put("observed", observed);
                    String expectedArch = "arm64-v8a".equals(provenance.getJSONObject("build").optString("abi")) ? "arm64" : "x64";
                    if (!"android".equals(observed.getString("platform")) || !expectedArch.equals(observed.getString("arch"))
                        || !"function".equals(observed.getString("fetch_type"))
                        || !"12,345.5".equals(observed.getString("intl_check"))
                        || !observed.getString("random_uuid").matches("[0-9a-f-]{36}")
                        || observed.getJSONObject("dns_lookup").has("error")) fail(node, "Runtime feature/platform check failed");
                } catch (Exception e) { fail(node, "Invalid Node runtime JSON: " + describe(e)); }
            }
            recordStage(stages, node);
            JSONObject piVersion = isPass(node) ? execute("pi_version", piArgs(runtime, "--version"), 60, null,
                childContext(lab, ldpath, "offline", childDirectories), runtime) : blocked("pi_version", "node_runtime did not pass");
            if (isPass(piVersion) && !piVersion.optString("stdout").trim().equals("1.1.0")) fail(piVersion, "Expected actual Pi stdout 1.1.0");
            recordStage(stages, piVersion);
            RpcState rpc = new RpcState(false, false, 0, null);
            rpc.holdSeconds = hold;
            JSONObject piRpc = isPass(piVersion) ? execute("pi_rpc", piRpcArgs(runtime, "--no-tools"), 90 + hold, rpc,
                childContext(lab, ldpath, mode, childDirectories), runtime) : blocked("pi_rpc", "pi_version did not pass");
            recordStage(stages, piRpc);
            passed = isPass(piRpc);
            if (!"offline".equals(mode)) {
                if (passed) {
                    ChildContext context = childContext(lab, ldpath, mode, childDirectories);
                    if ("live_local".equals(mode)) {
                        JSONObject modelConfig = new JSONObject().put("id", model).put("contextWindow", 32768)
                            .put("maxTokens", 1024).put("input", new JSONArray(new String[] {"text"})).put("reasoning", false);
                        JSONObject local = new JSONObject().put("baseUrl", baseUrl).put("api", "openai-completions")
                            .put("apiKey", "lab-local-no-key").put("models", new JSONArray().put(modelConfig));
                        writePrivate(new File(context.agent, "models.json"), new JSONObject()
                            .put("providers", new JSONObject().put("lablocal", local)).toString().getBytes(StandardCharsets.UTF_8), 0600);
                    }
                    if (keyName != null) context.environment.put(keyName, secret);
                    JSONObject turn;
                    if (workflow) {
                        File artifacts = ensureDirectory(new File(ensureDirectory(new File(getFilesDir(), "workflow-artifacts")), result.getString("run_id")));
                        String code = nonce();
                        prepareWorkflow(context.work, artifacts, code);
                        result.put("workflow_artifact_directory", "files/workflow-artifacts/" + artifacts.getName());
                        RpcState live = new RpcState(true, "live_hosted".equals(mode), costCap, code);
                        live.workflow = true;
                        live.work = context.work;
                        live.artifacts = artifacts;
                        live.secret = secret;
                        File eventFile = new File(artifacts, "rpc-events.jsonl");
                        writePrivate(eventFile, new byte[0], 0600);
                        live.eventLog = new FileOutputStream(eventFile, true);
                        turn = execute("workflow", piRpcArgs(runtime, "--provider", provider, "--model", model,
                            "--tools", "read,write,edit", "--thinking", "off"), turnSeconds, live, context, runtime);
                        result.put("workflow_initial", live.initial).put("workflow_revision", live.revision)
                            .put("workflow_status", isPass(turn) ? "PASS" : "FAIL");
                    } else {
                        String code = nonce();
                        File nonceFile = new File(context.root, "nonce.txt");
                        File toolLog = new File(context.root, "tool-calls.jsonl");
                        writePrivate(nonceFile, (code + "\n").getBytes(StandardCharsets.UTF_8), 0600);
                        context.environment.put("PI_LAB_NONCE_FILE", nonceFile.getAbsolutePath());
                        context.environment.put("PI_LAB_TOOL_LOG", toolLog.getAbsolutePath());
                        RpcState live = new RpcState(true, "live_hosted".equals(mode), costCap, code);
                        live.toolLog = toolLog;
                        turn = execute("synthetic_note_turn", piRpcArgs(runtime, "--provider", provider, "--model", model,
                            "-e", new File(runtime, "extension/synthetic-note-tool.js").getAbsolutePath(),
                            "--tools", "read_synthetic_note", "--thinking", "off"), turnSeconds, live, context, runtime);
                    }
                    turn.put("provider", provider).put("model_id", model);
                    if (baseUrl != null) turn.put("base_url", baseUrl);
                    recordStage(stages, turn);
                    passed = isPass(turn);
                } else recordStage(stages, blocked(workflow ? "workflow" : "synthetic_note_turn", "Offline ladder did not pass"));
            }
        } catch (Exception e) {
            put(result, "experiment_error", describe(e));
            passed = false;
            put(result, "stages", stages);
            List<String> required = new ArrayList<>(Arrays.asList("node_version", "node_runtime", "pi_version", "pi_rpc"));
            if ("live_local".equals(mode) || "live_hosted".equals(mode)) required.add(workflow ? "workflow" : "synthetic_note_turn");
            for (String name : required) {
                boolean recorded = false;
                for (int index = 0; index < stages.length(); index++) {
                    JSONObject stage = stages.optJSONObject(index);
                    if (stage != null && name.equals(stage.optString("name"))) recorded = true;
                }
                if (!recorded) recordStage(stages, blocked(name, "Preparation/run error prevented launch"));
            }
        } finally {
            boolean unreaped;
            synchronized (processLock) { unreaped = activeProcess != null && activeProcess.isAlive(); }
            if (unreaped) put(result, "cleanup_error", "Own child remains alive; new runs blocked");
            else for (File directory : childDirectories) {
                try { deleteTree(directory); }
                catch (Exception e) { put(result, "cleanup_error", describe(e)); }
            }
            put(result, "finished_utc", utc());
            put(result, "cancelled_by_activity_destroy", destroyed);
            if (workflow && !result.has("workflow_status")) put(result, "workflow_status", "BLOCKED");
            put(result, "overall_status", passed && !unreaped && !destroyed && !result.has("cleanup_error") ? "PASS" : "FAIL");
            try {
                if (secret != null) result = (JSONObject) redact(result, secret);
                saveResult(result);
            } catch (Exception e) { persistenceError = redactText(describe(e), secret); }
            final String rendered = "Overall: " + result.optString("overall_status") + "\n" + result.toString()
                + (persistenceError == null ? "\nSaved files/pi-probe-result.json" : "\nPersistence failed: " + persistenceError);
            RUNNING.set(unreaped);
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    if (!destroyed) { status.setText(rendered); button.setEnabled(!RUNNING.get()); }
                }
            });
            secret = null;
        }
    }

    private File prepareNative(File lab, JSONObject result) throws Exception {
        byte[] bytes;
        try (InputStream in = getAssets().open("native-map.json")) { bytes = readBytes(in, RECORD_LIMIT); }
        String mapDigest = hash(bytes);
        if (!mapDigest.equals(provenance.getJSONObject("native_map_asset").getString("sha256"))) throw new IOException("native-map asset digest mismatch");
        JSONArray map = new JSONArray(decode(bytes));
        JSONArray verification = new JSONArray();
        JSONArray links = new JSONArray();
        result.put("native_map_verification", verification).put("link_dir_mapping", links)
            .put("native_map_sha256", mapDigest);
        File ldpath = new File(lab, "ldpath");
        if (Files.exists(ldpath.toPath(), LinkOption.NOFOLLOW_LINKS)) deleteTree(ldpath);
        ensureDirectory(ldpath);
        Set<String> names = new HashSet<>();
        for (int index = 0; index < map.length(); index++) {
            JSONObject item = map.getJSONObject(index);
            String needed = item.getString("needed_name");
            String filename = item.getString("extracted_filename");
            if (!needed.matches("[A-Za-z0-9_+.-]+") || !filename.matches("lib[A-Za-z0-9_+.-]+\\.so") || !names.add(needed)) throw new IOException("Invalid native map name");
            File extracted = new File(getApplicationInfo().nativeLibraryDir, filename);
            String actual = sha256(extracted);
            boolean matches = item.getLong("size") == extracted.length() && item.getString("sha256").equals(actual);
            verification.put(new JSONObject().put("needed_name", needed).put("apk_entry", item.getString("apk_entry"))
                .put("extracted_filename", filename).put("sha256", actual).put("size", extracted.length()).put("matches", matches));
            if (!matches) throw new IOException("Installer-extracted native digest mismatch: " + filename);
            JSONObject link = new JSONObject().put("needed_name", needed).put("target", extracted.getAbsolutePath());
            links.put(link);
            try {
                Os.symlink(extracted.getAbsolutePath(), new File(ldpath, needed).getAbsolutePath());
                link.put("created", true).put("readlink", Os.readlink(new File(ldpath, needed).getAbsolutePath()));
            } catch (Exception e) { link.put("created", false).put("error", describe(e)); throw e; }
        }
        result.put("ld_library_path", ldpath.getAbsolutePath() + ":" + getApplicationInfo().nativeLibraryDir);
        return ldpath;
    }

    private File prepareRuntime(JSONObject result) throws Exception {
        long started = SystemClock.elapsedRealtime();
        JSONObject details = new JSONObject().put("reused", false);
        result.put("runtime_extraction", details);
        JSONObject expected = provenance.getJSONObject("runtime");
        String zipDigest = expected.getJSONObject("zip").getString("sha256");
        byte[] manifestBytes;
        try (InputStream in = getAssets().open("pi-runtime-manifest.json")) { manifestBytes = readBytes(in, 16 * RECORD_LIMIT); }
        if (!hash(manifestBytes).equals(expected.getJSONObject("manifest").getString("sha256"))) throw new IOException("Runtime manifest digest mismatch");
        JSONObject manifest = strictObject(manifestBytes);
        details.put("zip_sha256", zipDigest).put("manifest_sha256", hash(manifestBytes))
            .put("member_count", manifest.getJSONArray("members").length());
        File parent = ensureDirectory(new File(getFilesDir(), "pi-runtime"));
        if (!zipDigest.matches("[0-9a-f]{64}")) throw new IOException("Invalid runtime digest");
        File target = new File(parent, zipDigest);
        File marker = new File(target, ".complete");
        if (!Files.isSymbolicLink(target.toPath()) && marker.isFile() && !Files.isSymbolicLink(marker.toPath())
            && zipDigest.equals(readFile(marker, 128).trim())) {
            details.put("reused", true).put("directory", target.getAbsolutePath())
                .put("extract_ms", SystemClock.elapsedRealtime() - started);
            return target;
        }
        if (Files.exists(target.toPath(), LinkOption.NOFOLLOW_LINKS)) deleteTree(target);
        File temporary = ensureDirectory(new File(parent, ".extract-" + UUID.randomUUID()));
        try {
            MessageDigest archiveHash = MessageDigest.getInstance("SHA-256");
            long archiveSize = 0;
            try (InputStream in = getAssets().open("pi-runtime.zip")) {
                byte[] buffer = new byte[65536];
                int count;
                while ((count = in.read(buffer)) != -1) { archiveHash.update(buffer, 0, count); archiveSize += count; }
            }
            if (!zipDigest.equals(hex(archiveHash.digest())) || archiveSize != expected.getJSONObject("zip").getLong("size")) throw new IOException("Runtime ZIP digest/size mismatch");
            Map<String, JSONObject> members = new HashMap<>();
            JSONArray entries = manifest.getJSONArray("members");
            for (int index = 0; index < entries.length(); index++) {
                JSONObject item = entries.getJSONObject(index);
                String name = item.getString("path");
                safeRelative(name);
                if (members.put(name, item) != null) throw new IOException("Duplicate runtime manifest path");
            }
            Set<String> seen = new HashSet<>();
            try (ZipInputStream zip = new ZipInputStream(getAssets().open("pi-runtime.zip"))) {
                ZipEntry entry;
                byte[] buffer = new byte[65536];
                while ((entry = zip.getNextEntry()) != null) {
                    String name = entry.getName();
                    safeRelative(name);
                    if (entry.isDirectory() || !seen.add(name)) throw new IOException("Duplicate/directory runtime ZIP entry");
                    if ("pi-runtime-manifest.json".equals(name)) {
                        if (!Arrays.equals(readBytes(zip, 16 * RECORD_LIMIT), manifestBytes)) throw new IOException("Embedded runtime manifest mismatch");
                    } else {
                        JSONObject item = members.get(name);
                        if (item == null) throw new IOException("Unlisted runtime member: " + name);
                        File output = new File(temporary, name);
                        if (!output.getCanonicalPath().startsWith(temporary.getCanonicalPath() + File.separator)) throw new IOException("Escaping runtime member");
                        ensureDirectory(output.getParentFile());
                        MessageDigest memberHash = MessageDigest.getInstance("SHA-256");
                        long total = 0;
                        try (FileOutputStream out = new FileOutputStream(output)) {
                            int count;
                            while ((count = zip.read(buffer)) != -1) {
                                total += count;
                                if (total > item.getLong("size")) throw new IOException("Runtime member exceeds manifest size");
                                memberHash.update(buffer, 0, count);
                                out.write(buffer, 0, count);
                            }
                            out.getFD().sync();
                        }
                        if (total != item.getLong("size") || !hex(memberHash.digest()).equals(item.getString("sha256"))) throw new IOException("Runtime member digest mismatch: " + name);
                        Os.chmod(output.getAbsolutePath(), 0400);
                    }
                    zip.closeEntry();
                }
            }
            if (seen.size() != members.size() + 1 || !seen.contains("pi-runtime-manifest.json")) throw new IOException("Runtime ZIP incomplete");
            writePrivate(new File(temporary, "pi-runtime-manifest.json"), manifestBytes, 0400);
            writePrivate(new File(temporary, ".complete"), (zipDigest + "\n").getBytes(StandardCharsets.UTF_8), 0400);
            if (!temporary.renameTo(target)) throw new IOException("Atomic runtime directory rename failed");
            details.put("verified_members", members.size()).put("directory", target.getAbsolutePath());
        } finally {
            if (temporary.exists()) deleteTree(temporary);
            details.put("extract_ms", SystemClock.elapsedRealtime() - started);
        }
        return target;
    }
    private static void prepareWorkflow(File work, File artifacts, String code) throws Exception {
        String csv = "vendor,price_usd,delivery_days,available,verification\nCedar,120,5,true," + code
            + "\nBirch,95,9,true," + code + "\nMaple,110,3,true," + code + "\n";
        String brief = "# Synthetic purchase brief\nPublic synthetic file-only research; do not place orders.\n"
            + "Budget: 110 USD. Maximum delivery: 7 days. Only available offers qualify.\n"
            + "Choose the cheapest qualifying offer. Include the source verification value in the report.\nVerification: " + code + "\n";
        for (String name : new String[] {"offers.csv", "brief.md"}) {
            byte[] bytes = (name.equals("offers.csv") ? csv : brief).getBytes(StandardCharsets.UTF_8);
            writePrivate(new File(work, name), bytes, 0600);
            writePrivate(new File(artifacts, name), bytes, 0600);
        }
    }

    private static String markdownSection(String text, String heading) {
        java.util.regex.Matcher match = java.util.regex.Pattern.compile("(?im)^#{1,6}\\s+" + heading + "\\s*:?\\s*$").matcher(text);
        if (!match.find()) return "";
        int start = match.end();
        java.util.regex.Matcher next = java.util.regex.Pattern.compile("(?m)^#{1,6}\\s+").matcher(text);
        return text.substring(start, next.find(start) ? next.start() : text.length());
    }
    private static boolean number(String text, int value) {
        return java.util.regex.Pattern.compile("(?<![0-9.])" + value + "(?:\\.00)?(?![0-9.])").matcher(text).find();
    }
    private static boolean tableOffer(String text, String vendor, int price, int days) {
        for (String line : text.split("\\n")) if (line.contains("|") && line.contains(vendor) && number(line, price) && number(line, days)
            && java.util.regex.Pattern.compile("(?i)\\b(true|yes|available)\\b").matcher(line).find()) return true;
        return false;
    }
    private static JSONObject workflowSnapshot(File work, File artifacts, String code, boolean revision, String initialHash) throws Exception {
        String name = revision ? "report-final.md" : "report-initial.md";
        File report = new File(work, "report.md");
        JSONObject result = new JSONObject().put("source_path", report.getAbsolutePath())
            .put("filename", JSONObject.NULL).put("exists", false).put("content_accepted", false);
        if (Files.isSymbolicLink(report.toPath()) || !report.isFile()) return result.put("error", "report.md missing or not regular");
        File saved = new File(artifacts, name);
        Files.copy(report.toPath(), saved.toPath());
        Os.chmod(saved.getAbsolutePath(), 0600);
        String digest = sha256(saved);
        result.put("exists", true).put("filename", "files/workflow-artifacts/" + artifacts.getName() + "/" + name)
            .put("bytes", saved.length()).put("sha256", digest);
        byte[] bytes;
        String text;
        try (InputStream in = new FileInputStream(saved)) { bytes = readBytes(in, RECORD_LIMIT); text = decode(bytes); }
        catch (Exception e) { return result.put("error", "Report content validation failed: " + describe(e)); }
        String recommendation = markdownSection(text, "Recommendation");
        String verification = markdownSection(text, "Verification");
        String changed = markdownSection(text, "Revision");
        boolean heading = java.util.regex.Pattern.compile("(?m)^# Purchase research\\s*$").matcher(text).find();
        boolean table = java.util.regex.Pattern.compile("(?m)^\\s*\\|?[^\\n]*---[^\\n]*\\|[^\\n]*$").matcher(text).find()
            && tableOffer(text, "Cedar", 120, 5) && tableOffer(text, "Birch", 95, 9) && tableOffer(text, "Maple", 110, 3);
        String vendor = revision ? "Birch" : "Maple";
        java.util.regex.Matcher selected = java.util.regex.Pattern.compile("\\b(Cedar|Birch|Maple)\\b").matcher(recommendation);
        boolean decision = selected.find() && vendor.equals(selected.group(1)) && number(recommendation, revision ? 95 : 110)
            && number(recommendation, revision ? 9 : 3);
        boolean nonceMatches = verification.contains(code);
        boolean revisionExplained = !revision || (!changed.isEmpty() && number(changed, 10) && changed.toLowerCase(Locale.ROOT).contains("deliver"));
        boolean different = !revision || (!initialHash.isEmpty() && !initialHash.equals(digest));
        boolean fixtureUnchanged = true;
        for (String source : new String[] {"offers.csv", "brief.md"}) {
            File current = new File(work, source);
            fixtureUnchanged &= current.isFile() && !Files.isSymbolicLink(current.toPath())
                && sha256(current).equals(sha256(new File(artifacts, source)));
        }
        return result.put("exists", true).put("filename", "files/workflow-artifacts/" + artifacts.getName() + "/" + name)
            .put("bytes", bytes.length).put("sha256", digest).put("content", text)
            .put("heading_valid", heading).put("comparison_table_valid", table).put("recommendation_valid", decision)
            .put("verification_matches_source", nonceMatches).put("revision_explained", revisionExplained)
            .put("differs_from_initial", different).put("fixture_unchanged", fixtureUnchanged)
            .put("content_accepted", heading && table && decision && nonceMatches && revisionExplained && different && fixtureUnchanged);
    }

    private static final class ChildContext {
        File root, work, agent;
        final Map<String, String> environment = new HashMap<>();
    }

    private ChildContext childContext(File lab, File ldpath, String mode, List<File> directories) throws Exception {
        ChildContext context = new ChildContext();
        context.root = ensureDirectory(new File(lab, "run-" + UUID.randomUUID()));
        directories.add(context.root);
        File home = ensureDirectory(new File(context.root, "home"));
        File temporary = ensureDirectory(new File(context.root, "tmp"));
        context.agent = ensureDirectory(new File(context.root, "agent"));
        context.work = ensureDirectory(new File(context.root, "work"));
        context.environment.put("PATH", "/system/bin");
        context.environment.put("HOME", home.getAbsolutePath());
        context.environment.put("TMPDIR", temporary.getAbsolutePath());
        context.environment.put("PI_CODING_AGENT_DIR", context.agent.getAbsolutePath());
        context.environment.put("LD_LIBRARY_PATH", ldpath.getAbsolutePath() + ":" + getApplicationInfo().nativeLibraryDir);
        context.environment.put("PI_SKIP_VERSION_CHECK", "1");
        context.environment.put("PI_TELEMETRY", "0");
        if (!"live_hosted".equals(mode)) context.environment.put("PI_OFFLINE", "1");
        // NODE_OPTIONS and all inherited workstation/Android environment are absent.
        return context;
    }

    private List<String> nodeArgs(String... arguments) {
        List<String> result = new ArrayList<>();
        result.add(new File(getApplicationInfo().nativeLibraryDir, "libnode_exec.so").getAbsolutePath());
        result.addAll(Arrays.asList(arguments));
        return result;
    }

    private List<String> piArgs(File runtime, String... arguments) {
        List<String> result = nodeArgs("--use-bundled-ca", new File(runtime, CLI).getAbsolutePath());
        result.addAll(Arrays.asList(COMMON));
        result.addAll(Arrays.asList(arguments));
        return result;
    }

    private List<String> piRpcArgs(File runtime, String... arguments) {
        List<String> result = piArgs(runtime, "--mode", "rpc");
        result.addAll(Arrays.asList(arguments));
        return result;
    }

    private JSONObject execute(String name, List<String> arguments, int seconds, RpcState rpc,
            ChildContext context, File runtime) throws Exception {
        JSONObject outcome = new JSONObject().put("name", name).put("status", "BLOCKED")
            .put("reason", "Child not started").put("deadline_seconds", seconds).put("timed_out", false)
            .put("exit_code", JSONObject.NULL).put("exit_status", "not_started")
            .put("stdout", "").put("stderr", "");
        JSONArray recorded = new JSONArray();
        for (String argument : arguments) recorded.put(relativeArgument(argument, context, runtime));
        outcome.put("argv", recorded).put("cwd", "<RUN>/work")
            .put("run_directory", "files/pi-lab/" + context.root.getName());
        long started = SystemClock.elapsedRealtime();
        java.lang.Process child = null;
        Capture stdout = null, stderr = null;
        Thread outThread = null, errThread = null;
        try {
            ProcessBuilder builder = new ProcessBuilder(arguments);
            builder.directory(context.work);
            builder.environment().clear();
            builder.environment().putAll(context.environment);
            synchronized (processLock) {
                if (destroyed) throw new IOException("Activity destroyed before launch");
                if (activeProcess != null && activeProcess.isAlive()) throw new IOException("Previous child remains alive");
                child = builder.start();
                activeProcess = child;
            }
            if (rpc != null) { rpc.started = started; rpc.input = child.getOutputStream(); }
            stdout = new Capture(child.getInputStream(), rpc);
            stderr = new Capture(child.getErrorStream(), null);
            outThread = captureThread(stdout, "pi-stdout");
            errThread = captureThread(stderr, "pi-stderr");
            boolean accepted = true;
            if (rpc == null) {
                child.getOutputStream().close();
                boolean completed = child.waitFor(seconds, TimeUnit.SECONDS);
                outcome.put("timed_out", !completed);
                if (!completed) { fail(outcome, "Child deadline exceeded"); accepted = false; }
            } else {
                if (rpc.live) rpc.send(new JSONObject().put("id", "p1").put("type", "prompt").put("message", rpc.workflow ? WORKFLOW_INITIAL : PROMPT));
                else {
                    rpc.send(new JSONObject().put("id", "s1").put("type", "get_state"));
                    rpc.send(new JSONObject().put("id", "m1").put("type", "get_available_models"));
                }
                int prompts = rpc.workflow ? 2 : 1;
                for (int phase = 1; phase <= prompts && accepted; phase++) {
                    long deadline = SystemClock.elapsedRealtime() + seconds * 1000L;
                    synchronized (rpc) {
                        while (!rpc.done() && rpc.error == null && !rpc.eof && !destroyed) {
                            long remaining = deadline - SystemClock.elapsedRealtime();
                            if (remaining <= 0) break;
                            rpc.wait(Math.min(remaining, 250));
                        }
                        if (!rpc.done() || rpc.error != null) {
                            accepted = false;
                            if (rpc.error != null) fail(outcome, rpc.error);
                            else if (destroyed) fail(outcome, "Activity destroyed");
                            else if (rpc.eof) fail(outcome, "RPC EOF before required responses/agent_settled");
                            else { outcome.put("timed_out", true); fail(outcome, "RPC deadline exceeded"); }
                        }
                        if (rpc.workflow) {
                            rpc.snapshotPhase(accepted);
                            if (accepted && phase == 1) {
                                rpc.nextPhase();
                                rpc.send(new JSONObject().put("id", "p2").put("type", "prompt").put("message", WORKFLOW_REVISION));
                            }
                        }
                    }
                }
                if (accepted && !rpc.live && rpc.holdSeconds > 0) {
                    long until = SystemClock.elapsedRealtime() + rpc.holdSeconds * 1000L;
                    outcome.put("hold_seconds", rpc.holdSeconds);
                    while (SystemClock.elapsedRealtime() < until && child.isAlive() && !destroyed && rpc.error == null) Thread.sleep(100);
                    if (!child.isAlive() || destroyed || rpc.error != null) { accepted = false; fail(outcome, "RPC did not remain alive for requested idle hold"); }
                }
                child.getOutputStream().close();
                if (!child.waitFor(10, TimeUnit.SECONDS)) {
                    accepted = false;
                    outcome.put("timed_out", true);
                    fail(outcome, "RPC stdin EOF did not exit within 10 seconds");
                }
            }
            boolean reaped = !child.isAlive() || terminateAndReap(child);
            outcome.put("process_reaped", reaped);
            if (reaped) {
                int exit = child.exitValue();
                outcome.put("exit_code", exit).put("exit_status", exitStatus(exit));
                if (accepted && exit == 0 && !destroyed) outcome.put("status", "PASS").put("reason", "Exit zero and stage acceptance satisfied");
                else if (accepted) fail(outcome, "Child exit/cancellation failure");
            } else outcome.put("status", "BLOCKED").put("reason", "Child did not reap after forced termination");
        } catch (Exception e) {
            fail(outcome, describe(e));
            if (child != null) {
                boolean reaped = terminateAndReap(child);
                outcome.put("process_reaped", reaped);
                if (reaped) outcome.put("exit_code", child.exitValue()).put("exit_status", exitStatus(child.exitValue()));
                else outcome.put("status", "BLOCKED");
            }
        } finally {
            if (outThread != null) outThread.join(2000);
            if (errThread != null) errThread.join(2000);
            if (child != null) {
                closeQuietly(child.getInputStream());
                closeQuietly(child.getErrorStream());
                closeQuietly(child.getOutputStream());
                if (outThread != null) outThread.join(500);
                if (errThread != null) errThread.join(500);
                synchronized (processLock) { if (!child.isAlive() && activeProcess == child) activeProcess = null; }
            }
            if (stdout != null) stdout.record(outcome, "stdout");
            if (stderr != null) stderr.record(outcome, "stderr");
            if ((outThread != null && outThread.isAlive()) || (errThread != null && errThread.isAlive())) fail(outcome, "Stream capture thread failed to stop");
            if ((stdout != null && stdout.error != null) || (stderr != null && stderr.error != null)) fail(outcome, "Stream capture read failure");
            if (rpc != null) {
                synchronized (rpc) {
                    try {
                        rpc.record(outcome);
                        if (rpc.error != null) fail(outcome, rpc.error);
                        if (rpc.live && !rpc.workflow) rpc.finishToolEvidence(outcome);
                        if (rpc.workflow) {
                            outcome.put("workflow_initial", rpc.initial).put("workflow_revision", rpc.revision);
                            if (!rpc.initial.optBoolean("accepted") || !rpc.revision.optBoolean("accepted")) fail(outcome, "Workflow file/tool acceptance failed");
                            JSONObject privateEvidence = rpc.secret == null ? outcome : (JSONObject) redact(outcome, rpc.secret);
                            writePrivate(new File(rpc.artifacts, "rpc-evidence.json"), privateEvidence.toString().getBytes(StandardCharsets.UTF_8), 0600);
                        }
                    } catch (Exception e) {
                        outcome.put("rpc_evidence_error", describe(e));
                        if (isPass(outcome)) fail(outcome, "Invalid RPC/tool evidence: " + describe(e));
                    }
                }
            }
            if (rpc != null) closeQuietly(rpc.eventLog);
            outcome.put("wall_ms", SystemClock.elapsedRealtime() - started);
        }
        return outcome;
    }

    private String relativeArgument(String argument, ChildContext context, File runtime) {
        if (argument.startsWith(getApplicationInfo().nativeLibraryDir + "/")) return "<NATIVE>/" + argument.substring(getApplicationInfo().nativeLibraryDir.length() + 1);
        if (runtime != null && argument.startsWith(runtime.getAbsolutePath() + "/")) return "<RUNTIME>/" + argument.substring(runtime.getAbsolutePath().length() + 1);
        if (argument.startsWith(context.root.getAbsolutePath() + "/")) return "<RUN>/" + argument.substring(context.root.getAbsolutePath().length() + 1);
        return argument;
    }

    private static final class RpcState {
        final boolean live, hosted;
        final double costCap;
        final String nonce;
        OutputStream input;
        File toolLog;
        long started;
        long firstResponseMs = -1;
        int holdSeconds;
        boolean stateResponse, modelsResponse, promptSuccess, settled, eof, aborted;
        String disposition, error, finalText = "";
        int turns;
        double completedCost, currentMessageCost;
        final JSONObject counts = new JSONObject();
        final JSONArray responses = new JSONArray();
        final JSONArray toolEvents = new JSONArray();
        final JSONArray toolCalls = new JSONArray();
        final JSONArray usages = new JSONArray();
        final Map<String, JSONObject> toolArgs = new HashMap<>();
        boolean workflow;
        File work, artifacts;
        String secret;
        OutputStream eventLog;
        long eventBytes;
        int phase = 1, phaseToolStart, phaseUsageStart, phaseCallStart, phaseTools, phaseModelCalls;
        JSONObject initial = new JSONObject(), revision = new JSONObject();
        RpcState(boolean live, boolean hosted, double cap, String nonce) {
            this.live = live; this.hosted = hosted; this.costCap = cap; this.nonce = nonce;
        }
        synchronized void send(JSONObject command) throws IOException {
            input.write((command.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            input.flush();
        }
        boolean done() { return live ? promptSuccess && settled : stateResponse && modelsResponse; }
        synchronized void reject(String reason) { if (error == null) error = reason; notifyAll(); }
        synchronized void recordJson(byte[] bytes) {
            try {
                if (workflow && eventLog != null) {
                    byte[] safe = redactText(decode(bytes), secret).getBytes(StandardCharsets.UTF_8);
                    eventBytes += safe.length + 1;
                    if (eventBytes > 16L * RECORD_LIMIT) { reject("Workflow event artifact exceeds 16 MiB"); return; }
                    eventLog.write(safe); eventLog.write(10);
                }
                if (error != null) return;
                JSONObject record = strictObject(bytes);
                String type = record.getString("type");
                counts.put(type, counts.optInt(type) + 1);
                if ("response".equals(type)) {
                    if (firstResponseMs < 0) firstResponseMs = SystemClock.elapsedRealtime() - started;
                    responses.put(record);
                    String id = record.optString("id");
                    String command = record.optString("command");
                    boolean success = record.optBoolean("success", false);
                    if ("s1".equals(id) && "get_state".equals(command)) { stateResponse = success; if (!success) reject("get_state failed"); }
                    if ("m1".equals(id) && "get_available_models".equals(command)) { modelsResponse = success; if (!success) reject("get_available_models failed"); }
                    if (("p" + phase).equals(id) && "prompt".equals(command)) {
                        promptSuccess = success;
                        JSONObject data = record.optJSONObject("data");
                        disposition = data == null ? null : data.optString("disposition");
                        if (!success) reject("Prompt response failed");
                        else if (!"started".equals(disposition)) reject("Prompt did not start a model run: " + disposition);
                    }
                }
                if ("agent_settled".equals(type)) settled = true;
                if ("turn_start".equals(type)) {
                    turns++;
                    if (hosted && !workflow && turns > 4) abort("turn_cap");
                }
                JSONObject message = record.optJSONObject("message");
                if ("message_start".equals(type) && message != null && "assistant".equals(message.optString("role"))) { currentMessageCost = 0; phaseModelCalls++; }
                if ("tool_execution_start".equals(type) || "tool_execution_end".equals(type)) {
                    String callId = record.optString("toolCallId");
                    if (workflow && "tool_execution_start".equals(type) && ++phaseTools > 20) abort("tool_cap");
                    JSONObject event = new JSONObject().put("type", type).put("toolCallId", callId)
                        .put("toolName", record.has("toolName") ? record.get("toolName") : JSONObject.NULL)
                        .put("isError", record.has("isError") ? record.get("isError") : JSONObject.NULL)
                        .put("durationMs", record.has("durationMs") ? record.get("durationMs") : JSONObject.NULL);
                    JSONObject args = record.optJSONObject("args");
                    if (args != null) toolArgs.put(callId, args);
                    Object recordedArgs = args != null ? args : toolArgs.get(callId);
                    event.put("args", recordedArgs == null ? JSONObject.NULL : recordedArgs);
                    event.put("phase", phase);
                    toolEvents.put(event);
                }
                if ("message_end".equals(type) && message != null && "assistant".equals(message.optString("role"))) {
                    JSONArray content = message.optJSONArray("content");
                    StringBuilder text = new StringBuilder();
                    if (content != null) for (int index = 0; index < content.length(); index++) {
                        JSONObject block = content.getJSONObject(index);
                        if ("text".equals(block.optString("type"))) text.append(block.optString("text"));
                        if ("toolCall".equals(block.optString("type"))) toolCalls.put(new JSONObject()
                            .put("id", block.opt("id")).put("name", block.opt("name")).put("arguments", block.opt("arguments")));
                    }
                    finalText = text.toString();
                }
                if ("message_update".equals(type) || "message_end".equals(type)) {
                    JSONObject usage = record.optJSONObject("usage");
                    if (usage == null && message != null && "assistant".equals(message.optString("role"))) usage = message.optJSONObject("usage");
                    if (usage != null) {
                        usages.put(new JSONObject().put("event_type", type).put("usage", usage));
                        JSONObject cost = usage.optJSONObject("cost");
                        if (cost != null) {
                            double value = cost.optDouble("total", 0);
                            if (Double.isNaN(value) || Double.isInfinite(value) || value < 0) reject("Invalid provider usage cost");
                            else currentMessageCost = Math.max(currentMessageCost, value);
                        }
                        if (hosted && completedCost + currentMessageCost > costCap) abort("cost_cap");
                    }
                    if ("message_end".equals(type) && message != null && "assistant".equals(message.optString("role"))) {
                        completedCost += currentMessageCost;
                        currentMessageCost = 0;
                    }
                }
                notifyAll();
            } catch (Exception e) { reject("RPC record invalid: " + describe(e)); }
        }
        void nextPhase() {
            phase = 2;
            promptSuccess = false;
            settled = false;
            phaseTools = phaseModelCalls = 0;
            phaseToolStart = toolEvents.length();
            phaseUsageStart = usages.length();
            phaseCallStart = toolCalls.length();
        }
        void snapshotPhase(boolean completed) throws Exception {
            boolean read = false, changed = false, brief = false, offers = false, report = false;
            JSONArray events = new JSONArray(), usage = new JSONArray(), calls = new JSONArray();
            for (int i = phaseToolStart; i < toolEvents.length(); i++) {
                JSONObject event = toolEvents.getJSONObject(i);
                events.put(event);
                JSONObject args = event.optJSONObject("args");
                String path = args == null ? "" : args.optString("path");
                boolean success = "tool_execution_end".equals(event.optString("type")) && !event.optBoolean("isError", true);
                if (success && "read".equals(event.optString("toolName"))) {
                    brief |= path.equals("brief.md") || path.equals("./brief.md") || path.equals(new File(work, "brief.md").getAbsolutePath());
                    offers |= path.equals("offers.csv") || path.equals("./offers.csv") || path.equals(new File(work, "offers.csv").getAbsolutePath());
                    report |= path.equals("report.md") || path.equals("./report.md") || path.equals(new File(work, "report.md").getAbsolutePath());
                }
                if (success && (phase == 1 ? "write" : "edit").equals(event.optString("toolName"))
                    && ("report.md".equals(path) || new File(work, "report.md").getAbsolutePath().equals(path) || "./report.md".equals(path))) changed = true;
            }
            read = brief && offers && (phase == 1 || report);
            for (int i = phaseUsageStart; i < usages.length(); i++) usage.put(usages.get(i));
            for (int i = phaseCallStart; i < toolCalls.length(); i++) calls.put(toolCalls.get(i));
            JSONObject snapshot = workflowSnapshot(work, artifacts, nonce, phase == 2, initial.optString("sha256"));
            snapshot.put("prompt", phase == 1 ? WORKFLOW_INITIAL : WORKFLOW_REVISION)
                .put("prompt_success", promptSuccess).put("agent_settled", settled).put("completed", completed)
                .put("model_selected_read", read).put("model_selected_write_or_edit", changed)
                .put("nonce_absent_from_prompt", !(phase == 1 ? WORKFLOW_INITIAL : WORKFLOW_REVISION).contains(nonce))
                .put("model_call_count", phaseModelCalls).put("tool_call_count", phaseTools)
                .put("usage_object_count", usage.length()).put("evidence_filename", "files/workflow-artifacts/" + artifacts.getName() + "/rpc-evidence.json")
                .put("event_artifact_filename", "files/workflow-artifacts/" + artifacts.getName() + "/rpc-events.jsonl")
                .put("tool_execution_events", events).put("assistant_tool_calls", calls).put("usage_objects", usage)
                .put("accepted", completed && snapshot.optBoolean("content_accepted") && read && changed
                    && !(phase == 1 ? WORKFLOW_INITIAL : WORKFLOW_REVISION).contains(nonce));
            if (phase == 1) initial = snapshot; else revision = snapshot;
        }
        void abort(String reason) throws Exception {
            if (!aborted) { send(new JSONObject().put("type", "abort")); aborted = true; }
            reject(reason);
        }
        void record(JSONObject outcome) throws Exception {
            outcome.put("time_to_first_response_ms", firstResponseMs < 0 ? JSONObject.NULL : firstResponseMs)
                .put("responses", responses).put("event_type_counts", counts).put("get_state_success", stateResponse)
                .put("get_available_models_success", modelsResponse).put("agent_settled", settled)
                .put("strict_jsonl_record_limit", RECORD_LIMIT);
            if (live) outcome.put("prompt_success", promptSuccess)
                .put("prompt_response_disposition", disposition == null ? JSONObject.NULL : disposition)
                .put("tool_execution_events", toolEvents).put("assistant_tool_calls", toolCalls)
                .put("final_assistant_text", utf8Prefix(finalText, 2048)).put("final_text_truncated", finalText.getBytes(StandardCharsets.UTF_8).length > 2048)
                .put("usage_objects", usages).put("turn_start_count", turns)
                .put("cumulative_cost_usd", completedCost + currentMessageCost).put("abort_sent", aborted);
        }
        void finishToolEvidence(JSONObject outcome) throws Exception {
            JSONArray records = new JSONArray();
            boolean matched = false;
            String nonceDigest = hash(nonce.getBytes(StandardCharsets.UTF_8));
            if (toolLog.isFile()) {
                byte[] bytes;
                try (InputStream in = new FileInputStream(toolLog)) { bytes = readBytes(in, RECORD_LIMIT); }
                int start = 0;
                for (int index = 0; index < bytes.length; index++) if (bytes[index] == 10) {
                    int end = index > start && bytes[index - 1] == 13 ? index - 1 : index;
                    JSONObject record = strictObject(Arrays.copyOfRange(bytes, start, end));
                    records.put(record);
                    for (int eventIndex = 0; eventIndex < toolEvents.length(); eventIndex++) {
                        JSONObject event = toolEvents.getJSONObject(eventIndex);
                        if ("tool_execution_end".equals(event.optString("type"))
                            && "read_synthetic_note".equals(event.optString("toolName")) && event.has("isError")
                            && !event.getBoolean("isError") && "read_synthetic_note".equals(record.optString("tool"))
                            && event.optString("toolCallId").equals(record.optString("tool_call_id"))
                            && record.optBoolean("known_note") && "synthetic-note-1".equals(record.optString("note_id"))
                            && nonceDigest.equals(record.optString("nonce_sha256"))) matched = true;
                    }
                    start = index + 1;
                }
                if (start != bytes.length) throw new IOException("Tool log has unterminated JSONL record");
            }
            boolean absent = !PROMPT.contains(nonce);
            boolean contains = finalText.contains(nonce);
            outcome.put("synthetic_nonce", nonce).put("synthetic_nonce_sha256", nonceDigest)
                .put("prompt", PROMPT).put("tool_log_records", records).put("model_called_tool", matched)
                .put("nonce_absent_from_prompt", absent).put("final_text_contains_nonce", contains);
            if (isPass(outcome) && (!matched || !absent || !contains || !settled || !promptSuccess)) fail(outcome, "Synthetic tool/nonce acceptance failed");
        }
    }

    private static final class Capture implements Runnable {
        final InputStream input;
        final RpcState rpc;
        final ByteArrayOutputStream retained = new ByteArrayOutputStream();
        final ByteArrayOutputStream record = new ByteArrayOutputStream();
        long total;
        boolean truncated, overflowing;
        volatile String error;
        Capture(InputStream input, RpcState rpc) { this.input = input; this.rpc = rpc; }
        @Override public void run() {
            byte[] buffer = new byte[4096];
            try {
                int count;
                while ((count = input.read(buffer)) != -1) {
                    synchronized (retained) {
                        total += count;
                        int keep = Math.min(count, OUTPUT_LIMIT - retained.size());
                        if (keep > 0) retained.write(buffer, 0, keep);
                        if (keep < count) truncated = true;
                    }
                    if (rpc != null) for (int index = 0; index < count; index++) {
                        int value = buffer[index] & 255;
                        if (value == 10) {
                            if (!overflowing) {
                                byte[] bytes = record.toByteArray();
                                if (bytes.length > 0 && bytes[bytes.length - 1] == 13) bytes = Arrays.copyOf(bytes, bytes.length - 1);
                                rpc.recordJson(bytes);
                            }
                            record.reset();
                            overflowing = false;
                        } else if (!overflowing) {
                            if (record.size() == RECORD_LIMIT) { overflowing = true; record.reset(); rpc.reject("RPC record exceeds 1 MiB"); }
                            else record.write(value);
                        }
                    }
                }
                if (rpc != null && (record.size() > 0 || overflowing)) rpc.reject("RPC EOF with unterminated JSONL record");
            } catch (IOException e) { error = describe(e); if (rpc != null) rpc.reject("RPC stream read failed"); }
            finally {
                closeQuietly(input);
                if (rpc != null) synchronized (rpc) { rpc.eof = true; rpc.notifyAll(); }
            }
        }
        void record(JSONObject outcome, String name) throws Exception {
            synchronized (retained) {
                outcome.put(name, new String(retained.toByteArray(), StandardCharsets.UTF_8))
                    .put(name + "_bytes_observed", total).put(name + "_truncated", truncated);
                if (error != null) outcome.put(name + "_read_error", error);
            }
        }
    }

    private static final class Secret {
        final String name, value;
        Secret(String name, String value) { this.name = name; this.value = value; }
    }

    private Secret consumeSecret(String provider) throws Exception {
        File file = new File(getFilesDir(), "harness-secret.env");
        byte[] bytes;
        try {
            if (Files.isSymbolicLink(file.toPath()) || !file.isFile()) throw new IOException("One-shot private hosted key file missing/not regular");
            int mode = Os.stat(file.getAbsolutePath()).st_mode & 0777;
            if (mode != 0600) throw new IOException("Hosted key file must have mode 0600");
            try (InputStream in = new FileInputStream(file)) { bytes = readBytes(in, 16384); }
        } finally {
            if (Files.exists(file.toPath(), LinkOption.NOFOLLOW_LINKS) && !file.delete()) throw new IOException("Cannot immediately delete hosted key file");
        }
        String line = decode(bytes);
        if (line.endsWith("\n")) line = line.substring(0, line.length() - 1);
        if (line.endsWith("\r")) line = line.substring(0, line.length() - 1);
        if (line.indexOf('\n') >= 0 || line.indexOf('\r') >= 0 || line.indexOf('\u0000') >= 0) throw new IOException("Hosted key file must contain one KEY=VALUE line");
        int separator = line.indexOf('=');
        if (separator < 1 || separator == line.length() - 1) throw new IOException("Hosted key file requires a nonempty value");
        String name = line.substring(0, separator);
        String expected = "openai".equals(provider) ? "OPENAI_API_KEY" : "anthropic".equals(provider) ? "ANTHROPIC_API_KEY"
            : "google".equals(provider) ? "GEMINI_API_KEY" : "OPENROUTER_API_KEY";
        if (!expected.equals(name)) throw new IOException("Hosted key variable does not match selected provider");
        return new Secret(name, line.substring(separator + 1));
    }

    private static String nonce() {
        String alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
        SecureRandom random = new SecureRandom();
        StringBuilder value = new StringBuilder("PILAB-");
        for (int index = 0; index < 12; index++) value.append(alphabet.charAt(random.nextInt(alphabet.length())));
        return value.toString();
    }

    private static void safeRelative(String name) throws IOException {
        if (name.isEmpty() || name.startsWith("/") || name.contains("\\") || name.indexOf('\u0000') >= 0) throw new IOException("Invalid runtime relative path");
        for (String part : name.split("/", -1)) if (part.isEmpty() || ".".equals(part) || "..".equals(part)) throw new IOException("Unsafe runtime path component");
    }

    private static File ensureDirectory(File directory) throws Exception {
        if (Files.isSymbolicLink(directory.toPath())) throw new IOException("Directory cannot be symlink");
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Cannot create private directory");
        Os.chmod(directory.getAbsolutePath(), 0700);
        return directory;
    }

    private static void writePrivate(File file, byte[] bytes, int mode) throws Exception {
        if (!file.createNewFile()) throw new IOException("Private file already exists");
        Os.chmod(file.getAbsolutePath(), 0600);
        try (FileOutputStream out = new FileOutputStream(file)) { out.write(bytes); out.getFD().sync(); }
        Os.chmod(file.getAbsolutePath(), mode);
    }

    private static void deleteTree(File directory) throws IOException {
        Files.walkFileTree(directory.toPath(), new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult visitFile(Path path, BasicFileAttributes attributes) throws IOException {
                Files.delete(path); return FileVisitResult.CONTINUE;
            }
            @Override public FileVisitResult postVisitDirectory(Path path, IOException error) throws IOException {
                if (error != null) throw error;
                Files.delete(path); return FileVisitResult.CONTINUE;
            }
        });
    }

    private void saveResult(JSONObject result) throws Exception {
        AtomicFile file = new AtomicFile(new File(getFilesDir(), "pi-probe-result.json"));
        FileOutputStream out = null;
        try {
            out = file.startWrite();
            Os.chmod(new File(getFilesDir(), "pi-probe-result.json.new").getAbsolutePath(), 0600);
            out.write((result.toString(2) + "\n").getBytes(StandardCharsets.UTF_8));
            file.finishWrite(out);
            Os.chmod(new File(getFilesDir(), "pi-probe-result.json").getAbsolutePath(), 0600);
        } catch (Exception e) { if (out != null) file.failWrite(out); throw e; }
    }

    private static Thread captureThread(Capture capture, String name) {
        Thread thread = new Thread(capture, name);
        thread.setDaemon(true); thread.start(); return thread;
    }

    private static boolean terminateAndReap(java.lang.Process child) throws InterruptedException {
        if (!child.isAlive()) { child.waitFor(); return true; }
        child.destroy();
        if (child.waitFor(1, TimeUnit.SECONDS)) return true;
        child.destroyForcibly();
        return child.waitFor(3, TimeUnit.SECONDS);
    }

    private static JSONObject strictObject(byte[] bytes) throws Exception {
        String text = decode(bytes);
        // org.json admits comments, single quotes and unquoted keys: reject them before parsing.
        new StrictJson(text).validate();
        JSONTokener tokener = new JSONTokener(text);
        Object value = tokener.nextValue();
        if (!(value instanceof JSONObject) || tokener.nextClean() != 0) throw new IOException("RPC record must be exactly one JSON object");
        return (JSONObject) value;
    }

    /** Small grammar validator for RFC 8259; org.json builds the object afterwards. */
    private static final class StrictJson {
        final String text;
        int index, depth;
        StrictJson(String text) { this.text = text; }
        void validate() throws IOException { white(); value(); white(); if (index != text.length()) bad(); }
        void white() { while (index < text.length() && " \t\r\n".indexOf(text.charAt(index)) >= 0) index++; }
        void bad() throws IOException { throw new IOException("Non-strict JSON syntax"); }
        boolean take(char character) { if (index < text.length() && text.charAt(index) == character) { index++; return true; } return false; }
        void value() throws IOException {
            white();
            if (++depth > 128 || index >= text.length()) bad();
            char c = text.charAt(index);
            if (c == '{') {
                index++; white();
                if (!take('}')) do { white(); string(); white(); if (!take(':')) bad(); value(); white(); if (take('}')) break; if (!take(',')) bad(); } while (true);
            } else if (c == '[') {
                index++; white();
                if (!take(']')) do { value(); white(); if (take(']')) break; if (!take(',')) bad(); } while (true);
            } else if (c == '"') string();
            else if (c == 't') literal("true");
            else if (c == 'f') literal("false");
            else if (c == 'n') literal("null");
            else number();
            depth--;
        }
        void literal(String expected) throws IOException { if (!text.startsWith(expected, index)) bad(); index += expected.length(); }
        void string() throws IOException {
            if (!take('"')) bad();
            while (index < text.length()) {
                char c = text.charAt(index++);
                if (c == '"') return;
                if (c < 32) bad();
                if (c == '\\') {
                    if (index >= text.length()) bad();
                    char escaped = text.charAt(index++);
                    if (escaped == 'u') {
                        for (int count = 0; count < 4; count++) if (index >= text.length() || Character.digit(text.charAt(index++), 16) < 0) bad();
                    } else if ("\"\\/bfnrt".indexOf(escaped) < 0) bad();
                }
            }
            bad();
        }
        void number() throws IOException {
            take('-');
            if (!take('0')) { if (index >= text.length() || text.charAt(index) < '1' || text.charAt(index) > '9') bad(); digits(); }
            if (take('.')) { int before = index; digits(); if (before == index) bad(); }
            if (take('e') || take('E')) { if (!take('+')) take('-'); int before = index; digits(); if (before == index) bad(); }
        }
        void digits() { while (index < text.length() && text.charAt(index) >= '0' && text.charAt(index) <= '9') index++; }
    }

    private static String decode(byte[] bytes) throws Exception {
        return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
            .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
    }
    private static byte[] readBytes(InputStream input, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int count;
        while ((count = input.read(buffer)) != -1) { if (out.size() + count > limit) throw new IOException("Input exceeds fixed bound"); out.write(buffer, 0, count); }
        return out.toByteArray();
    }
    private static String readFile(File file, int limit) throws Exception {
        try (InputStream in = new FileInputStream(file)) { return decode(readBytes(in, limit)); }
    }
    private static String procText(String path, int limit) {
        try { return readFile(new File(path), limit); }
        catch (Exception e) { return "unavailable: " + describe(e); }
    }
    private static String sha256(File file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream in = new FileInputStream(file)) {
            byte[] buffer = new byte[65536]; int count;
            while ((count = in.read(buffer)) != -1) digest.update(buffer, 0, count);
        }
        return hex(digest.digest());
    }
    private static String hash(byte[] bytes) throws Exception { return hex(MessageDigest.getInstance("SHA-256").digest(bytes)); }
    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder(64);
        for (byte value : bytes) { out.append(Character.forDigit((value & 255) >>> 4, 16)); out.append(Character.forDigit(value & 15, 16)); }
        return out.toString();
    }
    private static String utc() {
        SimpleDateFormat format = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US);
        format.setTimeZone(TimeZone.getTimeZone("UTC")); return format.format(new java.util.Date());
    }
    private static String utf8Prefix(String text, int bytes) {
        int index = 0, used = 0;
        while (index < text.length()) {
            int code = text.codePointAt(index);
            int width = code <= 127 ? 1 : code <= 2047 ? 2 : code <= 65535 ? 3 : 4;
            if (used + width > bytes) break;
            used += width; index += Character.charCount(code);
        }
        return text.substring(0, index);
    }
    private static Object redact(Object value, String secret) throws Exception {
        if (value instanceof String) return redactText((String) value, secret);
        if (value instanceof JSONObject) {
            JSONObject source = (JSONObject) value, out = new JSONObject();
            Iterator<String> keys = source.keys();
            while (keys.hasNext()) { String key = keys.next(); out.put(redactText(key, secret), redact(source.get(key), secret)); }
            return out;
        }
        if (value instanceof JSONArray) {
            JSONArray source = (JSONArray) value, out = new JSONArray();
            for (int index = 0; index < source.length(); index++) out.put(redact(source.get(index), secret));
            return out;
        }
        return value;
    }
    private static String redactText(String value, String secret) { return secret == null ? value : value.replace(secret, "<redacted>"); }
    private static String exitStatus(int code) { return code >= 128 && code <= 192 ? "nonzero; signal-ish " + (code - 128) + " (not waitpid signal evidence)" : "exit " + code; }
    private static JSONObject blocked(String name, String reason) {
        JSONObject outcome = new JSONObject();
        put(outcome, "name", name);
        put(outcome, "status", "BLOCKED");
        put(outcome, "reason", reason);
        put(outcome, "argv", new JSONArray());
        put(outcome, "wall_ms", 0);
        put(outcome, "exit_code", JSONObject.NULL);
        put(outcome, "exit_status", "not_started");
        put(outcome, "timed_out", false);
        put(outcome, "stdout", "");
        put(outcome, "stderr", "");
        return outcome;
    }
    private static boolean isPass(JSONObject outcome) { return "PASS".equals(outcome.optString("status")); }
    private static void fail(JSONObject outcome, String reason) { put(outcome, "status", "FAIL"); put(outcome, "reason", reason); }
    private static void recordStage(JSONArray stages, JSONObject stage) {
        stages.put(stage);
        // Names/status/timing only: no stdout, exception detail, paths, key or nonce in logcat.
        Log.i("PiLab", stage.optString("name") + " " + stage.optString("status") + " wall_ms=" + stage.optLong("wall_ms"));
    }
    private static void put(JSONObject object, String name, Object value) {
        try { object.put(name, value); } catch (Exception e) { throw new IllegalStateException(e); }
    }
    private static String describe(Exception e) { return utf8Prefix(e.getClass().getSimpleName() + ": " + String.valueOf(e.getMessage()), 2048); }
    private static void closeQuietly(java.io.Closeable stream) { if (stream == null) return; try { stream.close(); } catch (IOException ignored) { /* Reader records failures. */ } }

    @Override public void onDestroy() {
        destroyed = true;
        synchronized (processLock) { if (activeProcess != null) activeProcess.destroyForcibly(); }
        // Worker drains, reaps, removes private child state and atomically persists evidence.
        super.onDestroy();
    }
}
