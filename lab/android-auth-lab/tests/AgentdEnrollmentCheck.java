package com.vokativ.phoneagent.authlab;

import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.check;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.expect;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.get;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.status;

import com.vokativ.phoneagent.authlab.PhoneLinkCheck.AgentdStub;
import com.vokativ.phoneagent.authlab.PhoneLinkCheck.Body;
import com.vokativ.phoneagent.authlab.PhoneLinkCheck.Fixture;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Workstation checks of the app's enrollment client (src/AgentdEnrollment.java, docs/ACP.md section 12) against the stub agentd of
 * PhoneLinkCheck, which plays the enrollment rules: a code compared in constant time, five wrong codes void the offer, expiry, one
 * token answered once. Run by tests/test_phone_link.py with the source directory as its argument (for the log-call scan); one line per
 * check, "PASS name" or "FAIL name" and a tab and the reason.
 */
public final class AgentdEnrollmentCheck {
    static final String CODE = "ABCD2345WXYZ";
    static String sourceDirectory;

    static File temporary(String name) throws IOException { return new File(Files.createTempDirectory(name).toFile(), "linuxmode"); }

    /** Enrolls once against a fresh offer and returns the token the stub issued for the id. */
    static String enrollOnce(AgentdStub agentd, AgentdEnrollment enrollment) throws IOException {
        agentd.openOffer(CODE, 60_000);
        String id = enrollment.enroll(CODE, "Test phone");
        String issued = agentd.issued.get(id);
        expect(issued != null, "the stub issued no token for " + id);
        return issued;
    }

    static AgentdEnrollment.EnrollmentException refused(AgentdEnrollment enrollment, String code) {
        try {
            enrollment.enroll(code, "Test phone");
        } catch (AgentdEnrollment.EnrollmentException expected) {
            return expected;
        }
        throw new AssertionError("the enrollment must have been refused");
    }

    static String[] files(File directory) { String[] names = directory.list(); if (names == null) names = new String[0]; Arrays.sort(names); return names; }

    /** Nothing in {@code text} may hold a code or a token. */
    static void noSecret(String text, String... secrets) {
        for (String secret : secrets) if (secret != null && !secret.isEmpty()) expect(!text.contains(secret), "a secret appeared in: " + text);
    }

    public static void main(String[] args) throws Exception {
        sourceDirectory = args.length > 0 ? args[0] : null;

        check("a right code enrolls: the token agentd issued is stored owner-only in an owner-only directory, no temporary file remains, and the code is normalised", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-ok");
                AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                expect(!enrollment.enrolled() && enrollment.token() == null, "not enrolled at the start");
                agentd.openOffer(CODE, 60_000);
                String id = enrollment.enroll("abcd-2345 wxyz", "Pixel 9 \u00e9\nname");
                String issued = agentd.issued.get(id);
                expect(issued != null && enrollment.token().equals(issued) && enrollment.enrolled(), "the stored token is the issued one");
                expect(Arrays.equals(files(dir), new String[] {"agentd-token"}), "only the token file: " + Arrays.toString(files(dir)));
                expect(new String(Files.readAllBytes(new File(dir, "agentd-token").toPath()), StandardCharsets.UTF_8).equals(issued + "\n"), "the file holds the token and a newline");
                expect(Files.getPosixFilePermissions(new File(dir, "agentd-token").toPath()).equals(PosixFilePermissions.fromString("rw-------")), "file mode " + Files.getPosixFilePermissions(new File(dir, "agentd-token").toPath()));
                expect(Files.getPosixFilePermissions(dir.toPath()).equals(PosixFilePermissions.fromString("rwx------")), "directory mode " + Files.getPosixFilePermissions(dir.toPath()));
                String head = agentd.heads.get(0), body = new String(agentd.bodies.get(0), StandardCharsets.UTF_8);
                expect(head.startsWith("POST /v1/enroll HTTP/1.0\r\n") && !head.toLowerCase().contains("authorization"), "an unauthenticated POST /v1/enroll: " + head);
                Map<?, ?> sent = (Map<?, ?>) Json.parse(body);
                expect(CODE.equals(sent.get("code")) && sent.size() == 2, "the code is sent upper case, without spaces and dashes: " + body);
                expect(String.valueOf(sent.get("name")).equals("Pixel 9 \u00e9 name"), "a name without control characters: " + sent.get("name"));
                // a second enrollment replaces the token
                String second = enrollOnce(agentd, enrollment);
                expect(!second.equals(issued) && enrollment.token().equals(second), "the new token replaces the old one");
            } finally { agentd.close(); }
        } });

        check("a wrong code gets a plain message with neither the code nor a token in it, stores nothing, and leaves an earlier token alone", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-wrong");
                AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                agentd.openOffer(CODE, 60_000);
                AgentdEnrollment.EnrollmentException failed = refused(enrollment, "ZZZZ9999ZZZZ");
                expect(failed.reason == AgentdEnrollment.Reason.BAD_CODE, "reason " + failed.reason);
                noSecret(failed.getMessage() + failed, "ZZZZ9999ZZZZ", CODE);
                expect(!enrollment.enrolled() && !dir.exists(), "nothing is stored (not even the directory)");
                String earlier = enrollOnce(agentd, enrollment);
                agentd.openOffer(CODE, 60_000);
                expect(refused(enrollment, "ZZZZ9999ZZZZ").reason == AgentdEnrollment.Reason.BAD_CODE, "wrong again");
                expect(earlier.equals(enrollment.token()), "the earlier token is untouched");
            } finally { agentd.close(); }
        } });

        check("five wrong codes void the offer: the right code then says no enrollment is open; an expired offer and no offer say the same", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                AgentdEnrollment enrollment = new AgentdEnrollment(temporary("enroll-void"), agentd.port());
                agentd.openOffer(CODE, 60_000);
                for (int i = 0; i < 5; i++) expect(refused(enrollment, "ZZZZ999" + i + "ZZZZ").reason == AgentdEnrollment.Reason.BAD_CODE, "wrong code " + i);
                AgentdEnrollment.EnrollmentException voided = refused(enrollment, CODE);
                expect(voided.reason == AgentdEnrollment.Reason.NO_OFFER && voided.getMessage().contains("agentd-enroll"), "voided: " + voided.getMessage());
                agentd.openOffer(CODE, 60_000);
                agentd.skewMillis = 61_000; // the offer has expired
                expect(refused(enrollment, CODE).reason == AgentdEnrollment.Reason.NO_OFFER, "expired");
                agentd.skewMillis = 0;
                expect(refused(enrollment, CODE).reason == AgentdEnrollment.Reason.NO_OFFER, "no offer");
                expect(!enrollment.enrolled(), "nothing stored");
            } finally { agentd.close(); }
        } });

        check("a code that cannot be one is refused before anything is sent", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                AgentdEnrollment enrollment = new AgentdEnrollment(temporary("enroll-input"), agentd.port());
                agentd.openOffer(CODE, 60_000);
                for (String bad : new String[] {null, "", "   ", "short", "has!bang123456", "\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9", new String(new char[40]).replace('\0', 'A')}) {
                    AgentdEnrollment.EnrollmentException failed = refused(enrollment, bad);
                    expect(failed.reason == AgentdEnrollment.Reason.BAD_INPUT, "reason " + failed.reason + " for " + bad);
                    if (bad != null && !bad.trim().isEmpty()) noSecret(failed.getMessage(), bad);
                }
                expect(agentd.heads.isEmpty(), "nothing was sent to agentd");
            } finally { agentd.close(); }
        } });

        check("an answer that is not a good token (not JSON, no token, a token that is not a header value, a bad id, a bad status, a cut or oversized reply) stores nothing and leaves an earlier token", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-bad");
                AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                String earlier = enrollOnce(agentd, enrollment);
                String[] modes = {"not_json", "array", "no_token", "no_id", "token_number", "short_token", "space_token", "newline_token", "long_token", "bad_id", "status_500", "status_302",
                    "cut_short", "no_header", "not_http", "huge"};
                for (String mode : modes) {
                    agentd.enrollMode = mode;
                    AgentdEnrollment.EnrollmentException failed = refused(enrollment, CODE);
                    expect(failed.reason == AgentdEnrollment.Reason.UNEXPECTED, mode + ": reason " + failed.reason + " " + failed.getMessage());
                    expect(earlier.equals(enrollment.token()), mode + ": the earlier token changed");
                    expect(Arrays.equals(files(dir), new String[] {"agentd-token"}), mode + ": files " + Arrays.toString(files(dir)));
                    noSecret(failed.getMessage(), CODE, "0123456789abcdef0123456789abcdef", "X-Evil");
                }
                agentd.enrollMode = null;
                // and with nothing stored before: nothing appears
                File fresh = temporary("enroll-bad-fresh");
                AgentdEnrollment none = new AgentdEnrollment(fresh, agentd.port());
                agentd.enrollMode = "newline_token";
                refused(none, CODE);
                expect(!none.enrolled() && !fresh.exists(), "nothing stored, no directory made");
            } finally { agentd.close(); }
        } });

        check("agentd not running or silent: a plain message that names the port and nothing else, and a silent agentd is given up on at the read timeout", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                AgentdEnrollment silent = new AgentdEnrollment(temporary("enroll-silent"), agentd.port());
                silent.readMillis = 500;
                agentd.enrollMode = "silent";
                long start = System.nanoTime();
                AgentdEnrollment.EnrollmentException quiet = refused(silent, CODE);
                long took = (System.nanoTime() - start) / 1_000_000;
                expect(quiet.reason == AgentdEnrollment.Reason.UNREACHABLE && took < 4000, "silent: " + quiet.reason + " after " + took + " ms");
                // Not running: a port that is held but never listens (a freed port can be taken by another process, which then accepts and
                // goes silent, and the enrollment waits for its read timeout instead of being refused).
                AgentdEnrollment.EnrollmentException down;
                int port;
                try (PhoneLinkCheck.PortHold hold = PhoneLinkCheck.PortHold.refusing()) {
                    port = hold.port;
                    down = refused(new AgentdEnrollment(temporary("enroll-down"), port), CODE);
                }
                expect(down.reason == AgentdEnrollment.Reason.UNREACHABLE && down.getMessage().contains(String.valueOf(port)), "down: " + down.getMessage());
                noSecret(down.getMessage() + quiet.getMessage(), CODE);
            } finally { agentd.close(); }
        } });

        check("the token is replaced atomically: a reader that polls while 60 enrollments run never sees a missing, empty or partial token, and a stale loose temporary file is not reused", new Body() { @Override public void run() throws Exception {
            final AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-atomic");
                final AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                enrollOnce(agentd, enrollment);
                // a crash left a world-readable temporary file with junk in it
                File stale = new File(dir, "agentd-token.tmp");
                Files.write(stale.toPath(), "junk".getBytes(StandardCharsets.UTF_8));
                Files.setPosixFilePermissions(stale.toPath(), PosixFilePermissions.fromString("rw-r--r--"));
                final AtomicBoolean stop = new AtomicBoolean();
                final AtomicInteger bad = new AtomicInteger(), reads = new AtomicInteger();
                final Set<String> seen = java.util.Collections.synchronizedSet(new HashSet<String>());
                Thread reader = new Thread(new Runnable() { @Override public void run() {
                    while (!stop.get()) {
                        String token = enrollment.token();
                        reads.incrementAndGet();
                        if (token == null) bad.incrementAndGet(); else seen.add(token);
                    }
                } }, "reader");
                reader.start();
                for (int i = 0; i < 60; i++) enrollOnce(agentd, enrollment);
                stop.set(true);
                reader.join(5000);
                expect(bad.get() == 0, "the reader saw " + bad.get() + " unusable reads in " + reads.get());
                expect(agentd.issued.values().containsAll(seen), "the reader saw a token agentd never issued");
                expect(Arrays.equals(files(dir), new String[] {"agentd-token"}), "files: " + Arrays.toString(files(dir)));
                expect(Files.getPosixFilePermissions(new File(dir, "agentd-token").toPath()).equals(PosixFilePermissions.fromString("rw-------")), "mode after replacement");
                System.out.println("INFO atomic replace: " + reads.get() + " reads, " + seen.size() + " distinct tokens seen");
            } finally { agentd.close(); }
        } });

        check("when the token cannot be saved the answer is a storage error, no temporary file is left and the earlier token stays (the new one is lost: agentd issued it once)", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-store");
                AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                String earlier = enrollOnce(agentd, enrollment);
                // a file where the directory should be
                File blocked = new File(temporary("enroll-blocked").getParentFile(), "linuxmode");
                Files.write(blocked.toPath(), "x".getBytes(StandardCharsets.UTF_8));
                agentd.openOffer(CODE, 60_000);
                AgentdEnrollment.EnrollmentException failed = refused(new AgentdEnrollment(blocked, agentd.port()), CODE);
                expect(failed.reason == AgentdEnrollment.Reason.STORAGE, "a file in the directory's place: " + failed.reason);
                noSecret(failed.getMessage() + failed, CODE);
                // The store makes its own directory owner-only again before it writes, so a read-only directory cannot be used to make
                // it fail; a non-empty directory where the temporary file belongs, and one where the token file belongs, can.
                File tmp = new File(dir, "agentd-token.tmp");
                Files.createDirectory(tmp.toPath());
                Files.write(new File(tmp, "keep").toPath(), "x".getBytes(StandardCharsets.UTF_8));
                agentd.openOffer(CODE, 60_000);
                expect(refused(enrollment, CODE).reason == AgentdEnrollment.Reason.STORAGE, "a directory where the temporary file belongs");
                Files.delete(new File(tmp, "keep").toPath());
                Files.delete(tmp.toPath());
                expect(earlier.equals(enrollment.token()), "the earlier token stays");
                File other = temporary("enroll-store-2");
                AgentdEnrollment second = new AgentdEnrollment(other, agentd.port());
                File target = new File(other, "agentd-token");
                Files.createDirectories(target.toPath());
                Files.write(new File(target, "keep").toPath(), "x".getBytes(StandardCharsets.UTF_8));
                agentd.openOffer(CODE, 60_000);
                expect(refused(second, CODE).reason == AgentdEnrollment.Reason.STORAGE, "a directory where the token file belongs");
                expect(Arrays.equals(files(other), new String[] {"agentd-token"}), "no temporary file after a failed rename: " + Arrays.toString(files(other)));
                expect(!second.enrolled(), "not enrolled");
            } finally { agentd.close(); }
        } });

        check("forget removes the token and any temporary file, forgetting nothing is not an error, and a file that is not a token counts as not enrolled", new Body() { @Override public void run() throws Exception {
            AgentdStub agentd = new AgentdStub();
            try {
                File dir = temporary("enroll-forget");
                AgentdEnrollment enrollment = new AgentdEnrollment(dir, agentd.port());
                enrollment.forget(); // nothing there
                enrollOnce(agentd, enrollment);
                Files.write(new File(dir, "agentd-token.tmp").toPath(), "junk".getBytes(StandardCharsets.UTF_8));
                enrollment.forget();
                expect(!enrollment.enrolled() && files(dir).length == 0, "forgotten: " + Arrays.toString(files(dir)));
                File file = new File(dir, "agentd-token");
                for (String junk : new String[] {"", "   \n", "short", "tok en-0123456789abcdef", "tok\r\nX-Evil:1-0123456789", "\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9\u00e9",
                    new String(new char[5000]).replace('\0', 'a')}) {
                    Files.write(file.toPath(), junk.getBytes(StandardCharsets.UTF_8));
                    expect(enrollment.token() == null && !enrollment.enrolled(), "not a token: " + junk.length() + " chars");
                }
                Files.delete(file.toPath());
                Files.createDirectory(file.toPath()); // a directory in the file's place
                expect(enrollment.token() == null, "a directory is not a token");
            } finally { agentd.close(); }
        } });

        check("nothing secret in output: the code and every token stay out of standard output and error, of every exception text, and the source has no log call", new Body() { @Override public void run() throws Exception {
            PrintStream out = System.out, err = System.err;
            ByteArrayOutputStream captured = new ByteArrayOutputStream();
            PrintStream sink = new PrintStream(captured, true, "UTF-8");
            AgentdStub agentd = new AgentdStub();
            List<String> secrets = new ArrayList<>(), texts = new ArrayList<>();
            try {
                System.setOut(sink);
                System.setErr(sink);
                AgentdEnrollment enrollment = new AgentdEnrollment(temporary("enroll-quiet"), agentd.port());
                secrets.add(CODE);
                secrets.add("ZZZZ9999ZZZZ");
                secrets.add(enrollOnce(agentd, enrollment));
                for (String mode : new String[] {null, "not_json", "newline_token", "cut_short", "huge", "status_500"}) {
                    agentd.enrollMode = mode;
                    agentd.openOffer(CODE, 60_000);
                    try { enrollment.enroll(mode == null ? "ZZZZ9999ZZZZ" : CODE, "Test phone"); } catch (AgentdEnrollment.EnrollmentException failed) {
                        for (Throwable t = failed; t != null; t = t.getCause()) { texts.add(String.valueOf(t.getMessage())); texts.add(t.toString()); }
                    }
                }
                agentd.enrollMode = null;
                secrets.addAll(agentd.issued.values());
                enrollment.forget();
            } finally {
                System.setOut(out);
                System.setErr(err);
                agentd.close();
            }
            String output = new String(captured.toByteArray(), StandardCharsets.UTF_8);
            expect(output.isEmpty(), "the client printed something: " + output.length() + " bytes");
            for (String text : texts) noSecret(text, secrets.toArray(new String[0]));
            if (sourceDirectory != null) {
                String source = new String(Files.readAllBytes(new File(sourceDirectory, "AgentdEnrollment.java").toPath()), StandardCharsets.UTF_8);
                for (String forbidden : new String[] {"System.out", "System.err", "Log.", "printStackTrace", "Logger"}) expect(!source.contains(forbidden), "AgentdEnrollment.java contains " + forbidden);
                String gateway = new String(Files.readAllBytes(new File(sourceDirectory, "PhoneGateway.java").toPath()), StandardCharsets.UTF_8);
                String command = gateway.substring(gateway.indexOf("static String enrollCommand"));
                command = command.substring(0, command.indexOf("\n    }\n"));
                expect(!command.contains(".token()") && !command.contains("Log.") && !command.contains("println"), "enrollCommand must not read the token or log");
                String activity = new String(Files.readAllBytes(new File(sourceDirectory, "AuthLabActivity.java").toPath()), StandardCharsets.UTF_8);
                String block = activity.substring(activity.indexOf("if (\"enroll\".equals(action))"));
                block = block.substring(0, block.indexOf("return;"));
                for (String line : block.split("\n")) if (line.contains("Log.") || line.contains("show(")) expect(!line.contains("code") && !line.contains("token"), "a log or view line names the code or token: " + line.trim());
            }
        } });

        check("end to end: before enrollment /vm is 503 and info says enrolled false; after it the listener relays /vm with the enrolled token and info says true; a token agentd revoked gives its 401; forgetting gives 503 again", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                File dir = temporary("enroll-e2e");
                final AgentdEnrollment enrollment = new AgentdEnrollment(dir, f.agentd.port());
                final int agentdPort = f.agentd.port();
                f.listener.setVmUpstream(new PhoneListener.VmUpstream() {
                    @Override public int port() { return agentdPort; }
                    @Override public String token() { return enrollment.token(); }
                });
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("503"), "not enrolled");
                expect(f.call(f.phone, get("/gw/v1/info")).contains("\"enrolled\":false"), "info says not enrolled");
                String token = enrollOnce(f.agentd, enrollment);
                String reply = f.call(f.phone, get("/vm/v1/acp/harnesses"));
                expect(status(reply).equals("200"), "enrolled: " + reply.split("\r\n")[0]);
                expect(f.agentd.heads.get(f.agentd.heads.size() - 1).contains("Authorization: Bearer " + token + "\r\n"), "the enrolled token is what agentd sees");
                expect(f.call(f.phone, get("/gw/v1/info")).contains("\"enrolled\":true"), "info says enrolled");
                f.agentd.issued.clear(); // agentd-enroll --revoke --all
                String revoked = f.call(f.phone, get("/vm/v1/health"));
                expect(status(revoked).equals("401") && !revoked.contains(token), "revoked at agentd: " + revoked.split("\r\n")[0]);
                enrollment.forget();
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("503"), "forgotten");
                StringBuilder all = new StringBuilder();
                for (String line : f.lines) all.append(line).append('\n');
                noSecret(all.toString(), token, CODE);
            } finally { f.close(); }
        } });

        System.out.println(PhoneLinkCheck.failures == 0 ? "ALL PASS" : PhoneLinkCheck.failures + " FAILED");
        System.exit(PhoneLinkCheck.failures == 0 ? 0 : 1);
    }
}
