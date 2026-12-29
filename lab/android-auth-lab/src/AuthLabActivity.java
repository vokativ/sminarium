package com.vokativ.phoneagent.authlab;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.util.Log;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.IOException;

/**
 * Subscription sign-in lab: runs one harness command at a time inside this app's UID and relays
 * it through private files, so a parent on the workstation can drive OAuth flows over adb while
 * the owner signs in from another device.
 *
 * Extras: action=login|status|logout|run|cancel|vaulttest|sweeptest|taskcleanup|redactortest|alwayson|linuxmode|jobserver, harness=codex|pi|agy, provider (pi only),
 * model (optional; required for pi run).
 *
 * Session files under files/sessions/<id>/ (latest id in files/sessions/latest): see SessionStore. The session itself
 * runs in SessionRunner; this activity only parses the intent, enforces one session at a time and shows progress.
 *
 * Extra (lab only): timeout=<seconds> overrides the run deadline (10..3600).
 *
 * action=jobserver starts the job API on 127.0.0.1:8766 (JobServer, JobSessions; token in files/jobserver/token);
 * extra test_mode=1 adds its test harness until the next action=jobserver without it or an app restart; with test_mode=1,
 * acp_unproven=1 also offers the ACP harnesses that are wired but not yet proven on the tablet (same lifetime, in memory only).
 *
 * action=alwayson with state=on|off|status turns Always on (AlwaysOn: the service stays up with no session) on or off and
 * prints the status record, into the view and to logcat tag PhoneAgent; it runs on a background thread (the flag is
 * written to storage). state=notice_test stops the running service, leaving Always on on, and posts the "Your agent is
 * stopped" notice, so a test can tap it and see the service come back; state=unlock_notice_test only posts the "Unlock
 * to start your agent" notice. Every other call of this activity ends by starting the service if Always on is on
 * (recovery after a force-stop); the two notice tests skip that start, which would restart the service and cancel the notice.
 *
 * action=linuxmode with linuxmode=on|off|status turns the Linux mode watch (LinuxMode: probes agentd on 127.0.0.1:8765 while
 * the service is up and posts a notice that opens the Terminal app when it stops answering) on or off and prints the status
 * record, as action=alwayson does. Off by default; the watch needs the service, so Always on must be on too.
 *
 * action=enroll gets this app a token for agentd (Linux mode, docs/ACP.md section 12): after "sudo agentd-enroll" in the Terminal app,
 * send code=<the 12 characters it printed> and optionally name=<device name>. enroll=status (the default without a code) and
 * enroll=forget do what they say. The answer, one JSON line without the code or the token, goes to the view, logcat tag PhoneAgent
 * and files/linuxmode/enroll-status.json. The code is visible to whoever can read the adb command line for the five minutes it
 * lives; the real screen (milestone 3) takes it from the keyboard.
 *
 * action=agyremote (adb only, debuggable build only) starts Antigravity Remote Control in the app: `agy --remote-control` in a new work directory
 * for `seconds` (--ei seconds, 60..1800, default 600), the session's output kept in memory; its status.json records only the account line and
 * the banner's facts, never the link. action=agyremotestop `--es trial_id <the id agyremote was given>` ends that session (the normal cancel path); a missing or different id stops nothing (logged). `agyremote` needs `--es trial_id` (16 lowercase hex digits), stored in status.json. action=agyremotekey with `--es key enter|toggle|space|tab|up|down|right|left`
 * sends that key to its terminal when allowed (Enter: the screen waits for Enter and nothing asked about signing in or a decision, or the terms box is confirmed unticked; the others: only on the terms screen).
 * `agyremote --ez capture true` also writes the raw pty bytes up to the banner to files/agy-remote-capture.bin (RawCapture, cut before the banner; tests/AgyReplay.java replays it).
 * agyremotekey and agyremoteterms also need `--es trial_id <id>` and apply only to the live remote session with that id.
 * action=agyremoteterms confirms that the terms screen's data-sharing box shows "[ ]" (the owner's choice of 8 December 2026) and only then lets Enter through.
 */
public final class AuthLabActivity extends Activity {
    /** One session at a time, the activity's or a job's (JobSessions): ProcessSupervisor's sweep stops every app process. */
    static final Object LOCK = new Object();
    static SessionRunner active;
    /** The marker of a lab `browsertest` shell that has the device reserved, or null; guarded by LOCK. */
    static String labReservation;
    /** True while a host containment sweep runs after role restart; guarded by LOCK. */
    static boolean sweepReservation;
    private static final Object LIVE_LAB_LOCK = new Object();
    private static String liveLabSession; // under LIVE_LAB_LOCK

    /** Guarded by LOCK: why the device is busy for a new session (a live session or a lab reservation), or null. */
    static String busyReason() {
        if (active != null && active.alive()) return "Session " + active.id + " still running";
        if (labReservation != null) return "Lab run " + labReservation + " has the device";
        if (ModuleStore.holdsDevice()) return "An agent is being added from Google Play";
        if (sweepReservation) return "Host containment sweep is running";
        return null;
    }

    /** A state as JSON for the lab's `browserlive` results (the answer's `state`), or JSON null. */
    private static Object liveStateJson(AcpBrowserLive.State state) throws org.json.JSONException {
        if (state == null) return org.json.JSONObject.NULL;
        org.json.JSONObject json = new org.json.JSONObject().put("state", state.state).put("version", state.version);
        if (state.holderClient != null) {
            json.put("holder", new org.json.JSONObject().put("client", state.holderClient).put("name", state.holderName).put("since", state.holderSince)).put("lease_expires", state.leaseExpires);
        }
        return json;
    }

    private static double liveExtra(Intent intent, String name) {
        String value = intent.getStringExtra(name);
        return value == null ? 0 : Double.parseDouble(value);
    }

    /** One call of the lab's `browserlive` action on BrowserHost.live: the answer as JSON, a frame without its picture (the picture's size and SHA-256 instead). */
    private static org.json.JSONObject liveCall(AcpBrowserLive live, String session, String call, Intent intent) throws Exception {
        String client = intent.getStringExtra("client"), wait = intent.getStringExtra("wait"), since = intent.getStringExtra("since");
        long deadline = System.nanoTime() + (wait == null ? 20_000L : Long.parseLong(wait)) * 1_000_000L;
        org.json.JSONObject result = new org.json.JSONObject();
        switch (call) {
            case "frame": {
                AcpBrowserLive.Frame frame = live.frame(session, since == null ? 0 : Long.parseLong(since), client);
                result.put("version", frame.version).put("unchanged", frame.unchanged);
                if (!frame.unchanged) {
                    StringBuilder sha = new StringBuilder();
                    for (byte b : java.security.MessageDigest.getInstance("SHA-256").digest(frame.jpeg)) sha.append(String.format(java.util.Locale.ROOT, "%02x", b & 0xff));
                    result.put("mime", "image/jpeg").put("jpeg_bytes", frame.jpeg.length).put("jpeg_sha256", sha.toString()).put("width", frame.width).put("height", frame.height)
                        .put("css_width", frame.cssWidth).put("css_height", frame.cssHeight).put("url", frame.url).put("title", frame.title)
                        .put("editable", frame.editable).put("password", frame.password);
                }
                result.put("state", liveStateJson(frame.state));
                break;
            }
            case "hold":
                result.put("state", liveStateJson(live.hold(session, client, intent.getStringExtra("name"), deadline)));
                break;
            case "release":
                result.put("state", liveStateJson(live.release(session, client)));
                break;
            case "state":
                result.put("state", liveStateJson(live.state(session)));
                break;
            case "input": {
                AcpBrowserLive.Input input = new AcpBrowserLive.Input();
                input.type = intent.getStringExtra("type");
                input.x = liveExtra(intent, "x");
                input.y = liveExtra(intent, "y");
                input.dx = liveExtra(intent, "dx");
                input.dy = liveExtra(intent, "dy");
                input.version = (long) liveExtra(intent, "version");
                input.key = intent.getStringExtra("key");
                String text = intent.getStringExtra("text_b64");
                if (text != null) input.text = new String(android.util.Base64.decode(text, android.util.Base64.DEFAULT), java.nio.charset.StandardCharsets.UTF_8);
                result.put("version", live.input(session, client, input, deadline)).put("path", ((BrowserHost.Live) live).pathOfLastInput());
                break;
            }
            default:
                throw new IOException("unknown call " + call);
        }
        return result.put("ok", true);
    }
    private static final String NOTIFICATION_REASON = "So you can see when your agent is working or needs you.";
    private TextView view;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        view = new TextView(this);
        view.setTextIsSelectable(true);
        view.setPadding(24, 24, 24, 24);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(view);
        setContentView(scroll);
        show("Auth lab ready.");
        if (saved == null) handle(getIntent());
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handle(intent);
    }

    /** Results of earlier taskcleanup runs that nobody read are removed after a day. */
    /** The device is held by a task, job, sign-in or lab run: a typed answer the runner can tell from any other failure. */
    static final class DeviceHeld extends IOException { DeviceHeld(String why) { super(why); } }

    private void pruneOldResults() {
        java.io.File[] old = new java.io.File(getFilesDir(), "sessions").listFiles();
        if (old != null) for (java.io.File file : old) if (file.getName().startsWith("task-cleanup-test-") && System.currentTimeMillis() - file.lastModified() > 24L * 3600_000L) file.delete();
    }

    private void show(final String text) { runOnUiThread(new Runnable() { @Override public void run() { view.setText(text); } }); }

    private void handle(Intent intent) {
        if ("alwayson".equals(intent.getStringExtra("action"))) {
            alwaysOn(intent.getStringExtra("state")); // ends with the start itself, on its own thread
            return;
        }
        if ("linuxmode".equals(intent.getStringExtra("action"))) {
            linuxMode(intent.getStringExtra("linuxmode"));
            return;
        }
        dispatch(intent);
        AlwaysOn.startIfEnabled(this, "open");
    }

    private void dispatch(Intent intent) {
        final String action = intent.getStringExtra("action");
        if (action == null) return;
        if ("jobserver".equals(action)) {
            final boolean testMode = "1".equals(intent.getStringExtra("test_mode"));
            final boolean acpUnproven = "1".equals(intent.getStringExtra("acp_unproven"));
            final String acpReviveFirst = intent.getStringExtra("acp_revive_first"); // test mode only: "load" = the old revival order (docs/ACP.md 9.3)
            final String acpUnstable = intent.getStringExtra("acp_unstable"); // test mode only: comma list of unstable ACP flags, "fork" (docs/ACP.md 6.8)
            final String acpScanNow = intent.getStringExtra("acp_scan_now"); // test mode only: that agent's idle scan of its session list is due now (docs/ACP.md 6.7)
            new Thread(new Runnable() { @Override public void run() {
                try {
                    JobSessions.start(AuthLabActivity.this, testMode, acpUnproven, acpReviveFirst, acpUnstable);
                    if (testMode) JobSessions.scanNow(acpScanNow);
                    show("Job server on 127.0.0.1:" + JobServer.port(getPackageName()) + (testMode ? " (test mode" + (acpUnproven ? ", unproven ACP harnesses on)" : ")") : ""));
                } catch (Exception error) {
                    show("Job server error: " + error);
                }
            } }, "job-server-start").start();
            return;
        }
        if ("phonelink".equals(action)) { // docs/PHONE_CLIENT.md section 7.2; the answer never holds a QR text or a code
            final String what = intent.getStringExtra("phonelink"), argument = intent.getStringExtra("phonelink_id");
            new Thread(new Runnable() { @Override public void run() {
                // ensureServer, not start(): start() would set the server's test mode (to off), and a diagnostic must not change it (review N5).
                try { if (!JobSessions.ensureServer(AuthLabActivity.this)) { show("phonelink: the startup sweep has not finished"); return; } PhoneGateway.awaitListener(10_000); }
                catch (Exception error) { show("phonelink: " + error); return; }
                String answer = PhoneGateway.command(AuthLabActivity.this, what == null ? "status" : what, argument);
                Log.i("PhoneAgent", answer);
                show(answer);
            } }, "phonelink").start();
            return;
        }
        if ("enroll".equals(action)) { // docs/ACP.md section 12; the answer never holds the code or the token
            final String what = intent.getStringExtra("code") != null ? "enroll" : intent.getStringExtra("enroll"), code = intent.getStringExtra("code"),
                deviceName = intent.getStringExtra("name");
            new Thread(new Runnable() { @Override public void run() {
                String answer = PhoneGateway.enrollCommand(AuthLabActivity.this, what == null ? "status" : what, code, deviceName);
                Log.i("PhoneAgent", "enroll " + answer);
                show("enroll " + answer);
            } }, "enroll").start();
            return;
        }
        if ("reset_first_run".equals(action)) {
            Role.forget(this);
            show("First run reset.");
            return;
        }
        if ("cancel".equals(action)) {
            synchronized (LOCK) { if (active != null) active.cancel(); }
            show("Cancel requested.");
            return;
        }
        if ("vaulttest".equals(action)) {
            // Vault test mode (backlog §7): fake files only, never the real sign-ins. Result: files/vault-test/result.json.
            // It holds the session gate throughout, after the startup sweep, and only with no other app process alive: no
            // session, job, survivor or second test runs meanwhile, so nothing can redirect its fake paths (PR #21 review
            // R1-1, R4-1).
            new Thread(new Runnable() { @Override public void run() {
                try {
                    boolean pass;
                    if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device"); // an idle adapter is parked first, as for a job (docs/ACP.md 9.2)
                    synchronized (LOCK) {
                        if (busyReason() != null) throw new IOException(busyReason());
                        if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                        if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                        // No other process of the app's UID may be alive: a survivor of an earlier session could race the test's path
                        // checks (PR #21 review R4-1). Lab sessions and jobs cannot start while LOCK is held, so the UID-wide stop is
                        // exact now; an ACP task's stop ends only its own task (docs/ACP.md 9.6), so what it left is stopped here.
                        java.util.List<Integer> others = new java.util.ArrayList<Integer>();
                        com.vokativ.phoneagent.lab.ProcessSupervisor.stopAppProcesses(others);
                        if (!others.isEmpty()) throw new IOException("Other app processes alive: " + others);
                        pass = VaultTest.run(AuthLabActivity.this);
                    }
                    show("Vault test: " + (pass ? "PASS" : "FAIL"));
                } catch (Exception error) { show("Vault test error: " + error); }
            } }, "vault-test").start();
            return;
        }
        if ("vault".equals(action)) {
            // The owner's vault switch (Vault.Gate, owner decision D22): extra vault=on|off|test|status, and vault_harness for test.
            // Under the session gate, after the startup sweep. status reads no credential file. The result, or the error, goes to
            // files/sessions/vault-switch.json, the view and logcat tag PhoneAgent.
            final String value = intent.getStringExtra("vault"), standIn = intent.getStringExtra("vault_harness");
            new Thread(new Runnable() { @Override public void run() {
                org.json.JSONObject result;
                try {
                    if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device");
                    synchronized (LOCK) {
                        if (busyReason() != null) throw new IOException(busyReason());
                        if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                        if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                        result = Vault.Gate.apply(AuthLabActivity.this, value, standIn);
                    }
                } catch (Exception error) {
                    try { result = new org.json.JSONObject().put("error", String.valueOf(error)).put("time_utc", SessionStore.now()); } catch (Exception impossible) { return; }
                }
                try {
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(com.vokativ.phoneagent.lab.LabFiles.directory(new java.io.File(getFilesDir(), "sessions")), "vault-switch.json"),
                        result.toString(2).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                } catch (Exception ignored) { } // still in the view and the log
                Log.i("PhoneAgent", "vault " + result);
                show("Vault: " + result);
            } }, "vault-switch").start();
            return;
        }
        if ("redactortest".equals(action)) {
            // The redactor's checks inside the APK: Android's regex engine is ICU, not the build machine's (backlog §12).
            // Result: files/sessions/redactor-check.json.
            new Thread(null, new Runnable() { @Override public void run() {
                try {
                    int[] result = RedactorCheck.runAll();
                    org.json.JSONObject json = new org.json.JSONObject().put("passed", result[0]).put("total", result[1])
                        .put("failed", new org.json.JSONArray(RedactorCheck.failed()))
                        .put("timings", new org.json.JSONArray(RedactorCheck.timings())).put("time_utc", SessionStore.now());
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(getFilesDir(), "sessions/redactor-check.json"),
                        json.toString(2).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    show("Redactor check: " + result[0] + "/" + result[1]);
                } catch (Throwable error) { show("Redactor check error: " + error); }
            } }, "redactor-test", 4 * 1024 * 1024).start();
            return;
        }
        if ("browsertest".equals(action)) {
            // pba-browser on an emulator (lab/android-auth-lab/browser_test.py, D77): a job cannot run there (ptyrun crashes under the arm64
            // translation, docs/TESTING.md), so the script runs under /system/bin/sh with the session's tool environment and marker, as an
            // agent's shell would. Work folder files/browsertest/<id>/ (the runner fills it first); the exit status goes to its `exit` file.
            final String id = intent.getStringExtra("id"), script = intent.getStringExtra("script"), keep = intent.getStringExtra("keep");
            if (id == null || !id.matches("[A-Za-z0-9-]{1,40}") || script == null) { show("browsertest needs id and script"); return; }
            new Thread(new Runnable() { @Override public void run() {
                java.io.File work = new java.io.File(getFilesDir(), "browsertest/" + id);
                final String marker = id.matches("[0-9a-f]{16}") ? id : "browsertest-" + id;
                String status = "error not started";
                boolean reserved = false, browserKept = false;
                try {
                    // The same admission as the other lab actions that start app-UID processes: never beside a task. The device is
                    // reserved by a flag set under LOCK (jobs, sign-ins, ACP adapters and the other lab actions refuse while it is set);
                    // LOCK itself is not held while the shell and the browser run, so the main thread never waits on it (critical P1).
                    if (!AuthLabApplication.awaitStartupContained()) throw new IOException("Startup sweep not finished or not confirmed");
                    if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device");
                    synchronized (LOCK) {
                        if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                        if (busyReason() != null) throw new IOException(busyReason());
                        labReservation = marker;
                        reserved = true;
                    }
                    HarnessLaunch launch = HarnessLaunch.prepare(new HarnessDevice(AuthLabActivity.this), JobServer.TEST_HARNESS, marker);
                    java.util.Map<String, String> env = new java.util.HashMap<String, String>(launch.toolEnv);
                    env.remove("LD_PRELOAD"); // an arm64 shim in an x86_64 shell on the emulator; the script runs `sh pba-browser` itself
                    ProcessBuilder builder = new ProcessBuilder("/system/bin/sh", "-c",
                        new String(android.util.Base64.decode(script, android.util.Base64.DEFAULT), java.nio.charset.StandardCharsets.UTF_8))
                        .directory(work).redirectErrorStream(true).redirectOutput(new java.io.File(work, "log.txt"));
                    builder.environment().clear();
                    builder.environment().putAll(env);
                    BrowserHost.addTo(AuthLabActivity.this, builder.environment(), work, null);
                    java.lang.Process process = builder.start();
                    status = process.waitFor(600, java.util.concurrent.TimeUnit.SECONDS) ? String.valueOf(process.exitValue()) : "timeout";
                    if (process.isAlive()) process.destroyForcibly();
                    browserKept = "1".equals(keep) && "0".equals(status);
                } catch (Throwable error) {
                    status = "error " + error;
                } finally {
                    if (reserved) {
                        // Every process of the shell, background children included, by marker, then anything unmarked of this UID
                        // (no task can run while the reservation holds); survivors make the run fail.
                        java.util.List<Integer> left = new java.util.ArrayList<Integer>();
                        com.vokativ.phoneagent.lab.ProcessSupervisor.stopSession(marker, 2000, left);
                        com.vokativ.phoneagent.lab.ProcessSupervisor.stopAppProcesses(left);
                        if (!left.isEmpty()) status = "error survivors " + left;
                        if (!browserKept) BrowserHost.endSession(marker); // the runner continues only a session that ended cleanly with keep=1
                        synchronized (LOCK) { if (marker.equals(labReservation)) labReservation = null; }
                    }
                }
                try {
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(work, "exit"), status.getBytes(java.nio.charset.StandardCharsets.UTF_8));
                } catch (IOException error) { Log.w("PhoneAgent", "browsertest exit: " + error); }
                show("Browser test " + id + ": " + status);
            } }, "browser-test").start();
            return;
        }
        if ("browserpreview".equals(action)) {
            // The phone's picture of an HTML page (AcpPreview, BrowserHost.previewer, docs/BROWSER.md) on a device with no phone and no ACP session
            // (lab/android-auth-lab/browser_test.py): the page `path` of the folder files/browsertest/<id>/ is drawn as the route GET .../preview
            // would draw it, within `millis` (default AcpPreview.MILLIS), the phone's Cancel arriving `cancel_after` ms in when given. Result: preview.json and tile-<n>.png in that folder.
            final String id = intent.getStringExtra("id"), path = intent.getStringExtra("path"), limit = intent.getStringExtra("millis"), cancel = intent.getStringExtra("cancel_after");
            if (id == null || !id.matches("[A-Za-z0-9-]{1,40}") || path == null || (limit != null && !limit.matches("[0-9]{1,6}")) || (cancel != null && !cancel.matches("[0-9]{1,6}"))) { show("browserpreview needs id and path"); return; }
            final long millis = limit == null ? AcpPreview.MILLIS : Long.parseLong(limit);
            final long cancelAfter = cancel == null ? 0 : Long.parseLong(cancel); // the phone's Cancel, this many ms after the request (0: never)
            new Thread(new Runnable() { @Override public void run() {
                java.io.File work = new java.io.File(getFilesDir(), "browsertest/" + id);
                org.json.JSONObject result = new org.json.JSONObject();
                long started = System.nanoTime();
                try {
                    if (!AuthLabApplication.awaitStartupContained()) throw new IOException("Startup sweep not finished or not confirmed");
                    long limit = System.nanoTime() + millis * 1_000_000L;
                    AcpPreview.Page page;
                    AcpPreview.Source source;
                    try { source = AcpPreviewFiles.pin(work, path); } catch (IOException refused) { throw new AcpPreview.Failed(AcpPreview.Why.FAILED, "No readable page " + path + " in the folder."); } // the route's 404
                    final long asked = System.nanoTime();
                    java.util.function.BooleanSupplier phoneGone = new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return cancelAfter > 0 && (System.nanoTime() - asked) / 1_000_000L >= cancelAfter; } };
                    try { page = BrowserHost.previewer(AuthLabActivity.this).render("preview-test-" + id, source, limit, phoneGone); } finally { source.close(); }
                    org.json.JSONArray heights = new org.json.JSONArray();
                    for (int i = 0; i < page.tiles.size(); i++) {
                        com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(work, "tile-" + (i + 1) + ".png"), page.tiles.get(i));
                        heights.put(page.heights[i]);
                    }
                    result.put("ok", true).put("title", page.title).put("width", page.width).put("heights", heights).put("page_cut", page.pageCut)
                        .put("text_cut", page.textCut).put("text", page.text);
                } catch (AcpPreview.Failed failed) {
                    try { result.put("ok", false).put("why", failed.why.name()).put("message", failed.getMessage()); } catch (org.json.JSONException impossible) { Log.w("PhoneAgent", "browserpreview: " + impossible); }
                } catch (Throwable error) {
                    try { result.put("ok", false).put("why", "ERROR").put("message", String.valueOf(error)); } catch (org.json.JSONException impossible) { Log.w("PhoneAgent", "browserpreview: " + impossible); }
                }
                try {
                    result.put("millis", (System.nanoTime() - started) / 1_000_000L);
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(work, "preview.json"), result.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                } catch (Exception error) { Log.w("PhoneAgent", "browserpreview result: " + error); }
                show("Browser preview " + id + ": " + (result.optBoolean("ok") ? "ok" : result.optString("why")));
            } }, "browser-preview").start();
            return;
        }
        if ("browserlive".equals(action)) {
            // The phone's live view of the agent's page and its turn at it (BrowserHost.live, docs/BROWSER.md "Live view and taking the page over") on a device with no phone and no ACP session
            // (lab/android-auth-lab/browser_test.py phase L). The 16-hex `id` names both the session and its folder files/browsertest/<id>/.
            //   page=<file>               registers the session and opens its agent page without using the socket: live-open.json
            //   call=frame|hold|release|state|input  n=<number>   one call on BrowserHost.live: live-<n>.json (a frame without its picture: its size and SHA-256);
            //                             extras client, since, name, wait (ms, default 20000), type, x, y, dx, dy, version, text_b64 (the input's text, base64), key
            //   end=1                     ends the session: any hold goes and calls waiting behind it are answered: live-end.json
            //   taint=cleanup|inventory|clear   debuggable builds only: closes the browser as a failed cleanup (with an origin left to wipe) or an unreadable origin list would, or opens it again: live-taint.json
            final String id = intent.getStringExtra("id"), page = intent.getStringExtra("page"), call = intent.getStringExtra("call"), number = intent.getStringExtra("n");
            final boolean end = "1".equals(intent.getStringExtra("end"));
            final String taint = intent.getStringExtra("taint");
            if (id == null || !id.matches("[0-9a-f]{16}") || (call != null && (number == null || !number.matches("[0-9]{1,4}")))
                    || (page == null && call == null && !end && taint == null)) {
                show("browserlive needs id and one of page, call with n, or end");
                return;
            }
            final Intent extras = intent;
            new Thread(new Runnable() { @Override public void run() {
                java.io.File work = new java.io.File(getFilesDir(), "browsertest/" + id);
                String name = taint != null ? "live-taint" : end ? "live-end" : call != null ? "live-" + number : "live-open";
                org.json.JSONObject result;
                long started = System.nanoTime();
                try {
                    if (!AuthLabApplication.awaitStartupContained()) throw new IOException("Startup sweep not finished or not confirmed");
                    synchronized (LIVE_LAB_LOCK) {
                        AcpBrowserLive live = BrowserHost.live(AuthLabActivity.this);
                        if (taint != null) {
                            BrowserHost.labTaint(AuthLabActivity.this, taint);
                            result = new org.json.JSONObject().put("ok", true);
                        } else if (end) {
                            if (id.equals(liveLabSession)) {
                                BrowserHost.endSession(id);
                                liveLabSession = null;
                            }
                            result = new org.json.JSONObject().put("ok", true);
                        } else if (call == null) {
                            if (liveLabSession != null) throw new IOException("End the previous browserlive session first.");
                            synchronized (LOCK) {
                                if (JobSessions.acpHoldsDevice() || busyReason() != null) throw new IOException("The device is in use.");
                                labReservation = id;
                            }
                            try {
                                org.json.JSONObject answer = BrowserHost.openLabPage(AuthLabActivity.this, id, work, page);
                                if (answer.optBoolean("ok")) liveLabSession = id;
                                result = new org.json.JSONObject().put("ok", answer.optBoolean("ok")).put("title", answer.optString("title")).put("error", answer.optString("error"));
                            } finally {
                                synchronized (LOCK) { labReservation = null; }
                            }
                        } else {
                            if (!id.equals(liveLabSession)) throw new AcpBrowserLive.Failed(404, "no_page", "No live lab page is open.");
                            result = liveCall(live, id, call, extras);
                        }
                    }
                } catch (AcpBrowserLive.Failed failed) {
                    result = new org.json.JSONObject();
                    try { result.put("ok", false).put("status", failed.status).put("code", failed.code).put("message", failed.getMessage()); } catch (org.json.JSONException impossible) { Log.w("PhoneAgent", "browserlive: " + impossible); }
                } catch (Throwable error) {
                    result = new org.json.JSONObject();
                    try { result.put("ok", false).put("code", "ERROR").put("message", error.getClass().getSimpleName()); } catch (org.json.JSONException impossible) { Log.w("PhoneAgent", "browserlive: " + impossible); }
                }
                try {
                    result.put("millis", (System.nanoTime() - started) / 1_000_000L);
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(work, name + ".json"), result.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                } catch (Exception error) { Log.w("PhoneAgent", "browserlive result: " + error); }
                show("Browser live " + name + ": " + (result.optBoolean("ok") ? "ok" : result.optString("code")));
            } }, "browser-live").start();
            return;
        }
        if ("sweeptest".equals(action)) {
            // The startup sweep's kill path on a marked and an unmarked sleep (backlog §9.3). Result: files/sessions/sweep-test.json.
            new Thread(new Runnable() { @Override public void run() {
                try {
                    org.json.JSONObject result;
                    if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device");
                    synchronized (LOCK) {
                        if (busyReason() != null) throw new IOException(busyReason());
                        if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                        if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                        result = SweepTest.run(AuthLabActivity.this);
                    }
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(getFilesDir(), "sessions/sweep-test.json"),
                        result.toString(2).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    show("Sweep test: " + (result.optBoolean("pass") ? "PASS" : "FAIL"));
                } catch (Exception error) { show("Sweep test error: " + error); }
            } }, "sweep-test").start();
            return;
        }
        if ("taskcleanup".equals(action)) {
            // The per-task clean-up (docs/ACP.md 9.6) on two tasks started and stopped the way the broker's adapters are (TaskCleanupTest). The plain test takes no gate: it kills
            // nothing outside its own two tasks, so it may run beside a live host session, which is how task_cleanup_test.py --with-session uses it.
            // Extra legacy=1 is the control: it stops a task the old way, which ends every process of the app, so it reserves the idle device for the whole run first
            // (as the lab's browser test does) and is refused while a task, job or sign-in has it. Result: files/sessions/task-cleanup-test.json.
            final boolean legacy = "1".equals(intent.getStringExtra("legacy"));
            final String invocation = String.valueOf(intent.getStringExtra("inv")); // echoed in the result: the runner counts only its own
            new Thread(new Runnable() { @Override public void run() {
                String reservation = null;
                pruneOldResults();
                try {
                    if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                    if (legacy) {
                        if (!JobSessions.yieldAcpDevice(8000)) throw new DeviceHeld("An ACP session holds the device");
                        synchronized (LOCK) {
                            if (JobSessions.acpHoldsDevice()) throw new DeviceHeld("An ACP session holds the device");
                            if (busyReason() != null) throw new DeviceHeld(busyReason());
                            labReservation = reservation = "taskcleanup-control-" + System.nanoTime();
                        }
                    }
                    org.json.JSONObject result = TaskCleanupTest.run(AuthLabActivity.this, legacy).put("inv", invocation);
                    com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(getFilesDir(), "sessions/task-cleanup-test-" + invocation.replaceAll("[^A-Za-z0-9-]", "") + ".json"),
                        result.toString(2).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    show("Task clean-up test: " + (result.optBoolean("pass") ? "PASS" : "FAIL"));
                } catch (Exception error) {
                    show("Task clean-up test error: " + error);
                    final boolean held = error instanceof DeviceHeld;
                    try { // the refusal is a result too: the runner reads it
                        com.vokativ.phoneagent.lab.LabFiles.write(new java.io.File(getFilesDir(), "sessions/task-cleanup-test-" + invocation.replaceAll("[^A-Za-z0-9-]", "") + ".json"),
                            new org.json.JSONObject().put("refused", true).put("code", held ? "device_held" : "error").put("inv", invocation).put("error", String.valueOf(error)).put("pass", false).put("time_utc", SessionStore.now()).toString(2).getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    } catch (Exception ignored) { }
                } finally {
                    if (reservation != null) synchronized (LOCK) { if (reservation.equals(labReservation)) labReservation = null; }
                }
            } }, "task-cleanup-test").start();
            return;
        }
        // ---- Antigravity Remote Control trial (adb only, debuggable build only; SessionRunner action "remote", docs/TESTING.md) ----
        if ("agyremote".equals(action) || "agyremotestop".equals(action) || "agyremotekey".equals(action) || "agyremoteterms".equals(action)) {
            if ((getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) == 0) { show(action + " needs a debuggable build"); return; }
            if ("agyremotestop".equals(action)) { // the session's normal cancel path (stop the process tree, final sweep, vault sealed); only a remote session is stopped
                String given = intent.getStringExtra("trial_id"); // only the live remote session with this launch id is stopped
                boolean stopped = false;
                synchronized (LOCK) { if (active != null && active.alive() && "remote".equals(active.action) && SessionRunner.stopMatches(active.trialId, given)) { active.cancel(); stopped = true; } }
                show(stopped ? "Remote control stop requested." : "agyremotestop: no live remote control session with trial_id " + (given == null ? "(none given)" : given) + "; nothing stopped.");
                android.util.Log.i("AuthLab", "agyremotestop " + (stopped ? "stopped" : "stopped nothing") + " (trial_id " + (given == null ? "missing" : "given") + ")");
                return;
            }
            if ("agyremoteterms".equals(action)) { // the owner's choice of 8 December 2026: the terms screen is accepted only while its data-sharing box shows "[ ]"
                boolean ok;
                String given = intent.getStringExtra("trial_id"); // applied only to the live remote session with this launch id
                synchronized (LOCK) { ok = active != null && active.acceptTermsUnticked(given); }
                show(ok ? "Terms screen: data-sharing box confirmed unticked." : "agyremoteterms: the box is not confirmed unticked.");
                return;
            }
            if ("agyremotekey".equals(action)) { // enter, toggle, space, tab, up, down, right or left to the live remote session only; SessionRunner.sendKeys decides (Enter only when the screen waits for it, the others only on the terms screen)
                String key = intent.getStringExtra("key");
                if (SessionRunner.keyBytes(key == null ? "" : key) == null) { show("agyremotekey: --es key enter, toggle, space, tab, up, down, right or left"); return; }
                boolean taken;
                String given = intent.getStringExtra("trial_id"); // applied only to the live remote session with this launch id
                synchronized (LOCK) { taken = active != null && active.requestKey(key, given); }
                show(taken ? "Key requested for the remote control session." : "agyremotekey: no live remote control session.");
                return;
            }
            final int seconds;
            try {
                String text = intent.getStringExtra("seconds");
                seconds = text != null ? Integer.parseInt(text) : intent.getIntExtra("seconds", 600);
            } catch (NumberFormatException bad) { show("agyremote: seconds must be a number from 60 to 1800"); return; }
            if (seconds < 60 || seconds > 1800) { show("agyremote: seconds must be a number from 60 to 1800"); return; }
            final String trialId = intent.getStringExtra("trial_id");
            if (trialId == null || !trialId.matches("[0-9a-f]{16}")) { show("agyremote: --es trial_id needs 16 lowercase hex digits"); return; }
            final boolean captureRaw = intent.getBooleanExtra("capture", false); // --ez capture true: the raw pty bytes up to the banner (RawCapture), this debuggable build only
            new Thread(new Runnable() { @Override public void run() {
                try {
                    SessionRunner session;
                    if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                    if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device");
                    synchronized (LOCK) {
                        if (busyReason() != null) throw new IOException(busyReason() + "; send action=cancel first");
                        if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                        Vault.Gate.admit(AuthLabActivity.this);
                        session = new SessionRunner(AuthLabActivity.this, seconds, trialId);
                        if (captureRaw) session.enableCapture();
                        active = session;
                    }
                    show("Session " + session.id + ": agy remote control for up to " + seconds + " s");
                    session.run();
                    show("Session " + session.id + " finished: " + session.store.optString("state", ""));
                } catch (Exception error) {
                    show("Error: " + error);
                    try { SessionStore.writeLastError(getFilesDir(), "agyremote", "agy", error); } catch (Exception ignored) { }
                }
            } }, "agy-remote").start();
            return;
        }
        // ---- end of the Remote Control trial ----
        final String harness = intent.getStringExtra("harness");
        final String provider = intent.getStringExtra("provider");
        final String model = intent.getStringExtra("model");
        final String taskName = intent.getStringExtra("task");
        final String timeout = intent.getStringExtra("timeout");
        new Thread(new Runnable() { @Override public void run() {
            try {
                SessionRunner session;
                // Before the runner exists: its constructor announces the session, and the sweep would seal it as failed.
                if (!AuthLabApplication.awaitStartupContained()) throw new IOException(AuthLabApplication.notAdmitted());
                // A sign-out runs only through POST /v1/accounts/<agent>/logout, from the owner's tap on Sign out (AGENTS.md R6): no adb extra reaches it.
                if ("signout".equals(action)) throw new IOException("action=signout is not an adb action; sign out from the phone");
                if (!JobSessions.yieldAcpDevice(8000)) throw new IOException("An ACP session holds the device");
                synchronized (LOCK) {
                    if (busyReason() != null) throw new IOException(busyReason() + "; send action=cancel first");
                    if (JobSessions.acpHoldsDevice()) throw new IOException("An ACP session holds the device");
                    Vault.Gate.admit(AuthLabActivity.this); // vault on: no new session while a process of an earlier one is alive
                    session = new SessionRunner(AuthLabActivity.this, action, harness, provider, model, taskName, timeout);
                    active = session;
                }
                show("Session " + session.id + ": " + action + " " + harness + (provider != null ? " " + provider : ""));
                session.run();
                show("Session " + session.id + " finished: " + session.store.optString("state", "") + " " + session.store.optString("result", ""));
            } catch (Exception error) {
                show("Error: " + error);
                try { SessionStore.writeLastError(getFilesDir(), action, harness, error); } catch (Exception ignored) { }
            }
        } }, "auth-session").start();
    }

    /**
     * Runs on a background thread named "alwayson": setEnabled does storage IO, and the start that ends every handle()
     * must come after it (so it cannot restart a service that off is stopping). Results go to the view on the UI thread.
     * The two notice tests are the exception: they end without that start, which would restart the stopped service and
     * cancel the notice.
     */
    private void alwaysOn(final String state) {
        if (!"on".equals(state) && !"off".equals(state) && !"status".equals(state) && !"notice_test".equals(state)
            && !"unlock_notice_test".equals(state)) {
            show("alwayson needs state=on|off|status|notice_test|unlock_notice_test");
            AlwaysOn.startIfEnabled(this, "open");
            return;
        }
        new Thread(new Runnable() { @Override public void run() {
            String note = "";
            boolean skipStart = false;
            boolean saved = true;
            if ("on".equals(state)) {
                saved = AlwaysOn.setEnabled(AuthLabActivity.this, true);
                if (saved && Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    note = "\n" + NOTIFICATION_REASON;
                    runOnUiThread(new Runnable() { @Override public void run() {
                        requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
                    } });
                }
            } else if ("off".equals(state)) {
                saved = AlwaysOn.setEnabled(AuthLabActivity.this, false);
            } else if ("notice_test".equals(state)) {
                // Recovery from a stopped service: the service goes down with the flag still on, then the notice appears.
                skipStart = true;
                AgentService.stopForTest();
                AlwaysOn.postStoppedNotice(AuthLabActivity.this);
            } else if ("unlock_notice_test".equals(state)) {
                skipStart = true;
                AlwaysOn.postUnlockNotice(AuthLabActivity.this);
            }
            if (!skipStart) AlwaysOn.startIfEnabled(AuthLabActivity.this, "open");
            AgentService.refreshLimits(AuthLabActivity.this);
            String status = AlwaysOn.status(AuthLabActivity.this).toString();
            Log.i("PhoneAgent", status);
            show((saved ? "" : "could not save the setting\n") + status + note);
        } }, "alwayson").start();
    }

    /**
     * action=linuxmode: runs on a background thread named "linuxmode" (the switch is written to storage). The status
     * record (with linux_mode, and linux_mode_launch_target: the component a tap on the Linux mode notice opens, or null)
     * goes to the view and to logcat tag PhoneAgent, like action=alwayson.
     */
    private void linuxMode(final String state) {
        if (!"on".equals(state) && !"off".equals(state) && !"status".equals(state)) {
            show("linuxmode needs linuxmode=on|off|status");
            AlwaysOn.startIfEnabled(this, "open");
            return;
        }
        new Thread(new Runnable() { @Override public void run() {
            boolean saved = true;
            if (!"status".equals(state)) saved = LinuxMode.setEnabled(AuthLabActivity.this, "on".equals(state));
            // Brings the service up when only Always on is on; its start is what starts the probes (LinuxMode.start).
            AlwaysOn.startIfEnabled(AuthLabActivity.this, "open");
            org.json.JSONObject status = AlwaysOn.status(AuthLabActivity.this);
            String target = LinuxMode.launchTarget(AuthLabActivity.this);
            AlwaysOn.put(status, "linux_mode_launch_target", target == null ? org.json.JSONObject.NULL : target);
            Log.i("PhoneAgent", status.toString());
            show((saved ? "" : "could not save the setting\n") + status);
        } }, "linuxmode").start();
    }
}
