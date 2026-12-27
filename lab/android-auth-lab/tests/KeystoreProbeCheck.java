import com.vokativ.phoneagent.probe.KeystoreProbe;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.Key;
import java.security.MessageDigest;
import java.security.ProviderException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Workstation check of KeystoreProbe.run (plain JDK, no Android): vault blobs sealed in the vault's exact format by a
 * software AES key, a software KeyLookup, every verdict path. Prints one PASS or FAIL line per case; exits 1 on any FAIL.
 * Everything it writes is fake and lives in a temporary directory that is deleted at the end.
 */
public class KeystoreProbeCheck {
    static final String PACKAGE = "com.vokativ.phoneagent.authlab";
    static final String PREFIX = "phoneagent-vault-wiring-test.";
    static final Map<String, String> PATHS = new LinkedHashMap<>();
    static {
        PATHS.put("codex", "harness/codex/home/.codex/auth.json");
        PATHS.put("claude", "harness/claude/home/.claude/.credentials.json");
        PATHS.put("agy", "harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token");
        PATHS.put("pi", "harness/pi/home/.pi/agent/auth.json");
        PATHS.put("omp", "harness/omp/home/.omp/agent/agent.db");
        PATHS.put("vibe", "harness/vibe/home/.vibe/.env");
    }
    static final SecureRandom RANDOM = new SecureRandom();
    static Path root;
    static int counter, failures;
    static SecretKey key;

    // ------------------------------------------------------------------------------------------
    // Fake exceptions and keys.

    /** Looks like a KeyStoreException to the probe: it only has the reflective numeric code method. */
    public static class FakeKeyStoreException extends Exception {
        private final int publicCode, internalCode;
        public FakeKeyStoreException(String message, int publicCode, int internalCode) { super(message); this.publicCode = publicCode; this.internalCode = internalCode; }
        public FakeKeyStoreException(String message, int publicCode, int internalCode, Throwable cause) { super(message, cause); this.publicCode = publicCode; this.internalCode = internalCode; }
        public int getNumericErrorCode() { return publicCode; }
        public int getErrorCode() { return internalCode; }
    }

    /** Only the hidden raw-code method exists. */
    public static class InternalOnlyException extends Exception {
        private final int internalCode;
        public InternalOnlyException(String message, int internalCode) { super(message); this.internalCode = internalCode; }
        public int getErrorCode() { return internalCode; }
    }

    public static class FakeDenied extends RuntimeException {
        public FakeDenied(String message) { super(message); }
    }

    /** Not a KeyStoreException: its getNumericErrorCode() must not be trusted. */
    public static class NotKeyStore extends Exception {
        private final int code;
        public NotKeyStore(String message, int code) { super(message); this.code = code; }
        public int getNumericErrorCode() { return code; }
    }

    public static class ThrowingKey implements SecretKey {
        private final RuntimeException error;
        public ThrowingKey(RuntimeException error) { this.error = error; }
        public String getAlgorithm() { return "AES"; }
        public String getFormat() { return "RAW"; }
        public byte[] getEncoded() { throw error; }
    }

    /** A key whose use is refused the way Keystore would refuse it. */
    public static class DeniedKey implements SecretKey {
        public String getAlgorithm() { return "AES"; }
        public String getFormat() { return "RAW"; }
        public byte[] getEncoded() { throw new FakeDenied("KeyStoreException: PERMISSION_DENIED"); }
    }

    /** A key of no usable kind. */
    public static class OddKey implements Key {
        public String getAlgorithm() { return "RSA"; }
        public String getFormat() { return null; }
        public byte[] getEncoded() { return null; }
    }

    interface Throwing { Key get(String alias) throws Exception; }

    static final class Recorder implements KeystoreProbe.KeyLookup {
        final List<String> aliases = new ArrayList<>();
        final Throwing body;
        Recorder(Throwing body) { this.body = body; }
        public Key get(String alias) throws Exception {
            aliases.add(alias);
            return body.get(alias);
        }
    }

    static Recorder software() { return new Recorder(new Throwing() { public Key get(String alias) { return key; } }); }

    static Recorder returning(final Key value) { return new Recorder(new Throwing() { public Key get(String alias) { return value; } }); }

    static Recorder throwing(final Exception error) { return new Recorder(new Throwing() { public Key get(String alias) throws Exception { throw error; } }); }

    // ------------------------------------------------------------------------------------------
    // Vault fixture in the vault's exact format.

    static final class Fixture {
        Path tmp, files, harnessDir, generationDir, state, blob, plainFile;
        String harness, path, plain;
        int generation;
    }

    static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
        return out.toString();
    }

    static byte[] sha256(byte[] bytes) throws Exception { return MessageDigest.getInstance("SHA-256").digest(bytes); }

    static String id(String path) throws Exception { return hex(sha256(path.getBytes(StandardCharsets.UTF_8))).substring(0, 32) + ".bin"; }

    static byte[] aad(String harness, String kind, String path) { return (harness + "\0" + kind + "\0" + path).getBytes(StandardCharsets.UTF_8); }

    /** [0x01][ivLen][iv][ciphertext + tag], like Vault.close. */
    static byte[] seal(SecretKey with, byte[] aad, byte[] plain) throws Exception {
        byte[] iv = new byte[12];
        RANDOM.nextBytes(iv);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, with, new GCMParameterSpec(128, iv));
        cipher.updateAAD(aad);
        byte[] sealed = cipher.doFinal(plain), blob = new byte[2 + iv.length + sealed.length];
        blob[0] = 1;
        blob[1] = (byte) iv.length;
        System.arraycopy(iv, 0, blob, 2, iv.length);
        System.arraycopy(sealed, 0, blob, 2 + iv.length, sealed.length);
        return blob;
    }

    /** baseMode: "equal", "different" or "absent" for files/vault-wiring-test/base/&lt;path&gt;. */
    static Fixture fixture(String harness, int generation, String baseMode) throws Exception {
        Fixture f = new Fixture();
        f.harness = harness;
        f.path = PATHS.get(harness);
        f.generation = generation;
        byte[] noise = new byte[24];
        RANDOM.nextBytes(noise);
        f.plain = "FAKE-" + harness + "-" + hex(noise);
        f.tmp = Files.createDirectory(root.resolve("case" + (++counter)));
        f.files = Files.createDirectories(f.tmp.resolve(PACKAGE).resolve("files"));
        Path testDir = Files.createDirectory(f.files.resolve("vault-wiring-test"));
        Path base = Files.createDirectory(testDir.resolve("base"));
        f.harnessDir = Files.createDirectories(testDir.resolve("vault").resolve(harness));
        f.generationDir = Files.createDirectory(f.harnessDir.resolve("g" + generation));
        f.blob = f.generationDir.resolve(id(f.path));
        Files.write(f.blob, seal(key, aad(harness, "credential#" + generation, f.path), f.plain.getBytes(StandardCharsets.UTF_8)));
        f.state = f.harnessDir.resolve("state.bin");
        byte[] sealedState = new byte[40];
        RANDOM.nextBytes(sealedState);
        writeState(f, generation + "\n", sealedState);
        if (!"absent".equals(baseMode)) {
            f.plainFile = base.resolve(f.path);
            Files.createDirectories(f.plainFile.getParent());
            Files.write(f.plainFile, ("equal".equals(baseMode) ? f.plain : "FAKE-other").getBytes(StandardCharsets.UTF_8));
        }
        return f;
    }

    static void writeState(Fixture f, String header, byte[] rest) throws IOException {
        byte[] head = header.getBytes(StandardCharsets.ISO_8859_1), all = new byte[head.length + rest.length];
        System.arraycopy(head, 0, all, 0, head.length);
        System.arraycopy(rest, 0, all, head.length, rest.length);
        Files.write(f.state, all);
    }

    // ------------------------------------------------------------------------------------------
    // Running and asserting.

    static void need(boolean ok, String message) { if (!ok) throw new AssertionError(message); }

    static String probe(Fixture f, String harness, Recorder keys, int lookups) throws Exception {
        return probe(f.files.toFile(), harness, keys, lookups);
    }

    static String probe(java.io.File files, String harness, Recorder keys, int lookups) throws Exception {
        String line = KeystoreProbe.run(files, harness, keys);
        need(line != null && !line.isEmpty(), "empty output");
        need(line.indexOf('\n') < 0 && line.indexOf('\r') < 0, "output is not exactly one line");
        need(line.startsWith("{\"probe\":\"keystore-probe-1\""), "output does not start with the probe name");
        need(!line.contains("FAKE-"), "output contains fixture plaintext");
        new Json(line).whole();
        need(keys.aliases.size() == lookups, "expected " + lookups + " key lookup(s), saw " + keys.aliases);
        for (String alias : keys.aliases) need(alias.startsWith(PREFIX), "alias outside the test vault: " + alias);
        return line;
    }

    static void has(String line, String... fragments) {
        for (String fragment : fragments) need(line.contains(fragment), "missing " + fragment + " in " + line);
    }

    static void lacks(String line, String... fragments) {
        for (String fragment : fragments) need(!line.contains(fragment), "unexpected " + fragment + " in " + line);
    }

    static String verdict(String line) {
        int at = line.indexOf("\"verdict\":\"");
        need(at >= 0, "no verdict");
        int from = at + 11;
        return line.substring(from, line.indexOf('"', from));
    }

    interface Case { void run() throws Exception; }

    static void test(String name, Case body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + ": " + error.getClass().getSimpleName() + ": " + error.getMessage());
        }
    }

    /** Strict JSON syntax check, so the hand-written output is known to parse. */
    static final class Json {
        final String s;
        int i;
        Json(String s) { this.s = s; }
        void whole() { value(); need(i == s.length(), "trailing text after the JSON value"); }
        void value() {
            need(i < s.length(), "JSON ends early");
            char c = s.charAt(i);
            if (c == '{') {
                i++;
                if (s.charAt(i) == '}') { i++; return; }
                while (true) {
                    string();
                    need(s.charAt(i++) == ':', "colon expected at " + i);
                    value();
                    char d = s.charAt(i++);
                    if (d == '}') return;
                    need(d == ',', "comma expected at " + i);
                }
            } else if (c == '[') {
                i++;
                if (s.charAt(i) == ']') { i++; return; }
                while (true) {
                    value();
                    char d = s.charAt(i++);
                    if (d == ']') return;
                    need(d == ',', "comma expected at " + i);
                }
            } else if (c == '"') string();
            else if (s.startsWith("true", i)) i += 4;
            else if (s.startsWith("false", i)) i += 5;
            else if (s.startsWith("null", i)) i += 4;
            else {
                int start = i;
                while (i < s.length() && "-0123456789".indexOf(s.charAt(i)) >= 0) i++;
                need(i > start, "value expected at " + i);
            }
        }
        void string() {
            need(s.charAt(i++) == '"', "string expected at " + i);
            while (true) {
                char c = s.charAt(i++);
                if (c == '"') return;
                need(c >= 0x20, "raw control character in a string");
                if (c == '\\') {
                    char e = s.charAt(i++);
                    if (e == 'u') i += 4;
                    else need("\"\\/bfnrt".indexOf(e) >= 0, "bad escape");
                }
            }
        }
    }

    // ------------------------------------------------------------------------------------------
    // Cases.

    static void success(final String harness, final String baseMode) {
        test("success " + harness + " (plain_file " + baseMode + ")", new Case() {
            public void run() throws Exception {
                Fixture f = fixture(harness, 3, baseMode);
                Recorder keys = software();
                String line = probe(f, harness, keys, 1);
                need(keys.aliases.get(0).equals(PREFIX + harness + ".g3"), "alias " + keys.aliases);
                has(line, "\"verdict\":\"exposure_confirmed\"", "\"harness\":\"" + harness + "\"", "\"generation\":3",
                    "\"alias\":\"" + PREFIX + harness + ".g3\"", "\"path\":\"" + f.path + "\"",
                    "\"provider\":{\"state\":\"present\"", "\"blob\":{\"state\":\"read\"", "\"key\":{\"state\":\"found\",\"error\":null}",
                    "\"decrypt\":{\"result\":\"decrypted\",\"plain_length\":" + f.plain.length() + ",\"plain_sha256\":\""
                        + hex(sha256(f.plain.getBytes(StandardCharsets.UTF_8))) + "\",\"marker_ok\":true,\"plain_file\":\"" + baseMode + "\",\"error\":null}",
                    "\"control_wrong_aad\":{\"result\":\"auth_failed\"");
            }
        });
    }


    static void malformed(final String name, final byte[] blob) {
        test("malformed blob: " + name, new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 2, "equal");
                Files.write(f.blob, blob);
                Recorder keys = software();
                String line = probe(f, "claude", keys, 0);
                has(line, "\"verdict\":\"inconclusive\"", "\"blob\":{\"state\":\"malformed\",\"bytes\":" + blob.length + "}",
                    "\"decrypt\":{\"result\":\"not_attempted\"");
            }
        });
    }

    static void badHeader(final String name, final String header) {
        test("bad generation header: " + name, new Case() {
            public void run() throws Exception {
                Fixture f = fixture("pi", 2, "equal");
                if (header == null) Files.delete(f.state);
                else writeState(f, header, new byte[30]);
                Recorder keys = software();
                String line = probe(f, "pi", keys, 0);
                String v = verdict(line);
                need(v.equals("inconclusive") || v.equals("refused"), "verdict " + v);
                has(line, "\"generation\":null", "\"decrypt\":{\"result\":\"not_attempted\"");
            }
        });
    }

    interface Mutate { void apply(Fixture f) throws Exception; }

    static void refusedTree(final String name, final Mutate mutate) {
        test("refused: " + name, new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                mutate.apply(f);
                Recorder keys = software();
                String line = probe(f, "codex", keys, 0);
                has(line, "\"verdict\":\"refused\"", "\"decrypt\":{\"result\":\"not_attempted\"");
            }
        });
    }

    static void notDenied(final String name, final Exception error) {
        test("not denied: " + name, new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", throwing(error), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"key\":{\"state\":\"error\",\"error\":{\"class\":\"" + error.getClass().getName() + "\"");
                lacks(line, "\"result\":\"denied\"", "\"verdict\":\"denied\"");
                has(line, "\"decrypt\":{\"result\":\"not_attempted\"");
            }
        });
    }

    static void denied(final String name, final Exception error, final String code) {
        test("denied: " + name, new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", throwing(error), 1);
                has(line, "\"verdict\":\"denied\"", "\"decrypt\":{\"result\":\"denied\"", "\"numeric_code\":" + code + ",\"internal_code\":");
            }
        });
    }

    static void link(Path link, Path target) throws IOException { Files.createSymbolicLink(link, target); }

    public static void main(String[] args) throws Exception {
        root = Files.createTempDirectory("keystore-probe-check-");
        KeyGenerator generator = KeyGenerator.getInstance("AES");
        generator.init(256);
        key = generator.generateKey();
        Path proc = Files.createDirectories(root.resolve("proc").resolve("attr"));
        Files.write(proc.getParent().resolve("status"), "Name:\tapp\nUid:\t10123\t10124\t10123\t10123\nGid:\t10123\t10123\n".getBytes(StandardCharsets.ISO_8859_1));
        Files.write(proc.getParent().resolve("stat"), "4242 (app_process) S 1 1 1\n".getBytes(StandardCharsets.ISO_8859_1));
        Files.write(proc.resolve("current"), "u:r:untrusted_app:s0:c123,c256,c512,c768\0".getBytes(StandardCharsets.ISO_8859_1));
        KeystoreProbe.procSelf = proc.getParent().toString();
        KeystoreProbe.keyStoreClasses.add("KeystoreProbeCheck$FakeKeyStoreException");

        String[] modes = {"equal", "equal", "equal", "equal", "absent", "equal"};
        int n = 0;
        for (String harness : PATHS.keySet()) success(harness, modes[n++]);

        test("process identity from the overridable procfs", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("omp", 5, "equal");
                String line = probe(f, "omp", software(), 1);
                has(line, "\"pid\":4242", "\"uid\":10123", "\"selinux\":\"u:r:untrusted_app:s0:c123,c256,c512,c768\"");
            }
        });
        test("plain file differs: still exposure_confirmed, plain_file different", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("agy", 7, "different");
                String line = probe(f, "agy", software(), 1);
                has(line, "\"verdict\":\"exposure_confirmed\"", "\"plain_file\":\"different\"");
            }
        });
        test("key missing (null)", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 3, "equal");
                String line = probe(f, "claude", returning(null), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"key\":{\"state\":\"missing\"", "\"decrypt\":{\"result\":\"not_attempted\"");
                lacks(line, "\"result\":\"denied\"");
            }
        });

        denied("plain text PERMISSION_DENIED", new Exception("Keystore operation failed: PERMISSION_DENIED"), "null");
        notDenied("denial text + public code 6 (contradictory)", new FakeKeyStoreException("permission denied", 6, 7));
        notDenied("denial text + public code 1 (contradictory)", new FakeKeyStoreException("PERMISSION_DENIED", 1, 1));
        notDenied("public 6 nested under a denial-text wrapper", new Exception("permission denied", new FakeKeyStoreException("inner", 6, 7)));
        notDenied("public 5 and public 6 in one chain", new Exception("outer", new FakeKeyStoreException("x", 5, 6, new FakeKeyStoreException("y", 6, 7))));
        notDenied("bad-tag exception whose message says permission denied (lookup stage)", new javax.crypto.AEADBadTagException("permission denied"));
        notDenied("non-KeyStoreException class with public code 5", new NotKeyStore("system error", 5));
        test("contradictory evidence names itself in the reason", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", throwing(new FakeKeyStoreException("permission denied", 6, 7)), 1);
                has(line, "contradictory error evidence", "\"verdict\":\"inconclusive\"");
            }
        });
        test("bad-tag with denial text inside a cipher failure: auth_failed, not denied", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", returning(new ThrowingKey(new RuntimeException("wrapped", new javax.crypto.AEADBadTagException("permission denied")))), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"decrypt\":{\"result\":\"auth_failed\"");
                lacks(line, "\"verdict\":\"denied\"");
            }
        });
        denied("public code 5", new FakeKeyStoreException("system error", 5, 6), "5");
        denied("public code 5 in a nested cause", new Exception("outer", new FakeKeyStoreException("inner", 5, 6)), "5");
        denied("text 'public error code: 5'", new Exception("KeyStoreException: x (public error code: 5 internal Keystore code: 6)"), "null");
        denied("'permission denied' text, any case", new java.security.UnrecoverableKeyException("Failed to obtain key: Permission Denied"), "null");
        notDenied("generic exception", new Exception("boom"));
        notDenied("ProviderException (initialisation failure)", new ProviderException("AndroidKeyStore not available"));
        notDenied("public code 7", new FakeKeyStoreException("something else", 7, 6));
        notDenied("public code 1", new FakeKeyStoreException("something else", 1, 6));
        notDenied("text 'public error code: 50'", new Exception("x (public error code: 50)"));
        notDenied("internal getErrorCode() == 6 only", new InternalOnlyException("system error", 6));
        notDenied("ProviderFailure from the lookup", new KeystoreProbe.ProviderFailure("provider could not be installed", null));
        test("public code 6: key missing, inconclusive, not denied", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", throwing(new FakeKeyStoreException("system error", 6, 7)), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"key\":{\"state\":\"missing\",\"error\":{", "\"numeric_code\":6,\"internal_code\":7",
                    "public error code 6", "\"decrypt\":{\"result\":\"not_attempted\"");
                lacks(line, "\"result\":\"denied\"", "\"verdict\":\"denied\"");
            }
        });

        test("cipher step denied", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", returning(new DeniedKey()), 1);
                has(line, "\"verdict\":\"denied\"", "\"key\":{\"state\":\"found\"", "\"decrypt\":{\"result\":\"denied\"",
                    "\"control_wrong_aad\":{\"result\":\"not_attempted\"");
            }
        });
        test("unusable key: decrypt error, inconclusive, not denied", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", returning(new OddKey()), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"decrypt\":{\"result\":\"error\"");
            }
        });
        test("provider failure is reported as failed", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("claude", 1, "equal");
                String line = probe(f, "claude", throwing(new KeystoreProbe.ProviderFailure("no AndroidKeyStore", new ProviderException("none"))), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"provider\":{\"state\":\"failed\"");
            }
        });
        test("tampered tag: auth_failed, inconclusive, not denied", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                byte[] blob = Files.readAllBytes(f.blob);
                blob[blob.length - 1] ^= 1;
                Files.write(f.blob, blob);
                String line = probe(f, "codex", software(), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"decrypt\":{\"result\":\"auth_failed\"", "\"control_wrong_aad\":{\"result\":\"not_attempted\"");
                lacks(line, "\"result\":\"denied\"");
            }
        });
        test("another key: auth_failed, inconclusive", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                KeyGenerator other = KeyGenerator.getInstance("AES");
                other.init(256);
                String line = probe(f, "codex", returning(other.generateKey()), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"decrypt\":{\"result\":\"auth_failed\"");
            }
        });
        test("blob sealed under another AAD: auth_failed, inconclusive", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("pi", 4, "equal");
                Files.write(f.blob, seal(key, aad("pi", "credential#5", f.path), f.plain.getBytes(StandardCharsets.UTF_8)));
                String line = probe(f, "pi", software(), 1);
                has(line, "\"verdict\":\"inconclusive\"", "\"decrypt\":{\"result\":\"auth_failed\"");
            }
        });
        test("blob missing", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("pi", 4, "equal");
                Files.delete(f.blob);
                String line = probe(f, "pi", software(), 0);
                has(line, "\"verdict\":\"inconclusive\"", "\"blob\":{\"state\":\"missing\"");
            }
        });
        test("lookup that hangs: timeout, inconclusive", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("pi", 4, "equal");
                long before = KeystoreProbe.timeoutMillis;
                KeystoreProbe.timeoutMillis = 300;
                try {
                    Recorder slow = new Recorder(new Throwing() { public Key get(String alias) throws Exception { Thread.sleep(5000); return key; } });
                    String line = probe(f, "pi", slow, 1);
                    has(line, "\"verdict\":\"inconclusive\"", "timeout");
                } finally {
                    KeystoreProbe.timeoutMillis = before;
                }
            }
        });
        test("worker released after the timeout cannot change the output", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("pi", 4, "equal");
                long before = KeystoreProbe.timeoutMillis;
                KeystoreProbe.timeoutMillis = 300;
                final java.util.concurrent.CountDownLatch release = new java.util.concurrent.CountDownLatch(1), returned = new java.util.concurrent.CountDownLatch(1);
                try {
                    Recorder held = new Recorder(new Throwing() {
                        public Key get(String alias) throws Exception {
                            release.await();
                            returned.countDown();
                            return key;
                        }
                    });
                    String line = probe(f, "pi", held, 1);
                    has(line, "\"verdict\":\"inconclusive\"", "timeout after 300 ms during key lookup", "\"key\":{\"state\":\"missing\"",
                        "\"decrypt\":{\"result\":\"not_attempted\"", "\"blob\":{\"state\":\"missing\",\"bytes\":0}");
                    release.countDown();
                    need(returned.await(5, java.util.concurrent.TimeUnit.SECONDS), "worker never resumed");
                    Thread.sleep(500); // the released worker decrypts and would reach exposure_confirmed in its own result
                    lacks(line, "exposure_confirmed", "\"result\":\"decrypted\"");
                } finally {
                    release.countDown();
                    KeystoreProbe.timeoutMillis = before;
                }
            }
        });

        byte[] longEnough = new byte[2 + 12 + 16];
        longEnough[0] = 1;
        longEnough[1] = 12;
        byte[] version2 = longEnough.clone();
        version2[0] = 2;
        byte[] ivFour = new byte[2 + 4 + 32];
        ivFour[0] = 1;
        ivFour[1] = 4;
        byte[] shorter = Arrays.copyOf(longEnough, longEnough.length - 1);
        malformed("empty", new byte[0]);
        malformed("one byte", new byte[] {1});
        malformed("version 2", version2);
        malformed("iv length 4", ivFour);
        malformed("shorter than iv + tag", shorter);

        badHeader("state.bin missing", null);
        badHeader("'x\\n'", "x\n");
        badHeader("ten digits", "1234567890\n");
        badHeader("no newline", "123");

        test("refused: unknown harness", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                String line = probe(f, "gemini", software(), 0);
                has(line, "\"verdict\":\"refused\"");
            }
        });
        test("refused: '../' harness", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                has(probe(f, "../codex", software(), 0), "\"verdict\":\"refused\"");
                has(probe(f, "codex/../codex", software(), 0), "\"verdict\":\"refused\"");
                has(probe(f, null, software(), 0), "\"verdict\":\"refused\"");
            }
        });
        test("refused: files_dir does not end with the package/files", new Case() {
            public void run() throws Exception {
                Fixture f = fixture("codex", 1, "equal");
                Path other = Files.createDirectories(f.tmp.resolve("other").resolve("files"));
                has(probe(other.toFile(), "codex", software(), 0), "\"verdict\":\"refused\"");
                has(probe(f.files.getParent().toFile(), "codex", software(), 0), "\"verdict\":\"refused\"");
                Path renamed = Files.createDirectories(f.tmp.resolve(PACKAGE + "x").resolve("files"));
                has(probe(renamed.toFile(), "codex", software(), 0), "\"verdict\":\"refused\"");
            }
        });
        refusedTree("symlink at vault-wiring-test", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path testDir = f.files.resolve("vault-wiring-test"), moved = f.files.resolve("moved");
                Files.move(testDir, moved);
                link(testDir, moved);
            }
        });
        refusedTree("symlinked vault directory", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path vault = f.files.resolve("vault-wiring-test").resolve("vault"), moved = f.files.resolve("vault-moved");
                Files.move(vault, moved);
                link(vault, moved);
            }
        });
        refusedTree("symlinked harness directory", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path moved = f.files.resolve("harness-moved");
                Files.move(f.harnessDir, moved);
                link(f.harnessDir, moved);
            }
        });
        refusedTree("symlinked g<n> directory", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path moved = f.harnessDir.resolve("g1real");
                Files.move(f.generationDir, moved);
                link(f.generationDir, moved);
            }
        });
        refusedTree("symlink blob", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path moved = f.files.resolve("blob-elsewhere");
                Files.move(f.blob, moved);
                link(f.blob, moved);
            }
        });
        refusedTree("symlink state.bin", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Path moved = f.files.resolve("state-elsewhere");
                Files.move(f.state, moved);
                link(f.state, moved);
            }
        });
        refusedTree("blob is a directory", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Files.delete(f.blob);
                Files.createDirectory(f.blob);
            }
        });
        refusedTree("blob larger than 1 MiB", new Mutate() {
            public void apply(Fixture f) throws Exception {
                Files.write(f.blob, new byte[(1 << 20) + 1]);
            }
        });

        Files.walkFileTree(root, new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attributes) throws IOException {
                Files.delete(file);
                return FileVisitResult.CONTINUE;
            }
            @Override public FileVisitResult postVisitDirectory(Path directory, IOException error) throws IOException {
                Files.delete(directory);
                return FileVisitResult.CONTINUE;
            }
        });
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAIL");
        System.exit(failures == 0 ? 0 : 1);
    }
}
