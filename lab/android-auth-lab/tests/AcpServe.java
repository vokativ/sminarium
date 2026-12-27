package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * The app's ACP broker on the workstation: JobServer (test mode on) with AcpBroker, the stub launcher over the fake ACP agent
 * and the job stub (`test-shell` jobs), sharing one device gate the way the app's JobSessions does (a job parks an idle adapter
 * and waits behind a running turn). The same classes the app compiles; only the launcher, the gate and the job runner are the
 * test's. Docs/ACP.md section 15; driven by tests/test_acp_broker.py and, with the conformance run, by lab/client.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpServe ROOT --agent "python3 /path/fake_acp_agent.py" [options]
 *
 * ROOT holds the file token (the bearer token), jobs/ and acp/. Prints "listening on PORT" once serving, then runs until killed.
 * A restart on the same ROOT (and --port) keeps the sessions: that is the restart test.
 *
 *   --port N                 default 0 (any)
 *   --profiles               a wired real harness runs the fake with that agent's profile (fake_acp_agent.py --profile): the phone's per-agent screens
 *   --agent-arg ARG          an argument added to every fake agent start (repeatable), for example --caps '{"_no":["modes"]}'
 *   --gate-file FILE         while FILE exists the device is taken by something else (a lab session): the gate refuses
 *   --idle-park S --pending-ttl S --cancel-grace S --stall S --start-timeout S --term-grace S   (seconds; test-mode values below)
 *   --max-sessions N --max-pending N --long-polls N --log-bytes N --max-frame-bytes N
 *   --import-bytes N         the most encoded bytes of replayed updates one import keeps (default 32 MiB)
 *   --max-send-next N        prompts that may wait behind a running turn (default 8)
 *   --harness-op-wait S      the bound of a one-shot adapter operation, a delete asking the harness (seconds, default 30)
 *   --revive-wait S          how long one revival call may stay unanswered before it counts as failed (seconds, default 3 here, 45 in the app)
 *   --revive-first resume|load   which revival call is tried first (default resume)
 *   --unstable NAMES         capability flags for unstable ACP methods, comma separated (default none; "fork" turns on POST .../fork, docs/ACP.md 6.8)
 *   --cwd-bound NAMES        harnesses on the known-limits table (repeatable or comma separated; replaces the default, omp and pi): no import, no fork (docs/ACP.md 6.7)
 *   --signed-in NAMES        harnesses the accounts cache reports signed in (comma separated); every other one is then signed out (without it: all "not known", null)
 *   --import-scan S          turn the idle scan of the importable count on (docs/ACP.md 6.7): the first scan S seconds after start, each agent again S seconds after a good scan, a busy device
 *                            or a failed scan retried after S seconds too (the app: 300 s first, 6 h, 10 min). Without it nothing scans and the count only learns from a listing
 *   --no-importable          GET /v1/acp/importable answers 404, as a host older than the route does
 *   --exit-on-stdin-eof      stop the broker (every adapter, with the processes that carry its marker) and exit when standard input reaches end of file, so a test run that dies
 *                            (or forgets close()) leaves no server and no tool process behind. Off by default:
 *                            a launcher without a stdin pipe (a shell's /dev/null) would stop the server at once. tests/acp_testlib.py passes it and keeps stdin open.
 *   --request-seconds S --long-operation-seconds S   the connection watchdog of every route, and of POST import and POST fork (defaults 60 and 150, as in the app)
 *   --file-stall-seconds S   a GET .../file stream is closed after S seconds without a byte written (default 60, as in the app)
 *   --preview MODE           GET .../preview is answered by a fake page drawer (the app's is BrowserHost): ok (two tiny pictures and a text), notext, cut (a page that goes on), many (ten pictures),
 *                            big (one picture over the limit), hold (ok after 2 s), slow (waits for the deadline), busy, timeout, unavailable, fail (each as the drawer's refusal), bomb (a RuntimeException).
 *                            Every call is appended to ROOT/preview-calls.log as "session work relative". A file ROOT/preview-mode, if it exists, names the mode of each call (a scenario changes it between taps).
 *                            More modes: long (four tiles, 390 px wide, of one tall page), textcut (ok, with the text marked as cut), reads (after ROOT/preview-go exists: what the page's bytes and some files of the folder came to, ROOT/preview-reads.json) and
 *                            fds (files opened and closed, and left open: ROOT/preview-fds.json); the open descriptors at the start of each call go to ROOT/preview-open.log
 *                            Without --preview the route answers 501 preview_unavailable
 *   --preview-seconds S      how long one GET .../preview may take in all (default 24, as in the app)
 *   --browser MODE           the live view of the agent's page (docs/BROWSER.md "Live view and taking the page over") is answered by a fake host (the app's is BrowserHost.live): a page of 390x844 CSS px,
 *                            pictures of 780x1688 that draw a counter of the inputs it took and a dot at the last tap. `browser` is in a session's snapshot once the file page.html exists in the
 *                            session's folder (work/page.html, or page.html beside it), or at once for every session in mode always. Modes: always (normal), nopage (frame, hold and input answer
 *                            404 no_page), slowhold (a hold waits 3 s, as if an agent call were running; past the call's deadline it answers 504 busy_agent), shared (as always, but the sessions share one browser as
 *                            the app's does: the session that last asked for a frame or a hold owns the page, the page of the one before is gone, and only the owner is ever told the page's address and title; a release by
 *                            any other session is answered without them, and the snapshot of one has no `browser`). A tap at y 0.45..0.55 focuses a fake
 *                            password field (password but not editable; text and Enter are refused), at y 0.30..0.40 a plain text field, anywhere else nothing. Every call is appended to ROOT/browser-calls.log as one
 *                            JSON line {call, session, client, type, x, y, dx, dy, key, text_len} (null where a field does not apply): the text itself is never written, only its length.
 *                            Without --browser the four routes answer 501 browser_unavailable and the snapshot has no `browser`
 *   --browser-seconds S      the broker's deadline for a browser mutation or an attach (default 20 s, as in the app)
 *   --browser-hold-delay S   how long the fake's slowhold mode pretends an agent call runs (default 3 s)
 *   --browser-lease S --browser-limit S   the lease and the longest hold of the fake host (default 30 s and 600 s, as AcpBrowserLive); a lapse is reported to the broker like the app's
 *
 * Defaults are the values docs/ACP.md 9.5 says the conformance run expects: idle park 3 s, pending ttl 4 s, cancel grace 2 s,
 * stall 1 s, start timeout 15 s, term grace 1 s, 6 sessions, 3 pending, 65536 log bytes, 1.5 MiB frames. Not shipped.
 */
public final class AcpServe {
    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();
        File root = new File(args[0]);
        int port = 0;
        List<String> agent = new ArrayList<>();
        List<String> agentArgs = new ArrayList<>();
        File gateFile = null;
        List<String> wired = new ArrayList<>(), proven = new ArrayList<>();
        boolean override = false, profiles = false;
        java.util.Map<String, java.util.Map<String, java.util.List<Object>>> recommended = new java.util.HashMap<>();
        AcpBroker.Config config = new AcpBroker.Config();
        config.idleParkMillis = 3000; config.pendingTtlMillis = 4000; config.cancelGraceMillis = 2000; config.stallMillis = 1000;
        config.startTimeoutMillis = 15_000; config.termGraceMillis = 1000; config.reviveWaitMillis = 3000;
        config.maxSessions = 6; config.maxPending = 3; config.logBytes = 65536; config.maxFrameBytes = 3 << 19;
        boolean cwdBoundSet = false;
        String browserMode = null;
        long browserLeaseMillis = AcpBrowserLive.LEASE_MILLIS, browserLimitMillis = AcpBrowserLive.HOLD_MAX_MILLIS, browserHoldMillis = 3000;
        long requestSeconds = JobServer.REQUEST_SECONDS, longOperationSeconds = JobServer.LONG_OPERATION_SECONDS, fileStallSeconds = JobServer.FILE_STALL_SECONDS;
        boolean exitOnStdinEof = false;
        final java.util.Set<String> signedIn = new java.util.HashSet<>();
        File stubLogins = null; // --stub-logins DIR: POST /v1/logins runs DIR/<harness>.<action>.sh (tests/StubLogins.java), so a sign-in can finish
        File recordTasks = null; // --record-tasks FILE: the harness of every turn that ended normally is appended there (AcpBroker.Accounts.taskSucceeded)
        String phoneSignedIn = null; // harnesses GET /v1/accounts reports signed in and checked (what the phone's home reads, issue #118 R2-07)
        String serviceState = null; // --service-state STATE: GET /v1/health carries {"service": {"state": STATE}}, as the app's does (AlwaysOn.status), so the phone's device line reads a state
        for (int i = 1; i < args.length; i++) {
            switch (args[i]) {
                case "--port": port = Integer.parseInt(args[++i]); break;
                case "--exit-on-stdin-eof": exitOnStdinEof = true; break;
                case "--stub-logins": stubLogins = new File(args[++i]); break;
                case "--record-tasks": recordTasks = new File(args[++i]); break;
                case "--phone-signed-in": phoneSignedIn = args[++i]; break;
                case "--service-state": serviceState = args[++i]; break;
                case "--signed-in": signedIn.addAll(Arrays.asList(args[++i].split(","))); break;
                case "--agent": agent = Arrays.asList(args[++i].trim().split("\\s+")); break;
                case "--request-seconds": requestSeconds = Long.parseLong(args[++i]); break;
                case "--long-operation-seconds": longOperationSeconds = Long.parseLong(args[++i]); break;
                case "--file-stall-seconds": fileStallSeconds = Long.parseLong(args[++i]); break;
                case "--browser": browserMode = args[++i]; break;
                case "--browser-seconds": config.browserMillis = seconds(args[++i]); break;
                case "--browser-hold-delay": browserHoldMillis = seconds(args[++i]); break;
                case "--browser-lease": browserLeaseMillis = seconds(args[++i]); break;
                case "--browser-limit": browserLimitMillis = seconds(args[++i]); break;
                case "--fail-media-deletes": AcpOutputImages.FAIL_DELETES.set(Integer.parseInt(args[++i])); break; // the first N deletions of an old stored picture fail (review of #180)
                case "--agent-arg": agentArgs.add(args[++i]); break;
                case "--gate-file": gateFile = new File(args[++i]); break;
                case "--idle-park": config.idleParkMillis = seconds(args[++i]); break;
                case "--pending-ttl": config.pendingTtlMillis = seconds(args[++i]); break;
                case "--cancel-grace": config.cancelGraceMillis = seconds(args[++i]); break;
                case "--stall": config.stallMillis = seconds(args[++i]); break;
                case "--start-timeout": config.startTimeoutMillis = seconds(args[++i]); break;
                case "--term-grace": config.termGraceMillis = seconds(args[++i]); break;
                case "--max-sessions": config.maxSessions = Integer.parseInt(args[++i]); break;
                case "--max-pending": config.maxPending = Integer.parseInt(args[++i]); break;
                case "--long-polls": config.longPolls = Integer.parseInt(args[++i]); break;
                case "--log-bytes": config.logBytes = Long.parseLong(args[++i]); break;
                case "--max-frame-bytes": config.maxFrameBytes = Integer.parseInt(args[++i]); break;
                case "--import-bytes": config.importBytes = Long.parseLong(args[++i]); break;
                case "--max-send-next": config.sendNextMax = Integer.parseInt(args[++i]); break;
                case "--harness-op-wait": config.harnessOpWaitMillis = seconds(args[++i]); break;
                case "--revive-wait": config.reviveWaitMillis = seconds(args[++i]); break;
                case "--revive-first": config.reviveFirst = args[++i]; break;
                case "--import-scan": config.importScanMillis = seconds(args[++i]); config.importScanFirstMillis = config.importScanMillis; config.importScanRetryMillis = config.importScanMillis; break;
                case "--no-importable": config.importableRoute = false; break;
                case "--preview": config.previewer = new FakePreviewer(args[++i], new File(root, "preview-calls.log")); break;
                case "--preview-seconds": config.previewMillis = seconds(args[++i]); break;
                case "--unstable": config.unstable.addAll(Arrays.asList(args[++i].split(","))); break;
                case "--cwd-bound": { // replaces the default table (omp, pi) with these names, each with the omp note
                    if (!cwdBoundSet) config.cwdBound = new java.util.LinkedHashMap<String, String>();
                    cwdBoundSet = true;
                    for (String name : args[++i].split(",")) if (!name.isEmpty()) config.cwdBound.put(name, AcpBroker.OMP_CWD_NOTE);
                    break;
                }
                case "--wired": wired.addAll(Arrays.asList(args[++i].split(","))); break;
                case "--proven": proven.addAll(Arrays.asList(args[++i].split(","))); break;
                case "--unproven-override": override = true; break;
                case "--profiles": profiles = true; break;
                case "--recommended": { // harness:option=value (value true or false is a boolean); repeated for one option = values in order of preference; the harness runs the fake agent when it is wired
                    String[] spec = args[++i].split("[:=]", 3);
                    recommended.computeIfAbsent(spec[0], k -> new java.util.LinkedHashMap<>()).computeIfAbsent(spec[1], k -> new ArrayList<>()).add(spec[2].equals("true") ? Boolean.TRUE : spec[2].equals("false") ? Boolean.FALSE : spec[2]);
                    break;
                }
                default: throw new IllegalArgumentException(args[i]);
            }
        }
        if (agent.isEmpty()) throw new IllegalArgumentException("--agent is required");
        if (browserMode != null) config.browser = new FakeBrowser(browserMode, new File(root, "acp/sessions"), new File(root, "browser-calls.log"), browserLeaseMillis, browserLimitMillis, browserHoldMillis);
        File store = new File(root, "fake-agent-store");
        store.mkdirs();
        StubAcpLauncher launcher = new StubAcpLauncher(agent, store, agentArgs, wired, proven, override);
        launcher.recommended.putAll(recommended);
        launcher.profiles = profiles;
        JobServer server = new JobServer(root, new StubJobRunner());
        server.requestSeconds = requestSeconds; server.longOperationSeconds = longOperationSeconds; server.fileStallSeconds = fileStallSeconds;
        server.setTestMode(true);
        if (serviceState != null) {
            final String service = "{\"state\":\"" + serviceState + "\"}";
            server.setServiceStatus(() -> service);
        }
        if (phoneSignedIn != null || stubLogins != null) {
            StringBuilder list = new StringBuilder();
            if (phoneSignedIn != null) for (String name : phoneSignedIn.split(",")) list.append(list.length() > 0 ? "," : "").append("{\"harness\":\"").append(name).append("\",\"provider\":null,\"state\":\"signed_in\",\"checked\":").append(System.currentTimeMillis() / 1000.0).append("}");
            File accountsFile = new File(root, "accounts.json");
            java.nio.file.Files.write(accountsFile.toPath(), ("{\"version\":1,\"accounts\":[" + list + "]}\n").getBytes(java.nio.charset.StandardCharsets.UTF_8));
            server.setLogins(new LoginFlows(new StubLogins(root, stubLogins == null ? new File(root, "no-login-scripts") : stubLogins), Wire.LOGIN_SECONDS, accountsFile));
        }
        final File recorded = recordTasks;
        final AcpBroker broker = new AcpBroker(new File(root, "acp"), launcher, new SharedGate(gateFile), signedIn.isEmpty() && recorded == null ? null : new AcpBroker.Accounts() {
            @Override public Boolean signedIn(String harness) { return signedIn.isEmpty() ? null : signedIn.contains(harness) ? Boolean.TRUE : Boolean.FALSE; }

            @Override public void taskSucceeded(String harness) {
                if (recorded == null) return;
                try {
                    java.nio.file.Files.write(recorded.toPath(), (harness + "\n").getBytes(java.nio.charset.StandardCharsets.UTF_8),
                        java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
                } catch (java.io.IOException failed) { throw new IllegalStateException(failed); }
            }
        }, config, null);
        broker.start();
        server.setAcp(broker);
        // A job asks the broker to park idle adapters before it takes the gate and tells it when it is done, like JobSessions.
        StubJobRunner.yieldDevice = new java.util.function.BooleanSupplier() {
            @Override public boolean getAsBoolean() { return broker.yieldDevice(0); }
        };
        StubJobRunner.deviceFreed = new Runnable() { @Override public void run() { broker.deviceFreed(); } };
        System.out.println("listening on " + server.start(port));
        System.out.flush();
        if (exitOnStdinEof) {
            final StubAcpLauncher stubLauncher = launcher;
            Thread watch = new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        byte[] buffer = new byte[256];
                        while (System.in.read(buffer) >= 0) { /* nothing is expected on stdin; only its closing matters */ }
                    } catch (java.io.IOException ignored) {
                        // a broken pipe is the same as a closed one
                    }
                    // The broker's own orderly stop (sessions stay on disk, every adapter is stopped), at most 5 s; then the launcher's marker
                    // sweep of every adapter it started, in case the stop was cut short, at most 4 s more; then exit.
                    Thread stopper = new Thread(new Runnable() {
                        @Override public void run() {
                            try { broker.stop(); } catch (RuntimeException ignored) { /* the sweep below still runs */ }
                        }
                    }, "stdin-eof-stop");
                    stopper.setDaemon(true);
                    stopper.start();
                    try { stopper.join(5000); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
                    stubLauncher.stopAll(config.termGraceMillis, 4000);
                    System.exit(0);
                }
            }, "stdin-watch");
            watch.setDaemon(true);
            watch.start();
        }
        Thread.sleep(Long.MAX_VALUE);
    }

    private static long seconds(String text) { return (long) (Double.parseDouble(text) * 1000); }

    /**
     * The device gate shared with the job stub (StubLogins' claim/release, the stand-in of AuthLabActivity.LOCK): free if no job
     * or sign-in holds it and the gate file does not exist; idempotent for the session that holds it.
     */
    private static final class SharedGate implements AcpBroker.Gate {
        private final File busyFile;
        private String holder;

        SharedGate(File busyFile) { this.busyFile = busyFile; }

        @Override public synchronized boolean tryAcquire(String sessionId, String harness) {
            if (sessionId.equals(holder)) return true;
            if (holder != null || (busyFile != null && busyFile.exists())) return false;
            if (!StubLogins.claim("acp")) return false;
            holder = sessionId;
            return true;
        }

        @Override public synchronized void release(String sessionId) {
            if (!sessionId.equals(holder)) return;
            holder = null;
            StubLogins.release("acp");
        }
    }

    /** A page drawer for the route's tests: what BrowserHost.previewer does, without a browser. */
    private static final class FakePreviewer implements AcpPreview.Previewer {
        private final String initial;
        private final File calls;

        FakePreviewer(String initial, File calls) { this.initial = initial; this.calls = calls; }

        /** The mode now: what ROOT/preview-mode says if that file exists (a scenario changes it between taps), else the one given at start. */
        private String current() throws java.io.IOException {
            File file = new File(calls.getParentFile(), "preview-mode");
            return file.isFile() ? new String(java.nio.file.Files.readAllBytes(file.toPath()), java.nio.charset.StandardCharsets.UTF_8).trim() : initial;
        }

        private static byte[] png(int width, int height, int shade) throws java.io.IOException {
            java.awt.image.BufferedImage image = new java.awt.image.BufferedImage(width, height, java.awt.image.BufferedImage.TYPE_INT_RGB);
            for (int y = 0; y < height; y++) for (int x = 0; x < width; x++) image.setRGB(x, y, (shade * 40 + x * 3 + y * 5) & 0xffffff);
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            javax.imageio.ImageIO.write(image, "png", out);
            return out.toByteArray();
        }

        /** One tile of the mode "long": a gradient that runs on across the tiles (a seam shows as a jump), with the tile's number written large in its middle. */
        private static byte[] longTile(int width, int height, int index, int count) throws java.io.IOException {
            java.awt.image.BufferedImage image = new java.awt.image.BufferedImage(width, height, java.awt.image.BufferedImage.TYPE_INT_RGB);
            for (int y = 0; y < height; y++) {
                int whole = index * height + y, total = count * height;
                int red = 255 - whole * 200 / total, green = 120 + whole * 100 / total, blue = 80 + (whole * 150 / total);
                for (int x = 0; x < width; x++) image.setRGB(x, y, (red << 16) | (green << 8) | blue);
            }
            java.awt.Graphics2D pen = image.createGraphics();
            pen.setColor(java.awt.Color.WHITE);
            pen.setFont(new java.awt.Font(java.awt.Font.SANS_SERIF, java.awt.Font.BOLD, 72));
            pen.drawString("TILE " + (index + 1), 40, height / 2);
            pen.dispose();
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            javax.imageio.ImageIO.write(image, "png", out);
            return out.toByteArray();
        }

        private static int openFiles() { return new File("/proc/self/fd").list().length; }

        private static String sha(byte[] bytes) throws Exception {
            StringBuilder out = new StringBuilder();
            for (byte b : java.security.MessageDigest.getInstance("SHA-256").digest(bytes)) out.append(String.format("%02x", b));
            return out.toString();
        }

        private static byte[] readAll(java.io.InputStream in) throws java.io.IOException {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            for (int n; (n = in.read(buffer)) > 0; ) out.write(buffer, 0, n);
            return out.toByteArray();
        }

        /** Mode "reads": after ROOT/preview-go exists, what the page's bytes and each of some files of the folder came to, to ROOT/preview-reads.json (a sha-256, or "refused"). */
        private void reads(AcpPreview.Source source) throws Exception {
            File go = new File(calls.getParentFile(), "preview-go");
            long until = System.nanoTime() + 15_000_000_000L;
            while (!go.exists() && System.nanoTime() < until) Thread.sleep(20);
            StringBuilder out = new StringBuilder("{\"page\":\"" + sha(source.page()) + "\"");
            for (String name : new String[] {"style.css", "link.css", "hard.css", ".hidden.css", "sub/inner.css", "missing.css"}) {
                String got;
                try (java.io.InputStream in = source.open(name)) { got = sha(readAll(in)); } catch (java.io.IOException refused) { got = "refused"; }
                out.append(",\"").append(name).append("\":\"").append(got).append('"');
            }
            java.nio.file.Files.write(new File(calls.getParentFile(), "preview-reads.json").toPath(), out.append('}').toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }

        /** Mode "gate": the render is held until ROOT/preview-go exists (at most 15 s): a render that is under way while the test does something to the session. */
        private void gate() throws Exception {
            File go = new File(calls.getParentFile(), "preview-go");
            long until = System.nanoTime() + 15_000_000_000L;
            while (!go.exists() && System.nanoTime() < until) Thread.sleep(20);
        }

        /** Mode "watch": the render waits for the phone to drop the request (up to 10 s) and writes what it saw to ROOT/preview-watch: "gone" or "waited". */
        private void watch(java.util.function.BooleanSupplier phoneGone) throws Exception {
            long until = System.nanoTime() + 10_000_000_000L;
            while (!phoneGone.getAsBoolean() && System.nanoTime() < until) Thread.sleep(20);
            java.nio.file.Files.write(new File(calls.getParentFile(), "preview-watch").toPath(), (phoneGone.getAsBoolean() ? "gone" : "waited").getBytes(java.nio.charset.StandardCharsets.UTF_8));
            throw new AcpPreview.Failed(AcpPreview.Why.CANCELLED, "the phone stopped waiting");
        }

        /** Mode "fds": 200 files opened and closed, then 20 opened and left open (the broker closes them when the call ends); the open descriptors of this process before, after the 200 and with the 20, to ROOT/preview-fds.json. */
        private void descriptors(AcpPreview.Source source) throws Exception {
            int before = openFiles();
            for (int i = 0; i < 200; i++) try (java.io.InputStream in = source.open("style.css")) { readAll(in); }
            int closed = openFiles();
            java.io.InputStream[] held = new java.io.InputStream[20];
            for (int i = 0; i < held.length; i++) held[i] = source.open("style.css");
            java.nio.file.Files.write(new File(calls.getParentFile(), "preview-fds.json").toPath(),
                ("{\"before\":" + before + ",\"closed\":" + closed + ",\"held\":" + openFiles() + "}").getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }

        @Override public AcpPreview.Page render(String sessionId, AcpPreview.Source source, long deadlineNanos, java.util.function.BooleanSupplier phoneGone) throws AcpPreview.Failed {
            try {
                final String mode = current();
                java.nio.file.Files.write(calls.toPath(), (sessionId + " " + source.folderName() + " " + source.relative() + "\n").getBytes(java.nio.charset.StandardCharsets.UTF_8),
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
                java.nio.file.Files.write(new File(calls.getParentFile(), "preview-open.log").toPath(), (openFiles() + "\n").getBytes(java.nio.charset.StandardCharsets.UTF_8),
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND); // the open descriptors at the start of every call
                if (mode.equals("reads")) reads(source);
                if (mode.equals("gate")) gate();
                if (mode.equals("watch")) watch(phoneGone);
                if (mode.equals("fds")) descriptors(source);
                switch (mode) {
                    case "busy": throw new AcpPreview.Failed(AcpPreview.Why.BUSY, "busy");
                    case "timeout": throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "timeout");
                    case "unavailable": throw new AcpPreview.Failed(AcpPreview.Why.UNAVAILABLE, "no engine");
                    case "fail": throw new AcpPreview.Failed(AcpPreview.Why.FAILED, "The page did not load.");
                    case "bomb": throw new IllegalStateException("broken");
                    case "slow":
                        while (System.nanoTime() - deadlineNanos < 0) Thread.sleep(20);
                        throw new AcpPreview.Failed(AcpPreview.Why.TIMEOUT, "late");
                    case "hold": Thread.sleep(2000); break;
                    default: break;
                }
                AcpPreview.Page page = new AcpPreview.Page();
                page.title = "A fake page";
                if (mode.equals("long")) { // four tiles of one tall page, as the app's browser draws them: the phone shows them as one picture
                    page.width = 390;
                    page.tiles = new java.util.ArrayList<byte[]>();
                    page.heights = new int[4];
                    for (int i = 0; i < 4; i++) { page.tiles.add(longTile(390, 700, i, 4)); page.heights[i] = 700; }
                    page.text = "Hello from the fake page \u00e9\n";
                    return page;
                }
                page.width = 16;
                int count = mode.equals("many") ? 10 : mode.equals("ok") || mode.equals("gate") || mode.equals("hold") || mode.equals("cut") || mode.equals("notext") || mode.equals("textcut") ? 2 : 1;
                page.tiles = new java.util.ArrayList<byte[]>();
                page.heights = new int[count];
                for (int i = 0; i < count; i++) {
                    page.tiles.add(mode.equals("big") ? new byte[(int) AcpPreview.MAX_TILE_BYTES + 1] : png(16, 24, i + 1));
                    page.heights[i] = 24;
                }
                page.text = mode.equals("notext") ? "" : "Hello from the fake page \u00e9\n"; // an svg's text is dropped by the broker, not here
                page.pageCut = mode.equals("cut");
                page.textCut = mode.equals("textcut");
                return page;
            } catch (AcpPreview.Failed | RuntimeException passed) {
                throw passed;
            } catch (Exception broken) {
                throw new IllegalStateException(broken);
            }
        }
    }

    /**
     * The live view's host for the route's tests: what BrowserHost.live does, without a WebView. State lives in this process only. Every end of a hold is told to the broker once, with
     * its reason (as AcpBrowserLive.Released says): a lapse by its lease or its limit (a timer and every call look), a release by the holder or the revocation at another phone's attach ("user"),
     * the session's end. A release by a phone that does not hold the page ends nothing and tells nothing. A tap is taken only on the page's current version (409 stale_frame).
     */
    private static final class FakeBrowser implements AcpBrowserLive {
        private static final int WIDTH = 780, HEIGHT = 1688, CSS_WIDTH = 390, CSS_HEIGHT = 844;

        private static final class Page {
            int inputs, focus; // focus: 0 nothing, 1 a plain text field, 2 a password field
            double tapX = -1, tapY = -1;
            long version = 1;
            String url = "https://fake.example/page.html", title = "Fake page";
            long lastModified = -1, lastLength = -1;
            String holder, name;
            long heldMillis, leaseUntil;
            byte[] jpeg;
            long jpegVersion;
        }

        private final String mode;
        private final File sessions, calls;
        private final long leaseMillis, limitMillis, holdMillis;
        private final java.util.Map<String, Page> pages = new java.util.HashMap<String, Page>();
        private volatile Released listener;
        /** Mode shared: the session whose page the one browser has open. */
        private String sharedOwner;

        FakeBrowser(String mode, File sessions, File calls, long leaseMillis, long limitMillis, long holdMillis) {
            if (!mode.equals("always") && !mode.equals("nopage") && !mode.equals("slowhold") && !mode.equals("shared")) throw new IllegalArgumentException("--browser " + mode);
            System.setProperty("java.awt.headless", "true");
            this.mode = mode; this.sessions = sessions; this.calls = calls; this.leaseMillis = leaseMillis; this.limitMillis = limitMillis; this.holdMillis = holdMillis;
            java.util.concurrent.ScheduledThreadPoolExecutor timer = new java.util.concurrent.ScheduledThreadPoolExecutor(1, new java.util.concurrent.ThreadFactory() {
                @Override public Thread newThread(Runnable task) { Thread thread = new Thread(task, "fake-browser-lapse"); thread.setDaemon(true); return thread; }
            });
            timer.scheduleWithFixedDelay(new Runnable() { @Override public void run() { try { sweep(); } catch (RuntimeException ignored) { /* the next sweep tries again */ } } }, 50, 50, java.util.concurrent.TimeUnit.MILLISECONDS);
        }

        @Override public void listen(Released released) { this.listener = released; }

        private boolean exists(String id) {
            return mode.equals("always") || mode.equals("shared") || new File(sessions, id + "/work/page.html").isFile() || new File(sessions, id + "/page.html").isFile();
        }

        private File pageFile(String id) {
            File work = new File(sessions, id + "/work/page.html");
            if (work.isFile()) return work;
            File flat = new File(sessions, id + "/page.html");
            return flat.isFile() ? flat : null;
        }

        private void syncMeta(String id, Page page) {
            File file = pageFile(id);
            if (file == null) return;
            long mtime = file.lastModified(), length = file.length();
            if (mtime == page.lastModified && length == page.lastLength) return;
            page.lastModified = mtime;
            page.lastLength = length;
            String nextUrl = "https://fake.example/page.html";
            String nextTitle = "Fake page";
            try {
                byte[] raw = java.nio.file.Files.readAllBytes(file.toPath());
                String html = new String(raw, 0, Math.min(raw.length, 4096), java.nio.charset.StandardCharsets.UTF_8);
                java.util.regex.Matcher urlMatch = java.util.regex.Pattern.compile("<!--\\s*url:\\s*(\\S+)\\s*-->").matcher(html);
                if (urlMatch.find()) nextUrl = urlMatch.group(1);
                java.util.regex.Matcher titleMatch = java.util.regex.Pattern.compile("<title>(.*?)</title>", java.util.regex.Pattern.CASE_INSENSITIVE | java.util.regex.Pattern.DOTALL).matcher(html);
                if (titleMatch.find()) nextTitle = titleMatch.group(1).trim();
            } catch (java.io.IOException ignored) { }
            if (!nextUrl.equals(page.url) || !nextTitle.equals(page.title)) {
                page.url = nextUrl;
                page.title = nextTitle;
                page.version++;
            }
        }

        private Page open(String id) throws Failed {
            if (mode.equals("nopage") || !exists(id)) throw new Failed(404, "no_page", "the agent has no page open");
            if (mode.equals("shared") && !id.equals(sharedOwner)) { pages.clear(); sharedOwner = id; } // the browser serves one session at a time: its page is reset for the next
            Page page = pages.get(id);
            if (page == null) { page = new Page(); pages.put(id, page); }
            syncMeta(id, page);
            return page;
        }

        private State stateOf(Page page) {
            State state = new State();
            state.version = page.version;
            state.url = page.url;
            state.title = page.title;
            if (page.holder == null) return state;
            state.state = "held";
            state.holderClient = page.holder; state.holderName = page.name;
            state.holderSince = page.heldMillis / 1000.0;
            state.leaseExpires = Math.min(page.leaseUntil, page.heldMillis + limitMillis) / 1000.0;
            return state;
        }

        /** Ends the holds whose lease or limit has run out and tells the broker, outside this object's lock. */
        private void sweep() {
            java.util.List<String[]> gone = new java.util.ArrayList<String[]>();
            long now = System.currentTimeMillis();
            synchronized (this) {
                for (java.util.Map.Entry<String, Page> entry : pages.entrySet()) {
                    Page page = entry.getValue();
                    if (page.holder == null) continue;
                    String why = now - page.heldMillis >= limitMillis ? "limit" : now >= page.leaseUntil ? "lease" : null;
                    if (why == null) continue;
                    gone.add(new String[] {entry.getKey(), page.holder, why});
                    page.holder = null; page.name = null;
                }
            }
            Released ear = listener;
            if (ear != null) for (String[] one : gone) ear.released(one[0], one[1], one[2]);
        }

        private synchronized void record(String call, String session, String client, String type, Double x, Double y, Double dx, Double dy, String key, Integer textLength) {
            java.util.Map<String, Object> line = AcpJson.object("call", call, "session", session, "client", client, "type", type, "x", x, "y", y, "dx", dx, "dy", dy, "key", key, "text_len", textLength);
            try {
                java.nio.file.Files.write(calls.toPath(), (AcpJson.write(line) + "\n").getBytes(java.nio.charset.StandardCharsets.UTF_8),
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
            } catch (java.io.IOException failed) {
                throw new IllegalStateException(failed);
            }
        }

        @Override public State state(String sessionId) {
            // no sweep here: the broker reads this under the session's lock, and the lapse's report takes that lock; the timer reports within 50 ms
            if (!exists(sessionId)) return null;
            synchronized (this) {
                if (mode.equals("shared") && !sessionId.equals(sharedOwner)) return null;
                Page page = pages.get(sessionId);
                if (page == null) { page = new Page(); pages.put(sessionId, page); }
                syncMeta(sessionId, page);
                return stateOf(page);
            }
        }

        @Override public Frame frame(String sessionId, long since, String client) throws Failed {
            sweep();
            record("frame", sessionId, client, null, null, null, null, null, null, null);
            synchronized (this) {
                Page page = open(sessionId);
                if (client != null && client.equals(page.holder)) page.leaseUntil = System.currentTimeMillis() + leaseMillis;
                Frame frame = new Frame();
                frame.version = page.version;
                frame.state = stateOf(page);
                if (since == page.version) { frame.unchanged = true; return frame; }
                try {
                    frame.jpeg = picture(page);
                } catch (java.io.IOException broken) {
                    throw new IllegalStateException(broken);
                }
                frame.width = WIDTH; frame.height = HEIGHT; frame.cssWidth = CSS_WIDTH; frame.cssHeight = CSS_HEIGHT;
                frame.url = page.url; frame.title = page.title;
                frame.editable = page.focus == 1; frame.password = page.focus == 2;
                return frame;
            }
        }

        @Override public State hold(String sessionId, String client, String name, long deadlineNanos) throws Failed {
            sweep();
            record("hold", sessionId, client, null, null, null, null, null, null, null);
            synchronized (this) { open(sessionId); }
            if (mode.equals("slowhold")) { // an agent call under way
                long end = System.nanoTime() + holdMillis * 1_000_000L;
                try {
                    while (System.nanoTime() - end < 0) {
                        if (System.nanoTime() - deadlineNanos >= 0) throw new Failed(504, "busy_agent", "the agent's call under way did not end in time");
                        Thread.sleep(20);
                    }
                } catch (InterruptedException stop) {
                    Thread.currentThread().interrupt();
                    throw new Failed(504, "busy_agent", "the agent's call under way did not end in time");
                }
            }
            sweep();
            synchronized (this) {
                Page page = open(sessionId);
                long now = System.currentTimeMillis();
                if (page.holder != null && !page.holder.equals(client)) throw new Failed(409, "held", "another phone holds the page");
                if (page.holder == null) { page.holder = client; page.name = name; page.heldMillis = now; }
                page.leaseUntil = now + leaseMillis;
                return stateOf(page);
            }
        }

        @Override public State release(String sessionId, String client) throws Failed {
            record("release", sessionId, client, null, null, null, null, null, null, null);
            State state;
            boolean held;
            synchronized (this) {
                if (mode.equals("shared") && !sessionId.equals(sharedOwner)) { // no page of this session: idempotent, and the page open is another session's, whose address and title are not for this one
                    Page none = new Page();
                    none.url = ""; none.title = "";
                    return stateOf(none);
                }
                Page page = open(sessionId);
                held = client.equals(page.holder);
                if (held) { page.holder = null; page.name = null; }
                state = stateOf(page);
            }
            Released ear = listener;
            if (held && ear != null) ear.released(sessionId, client, "user"); // outside the lock, like a lapse; a lapse that won the race already took the hold, so exactly one of the two tells
            return state;
        }

        @Override public long input(String sessionId, String client, Input input, long deadlineNanos) throws Failed {
            sweep();
            boolean tap = input.type.equals("tap"), scroll = input.type.equals("scroll");
            record("input", sessionId, client, input.type, tap || scroll ? input.x : null, tap || scroll ? input.y : null, scroll ? input.dx : null, scroll ? input.dy : null,
                input.key, input.text == null ? null : Integer.valueOf(input.text.length()));
            synchronized (this) {
                Page page = open(sessionId);
                if (!client.equals(page.holder)) throw new Failed(409, "not_held", "this phone does not hold the page");
                page.leaseUntil = System.currentTimeMillis() + leaseMillis;
                if (tap && input.version != page.version) throw new Failed(409, "stale_frame", "The page changed. Wait for the new picture and tap again.");
                if (page.focus == 2 && ("text".equals(input.type) || "Enter".equals(input.key)))
                    throw new Failed(400, "bad_input", "the browser does not type into or submit password fields");
                if (page.focus == 0 && "text".equals(input.type))
                    throw new Failed(400, "bad_input", "no text field is focused on the page");
                page.inputs++;
                page.version++;
                if (tap) {
                    page.tapX = input.x; page.tapY = input.y;
                    page.focus = input.y >= 0.45 && input.y <= 0.55 ? 2 : input.y >= 0.30 && input.y <= 0.40 ? 1 : 0;
                }
                return page.version;
            }
        }

        @Override public void ended(String sessionId) {
            String holder = null;
            synchronized (this) {
                Page page = pages.remove(sessionId);
                if (page != null) holder = page.holder;
            }
            Released ear = listener;
            if (holder != null && ear != null) ear.released(sessionId, holder, "ended");
        }

        /** The page as a picture: grey-green by version, one square per input taken (at most 50), the two fields (the focused one drawn darker), a red dot at the last tap and the count as text when the JVM has fonts. */
        private byte[] picture(Page page) throws java.io.IOException {
            if (page.jpeg != null && page.jpegVersion == page.version) return page.jpeg;
            java.awt.image.BufferedImage image = new java.awt.image.BufferedImage(WIDTH, HEIGHT, java.awt.image.BufferedImage.TYPE_INT_RGB);
            java.awt.Graphics2D pen = image.createGraphics();
            try {
                pen.setColor(new java.awt.Color(java.awt.Color.HSBtoRGB((page.version % 20) / 20f, 0.15f, 0.95f)));
                pen.fillRect(0, 0, WIDTH, HEIGHT);
                pen.setColor(java.awt.Color.DARK_GRAY);
                for (int i = 0; i < Math.min(page.inputs, 50); i++) pen.fillRect(10 + i * 15, 20, 12, 30);
                field(pen, 0.30, 0.40, page.focus == 1, new java.awt.Color(190, 215, 255));
                field(pen, 0.45, 0.55, page.focus == 2, new java.awt.Color(255, 235, 170));
                if (page.tapX >= 0) {
                    pen.setColor(java.awt.Color.RED);
                    pen.fillOval((int) (page.tapX * WIDTH) - 20, (int) (page.tapY * HEIGHT) - 20, 40, 40);
                }
                try {
                    pen.setColor(java.awt.Color.BLACK);
                    pen.setFont(new java.awt.Font(java.awt.Font.SANS_SERIF, java.awt.Font.BOLD, 40));
                    pen.drawString("inputs " + page.inputs, 10, 100);
                } catch (RuntimeException | LinkageError noFonts) {
                    // the squares above carry the count
                }
            } finally {
                pen.dispose();
            }
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            javax.imageio.ImageIO.write(image, "jpeg", out);
            page.jpeg = out.toByteArray();
            page.jpegVersion = page.version;
            return page.jpeg;
        }

        private static void field(java.awt.Graphics2D pen, double from, double to, boolean focused, java.awt.Color fill) {
            int top = (int) (from * HEIGHT), height = (int) ((to - from) * HEIGHT);
            pen.setColor(fill);
            pen.fillRect(40, top, WIDTH - 80, height);
            pen.setColor(focused ? java.awt.Color.BLACK : java.awt.Color.GRAY);
            pen.setStroke(new java.awt.BasicStroke(focused ? 8 : 2));
            pen.drawRect(40, top, WIDTH - 80, height);
        }
    }
}
