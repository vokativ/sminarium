package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * A scripted fake harness for the sign-in tests (tests/test_logins.py): LoginFlows as the app has it, with this Launcher
 * in place of SessionRunner. Each sign-in runs `sh SCRIPTS/<harness>.<action>.sh` (action login or status; the file is read
 * when the sign-in starts, so a test can rewrite it between calls) in a private session directory
 * ROOT/logins/&lt;n&gt;-&lt;harness&gt;-&lt;action&gt;/ (mode 0700, files 0600) that holds what SessionRunner's does:
 *
 *     input       bytes appended here (the pasted text) are written to the script's stdin; emptied when the session ends
 *     output.log  the script's output through the app's own Redactor
 *     screen.txt  output.log without terminal escapes
 *     status.json state, exit code, links and device codes seen, screen_tail
 *
 * so the echo test can list which files hold a pasted sentinel. The script's environment has LOGIN_ACTION and
 * LOGIN_PROVIDER. Conventions of this stub: exit code 87 means "the sign-in store could not be opened" (storeFailed).
 * The gate of the app's one session is claim/release: a login refuses to start while a job runs (Busy) and StubJobRunner's
 * prepare() waits (null) while a login runs, like JobSessions.
 */
final class StubLogins implements LoginFlows.Launcher {
    private static final Pattern URL = Pattern.compile("https://[A-Za-z0-9._~:/?#\\[\\]@!$&'()*+,;=%-]+");
    private static final Pattern DEVICE_CODE = Pattern.compile("\\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\\b");
    private static final Object GATE = new Object();
    private static String holder;

    private final File root, scripts;
    private int count;

    StubLogins(File root, File scripts) { this.root = new File(root, "logins"); this.scripts = scripts; }

    /** The one-session gate: true if the caller now holds it. */
    static boolean claim(String who) {
        synchronized (GATE) {
            if (holder != null) return false;
            holder = who;
            return true;
        }
    }

    static void release(String who) {
        synchronized (GATE) { if (who.equals(holder)) holder = null; }
    }

    @Override public LoginFlows.Session launch(String harness, String provider, String action, int timeoutSeconds) throws IOException, LoginFlows.Busy {
        File script = new File(scripts, harness + "." + action + ".sh");
        if (!script.isFile()) throw new IOException("no script for " + harness + " " + action);
        if (!claim("login")) throw new LoginFlows.Busy();
        try {
            int n;
            synchronized (this) { n = ++count; }
            Files.createDirectories(root.toPath());
            Fake fake = new Fake(new File(root, n + "-" + harness + "-" + action), script, harness, provider, action, timeoutSeconds);
            Thread thread = new Thread(fake::run, "stub-login-" + n);
            thread.setDaemon(true);
            thread.start();
            return fake;
        } catch (IOException | RuntimeException error) {
            release("login");
            throw error;
        }
    }

    /** Tasks of an agent: the number in SCRIPTS/tasks-<harness> (absent: none). A test writes it; stopTasks removes it, as Stop ends the turn. */
    @Override public int tasks(String harness) {
        try {
            File file = new File(scripts, "tasks-" + harness);
            return file.isFile() ? Integer.parseInt(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).trim()) : 0;
        } catch (IOException | NumberFormatException broken) {
            return 0;
        }
    }

    /** Appends the agent to SCRIPTS/stopped.log (so a test sees who was stopped, and that no other agent was), then removes its tasks file unless SCRIPTS/stop-fails exists. */
    @Override public boolean stopTasks(String harness) {
        try {
            Files.write(new File(scripts, "stopped.log").toPath(), (harness + "\n").getBytes(StandardCharsets.UTF_8), StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            if (new File(scripts, "stop-fails").exists()) return false;
            Files.deleteIfExists(new File(scripts, "tasks-" + harness).toPath());
            return true;
        } catch (IOException broken) {
            return false;
        }
    }

    private static final class Fake implements LoginFlows.Session {
        private final File dir, input, output, screen, status, script;
        private final String harness, provider, action;
        private final long timeoutMillis;
        private final Redactor.Stream redactor = new Redactor.Stream();
        private final ByteArrayOutputStream captured = new ByteArrayOutputStream();
        private volatile List<String> links = new ArrayList<>(), codes = new ArrayList<>();
        /** Mistral Vibe's login link from LoginLinkChannel (the real class), in memory only: not in status.json, screen.txt or output.log. */
        private volatile String channelLink;
        /** ROOT/login-link/&lt;session&gt;, for the vibe login only (SessionRunner: files/login-link/&lt;id&gt;); null otherwise. */
        private final File linkFile;
        private volatile boolean ended, cancelled, timedOut;
        private volatile Integer exit;
        private Process process;

        Fake(File dir, File script, String harness, String provider, String action, int timeoutSeconds) throws IOException {
            this.dir = dir; this.script = script; this.harness = harness; this.provider = provider; this.action = action;
            timeoutMillis = timeoutSeconds * 1000L;
            Files.createDirectories(dir.toPath(), PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rwx------")));
            input = new File(dir, "input"); output = new File(dir, "output.log");
            screen = new File(dir, "screen.txt"); status = new File(dir, "status.json");
            for (File file : new File[] {input, output, screen, status}) {
                Files.createFile(file.toPath(), PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            }
            linkFile = harness.equals("vibe") && action.equals("login") ? LoginLinkChannel.file(new File(dir.getParentFile().getParentFile(), "login-link"), dir.getName()) : null;
            if (linkFile != null) Files.createDirectories(linkFile.getParentFile().toPath());
        }

        @Override public List<String> links() {
            List<String> all = new ArrayList<>();
            if (channelLink != null) all.add(channelLink);
            all.addAll(links);
            return all;
        }

        /** As SessionRunner.takeLoginLink: the first valid link is kept, the file is deleted as soon as it was read. */
        private void takeLink() {
            if (linkFile == null || channelLink != null) return;
            String link = LoginLinkChannel.take(linkFile);
            if (link != null) channelLink = link;
        }
        @Override public List<String> codes() { return codes; }
        @Override public boolean ended() { return ended; }
        @Override public Integer exit() { return exit; }
        @Override public boolean timedOut() { return timedOut; }
        @Override public boolean cancelled() { return cancelled; }
        @Override public boolean storeFailed() { return exit != null && exit == 87; }
        @Override public void cancel() { cancelled = true; }

        private final Object inputLock = new Object();
        private volatile boolean inputClosed;

        /** Appends exactly this text (LoginFlows adds the flow's submit key). */
        @Override public void send(String text) throws IOException {
            synchronized (inputLock) {
                if (inputClosed || ended()) throw new IOException("session input is closed");
                try (OutputStream out = Files.newOutputStream(input.toPath(), StandardOpenOption.APPEND)) {
                    out.write(text.getBytes(StandardCharsets.UTF_8));
                }
            }
        }

        private volatile AgyLogin agyEnd;
        private volatile boolean stopAfterLogin;

        @Override public boolean signedIn() { return agyEnd != null && agyEnd.done(); }
        /** A sign-out script says so by creating the file "removed" or "leftover" in its session directory (SessionRunner: signout_removed, signout_residue). */
        @Override public boolean removed() { return new File(dir, "removed").exists(); }
        @Override public boolean started() { return new File(dir, "started").exists() || removed() || leftover(); }
        @Override public boolean leftover() { return new File(dir, "leftover").exists(); }

        void run() {
            try {
                ProcessBuilder builder = new ProcessBuilder("sh", script.getAbsolutePath()).directory(dir).redirectErrorStream(true);
                builder.environment().put("LOGIN_ACTION", action);
                builder.environment().put("LOGIN_PROVIDER", provider == null ? "" : provider);
                if (linkFile != null) builder.environment().put(LoginLinkChannel.ENV, linkFile.getAbsolutePath());
                process = builder.start();
                Thread reader = new Thread(this::pump, "stub-login-output");
                reader.start();
                OutputStream stdin = process.getOutputStream();
                long offset = 0, deadline = System.nanoTime() + timeoutMillis * 1_000_000L;
                boolean stopping = false;
                // Antigravity's sign-in stays open after it worked (R3-03): the same AgyLogin as SessionRunner's, with short times, watching the fake's agy-token file.
                File agyToken = new File(dir, "agy-token");
                if (harness.equals("agy") && action.equals("login")) agyEnd = new AgyLogin(System.currentTimeMillis() - 1000, agyToken.lastModified(), 300, 300, 2000);
                while (process.isAlive()) {
                    try { offset = forward(stdin, offset); } catch (IOException closed) { /* the script ended while we wrote */ }
                    if (agyEnd != null) {
                        AgyLogin.Step step = agyEnd.next(System.currentTimeMillis(), agyToken.lastModified());
                        if (step == AgyLogin.Step.INTERRUPT) {
                            try { stdin.write(AgyLogin.INTERRUPT.getBytes(StandardCharsets.US_ASCII)); stdin.flush(); } catch (IOException closed) { /* it left after the first */ }
                        } else if (step == AgyLogin.Step.STOP) stopAfterLogin = true;
                    }
                    if (!stopping && (cancelled || stopAfterLogin || System.nanoTime() > deadline)) {
                        stopping = true;
                        timedOut = !cancelled && !stopAfterLogin;
                        process.descendants().forEach(ProcessHandle::destroyForcibly);
                        process.destroyForcibly();
                    }
                    takeLink();
                    Thread.sleep(50);
                }
                reader.join(5000);
                exit = process.exitValue();
            } catch (Exception error) {
                exit = null;
            } finally {
                synchronized (inputLock) {
                    inputClosed = true;
                    try { Files.write(input.toPath(), new byte[0]); } catch (IOException ignored) { }
                }
                takeLink(); // the final read, as SessionRunner's last refresh()
                LoginLinkChannel.clear(linkFile); // also when the script was killed
                try { writeStatus("exited"); } catch (IOException ignored) { }
                ended = true;
                release("login");
            }
        }

        private long forward(OutputStream stdin, long offset) throws IOException {
            long length = input.length();
            if (length <= offset) return offset;
            try (RandomAccessFile file = new RandomAccessFile(input, "r")) {
                file.seek(offset);
                byte[] bytes = new byte[(int) Math.min(length - offset, 65536)];
                file.readFully(bytes);
                stdin.write(bytes);
                stdin.flush();
                return offset + bytes.length;
            }
        }

        private void pump() {
            byte[] buffer = new byte[4096];
            try (InputStream in = process.getInputStream(); OutputStream log = Files.newOutputStream(output.toPath(), StandardOpenOption.APPEND)) {
                int n;
                while ((n = in.read(buffer)) > 0) {
                    keep(log, redactor.feed(buffer, n));
                    refresh();
                }
                keep(log, redactor.finish());
                refresh();
            } catch (IOException ignored) { }
        }

        private void keep(OutputStream log, byte[] bytes) throws IOException {
            if (bytes.length == 0) return;
            log.write(bytes);
            log.flush();
            synchronized (captured) { captured.write(bytes, 0, bytes.length); }
        }

        /** screen.txt and the link and code lists, rebuilt from everything captured, as SessionRunner.refresh() does. */
        private void refresh() throws IOException {
            takeLink();
            String text;
            synchronized (captured) { text = new String(captured.toByteArray(), StandardCharsets.UTF_8); }
            String plain = Redactor.ESCAPES.matcher(text).replaceAll("\n").replace("\r", "\n").replaceAll("\n{3,}", "\n\n");
            Files.write(screen.toPath(), plain.getBytes(StandardCharsets.UTF_8));
            Set<String> urls = new LinkedHashSet<>(), found = new LinkedHashSet<>();
            Matcher m = URL.matcher(text + "\n" + plain);
            while (m.find()) urls.add(m.group().replaceAll("[).,]+$", ""));
            Matcher c = DEVICE_CODE.matcher(plain);
            while (c.find()) found.add(c.group());
            links = new ArrayList<>(urls);
            codes = new ArrayList<>(found);
            writeStatus("running", plain);
        }

        private void writeStatus(String state) throws IOException {
            writeStatus(state, new String(Files.readAllBytes(screen.toPath()), StandardCharsets.UTF_8));
        }

        private synchronized void writeStatus(String state, String plain) throws IOException {
            StringBuilder json = new StringBuilder("{\"id\":\"").append(dir.getName()).append("\",\"harness\":\"").append(harness)
                .append("\",\"action\":\"").append(action).append("\",\"state\":\"").append(state).append("\",\"exit_code\":")
                .append(exit).append(",\"links\":").append(Json.write(links)).append(",\"device_codes\":")
                .append(Json.write(codes)).append(",\"screen_tail\":")
                .append(Json.write(plain.length() > 3000 ? plain.substring(plain.length() - 3000) : plain)).append("}\n");
            Files.write(status.toPath(), json.toString().getBytes(StandardCharsets.UTF_8));
        }
    }
}
