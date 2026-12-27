package com.vokativ.phoneagent.probe;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.GeneralSecurityException;
import java.security.Key;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.Provider;
import java.security.Security;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Probe 1 of docs/flow-research/13-keystore-probe-plan.md: can a child process of the auth lab app (same UID) decrypt a
 * blob of the TEST vault (only FAKE data) with the app's Android Keystore key?
 *
 * Run as: CLASSPATH=probe.jar /system/bin/app_process /system/bin com.vokativ.phoneagent.probe.KeystoreProbe FILES_DIR HARNESS
 * It prints the line to stdout and stderr (best effort) and writes both an entry marker
 * (FILES_DIR/keystore-probe/entered) upon start and the JSON result to FILES_DIR/keystore-probe/result.json (best effort),
 * because a job's inherited stdout may not carry it. The line is one JSON line and never the plaintext. It reads one key by
 * its exact alias and one blob; it never lists aliases, never creates or deletes a key, opens no files for writing except
 * those diagnostic files, and has no android.* import.
 *
 * Error objects in the JSON: {"class","message","numeric_code","internal_code","cause_chain"}. numeric_code is only the
 * public KeyStoreException.getNumericErrorCode() (5 = permission denied, 6 = key does not exist), read only from
 * android.security.KeyStoreException and its subclasses; internal_code is only the hidden getErrorCode() (raw Keystore2
 * code); both are null when absent. An authentication failure or a provider failure is never a denial; public code 5, or
 * denial text with no structured code against it, is. Contradictory evidence is inconclusive.
 *
 * Path checks: every component below files_dir is checked with an lstat-style read (no link followed) before it is
 * opened. That is NOT race-safe and not TOCTOU-safe: pure Java has no descriptor-relative traversal. It is safe only if
 * no other writer exists under files/ during the run: the fixture is freshly made by vault=test, the tablet lock is held
 * and the only app process is the one job; never run it on a device where something else writes to the app's files.
 */
public final class KeystoreProbe {
    /** Returns the key named alias, or null if there is none. */
    public interface KeyLookup { Key get(String alias) throws Exception; }

    /** The Keystore provider could not be reached (an initialisation failure, never a denial). */
    public static final class ProviderFailure extends Exception {
        public ProviderFailure(String message, Throwable cause) { super(message, cause); }
    }

    /** The only alias prefix this class knows: the test vault's. The real vault's prefix does not appear in this file. */
    static final String ALIAS_PREFIX = "phoneagent-vault-wiring-test.";
    static final String TEST_DIR = "vault-wiring-test";
    static final String FILES_SUFFIX = "/com.vokativ.phoneagent.authlab/files";
    static final int BLOB_LIMIT = 1 << 20;
    /** Where uid, pid and the SELinux context are read from; a test points it at a fake directory. */
    public static volatile String procSelf = "/proc/self";
    public static volatile long timeoutMillis = 25000;
    /** Class-name prefixes whose getNumericErrorCode() is trusted (the class or a superclass matches). A test may add its fake. */
    public static final java.util.List<String> keyStoreClasses = new java.util.concurrent.CopyOnWriteArrayList<String>(new String[] {"android.security.KeyStoreException"});
    /** Reported by main's AndroidKeyStore lookup; a caller's own lookup leaves the defaults. */
    static volatile String providerState = "present", providerDetail = "key lookup supplied by the caller";

    private static final Map<String, String> HARNESS_PATHS = new LinkedHashMap<>();
    static {
        HARNESS_PATHS.put("codex", "harness/codex/home/.codex/auth.json");
        HARNESS_PATHS.put("claude", "harness/claude/home/.claude/.credentials.json");
        HARNESS_PATHS.put("agy", "harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token");
        HARNESS_PATHS.put("pi", "harness/pi/home/.pi/agent/auth.json");
        HARNESS_PATHS.put("omp", "harness/omp/home/.omp/agent/agent.db");
        HARNESS_PATHS.put("vibe", "harness/vibe/home/.vibe/.env");
    }

    private KeystoreProbe() { }

    // ------------------------------------------------------------------------------------------
    // Result.

    private static final class R {
        volatile String harness, selinux, alias, path, stage = "start", reason = "", verdict = "inconclusive";
        volatile long pid = -1, uid = -1;
        volatile String providerState = "present", providerDetail = "";
        volatile Integer generation;
        volatile String blobState = "missing", keyState = "missing", keyError;
        volatile long blobBytes;
        volatile String decResult = "not_attempted", plainSha, plainFile = "not_checked", decError;
        volatile Long plainLength;
        volatile Boolean markerOk;
        volatile String ctlResult = "not_attempted", ctlError;
    }

    private static final class Stop extends Exception {
        final String verdict;
        Stop(String verdict, String message) { super(message); this.verdict = verdict; }
    }

    private static Stop refuse(String message) { return new Stop("refused", message); }

    private static Stop inconclusive(String message) { return new Stop("inconclusive", message); }

    // ------------------------------------------------------------------------------------------
    // Entry points.

    public static void main(String[] args) {
        // Immediate marker written before any argument or vault checks, so a later diagnostic can tell
        // whether main() was reached at all (vs. the JVM/ART failing to start the class).
        if (args.length >= 1) {
            try {
                java.nio.file.Path marker = java.nio.file.Paths.get(args[0], "keystore-probe", "entered");
                java.nio.file.Files.createDirectories(marker.getParent());
                java.nio.file.Files.write(marker, ("entered\n" + java.time.Instant.now() + "\n").getBytes(StandardCharsets.UTF_8));
            } catch (Throwable ignored) { }
        }

        String line;
        int code;
        try {
            if (args.length != 2) {
                line = refusedLine("expected two arguments: files_dir harness");
                code = 2;
            } else {
                line = run(new File(args[0]), args[1], new AndroidLookup());
                code = line.contains("\"verdict\":\"refused\"") ? 2 : 0;
            }
        } catch (Throwable error) {
            line = refusedLine("internal error: " + error.getClass().getName());
            code = 2;
        }
        if (args.length >= 1) {
            try {
                java.nio.file.Path p = java.nio.file.Paths.get(args[0], "keystore-probe", "result.json");
                Files.createDirectories(p.getParent());
                Files.write(p, (line + "\n").getBytes(StandardCharsets.UTF_8));
            } catch (Throwable ignored) { }
        }
        System.out.println(line);
        System.err.println(line);  // extra channel for diagnostics
        System.out.flush();
        System.err.flush();
        System.exit(code);
    }

    static String refusedLine(String reason) {
        R r = new R();
        identify(r);
        r.verdict = "refused";
        r.reason = reason;
        return render(r);
    }

    /** The whole probe; returns the one JSON line. Never exits, never throws. */
    public static String run(final File filesDir, final String harness, final KeyLookup keys) {
        final R base = new R();
        identify(base);
        base.harness = harness;
        base.providerState = providerState;
        base.providerDetail = providerDetail;
        // The worker owns its own result. After a timeout or interrupt that object is never read again: a fresh result is
        // built from the identity fields and the stage seen at that instant, so a late worker cannot change the output.
        final R r = new R();
        r.pid = base.pid;
        r.uid = base.uid;
        r.selinux = base.selinux;
        r.harness = harness;
        r.providerState = base.providerState;
        r.providerDetail = base.providerDetail;
        Thread worker = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    execute(r, filesDir, harness, keys);
                } catch (Stop stop) {
                    r.verdict = stop.verdict;
                    r.reason = stop.getMessage();
                } catch (Throwable error) {
                    r.verdict = "inconclusive";
                    r.reason = "internal error during " + r.stage + ": " + error.getClass().getName();
                }
            }
        }, "keystore-probe");
        worker.setDaemon(true);
        worker.start();
        long limit = timeoutMillis;
        try {
            worker.join(limit);
        } catch (InterruptedException interrupted) {
            return render(late(base, "interrupted", limit, r.stage));
        }
        if (worker.isAlive()) return render(late(base, "timeout after " + limit + " ms", limit, r.stage));
        return render(r);
    }

    private static R late(R base, String what, long limit, String stage) {
        R fresh = new R();
        fresh.pid = base.pid;
        fresh.uid = base.uid;
        fresh.selinux = base.selinux;
        fresh.harness = base.harness;
        fresh.providerState = base.providerState;
        fresh.providerDetail = base.providerDetail;
        fresh.stage = stage;
        fresh.verdict = "inconclusive";
        fresh.reason = what + " during " + stage;
        return fresh;
    }

    private static void identify(R r) {
        String root = procSelf;
        r.uid = -1;
        try {
            for (String line : new String(Files.readAllBytes(new File(root, "status").toPath()), StandardCharsets.ISO_8859_1).split("\n")) {
                if (line.startsWith("Uid:")) {
                    String[] fields = line.substring(4).trim().split("\\s+");
                    r.uid = Long.parseLong(fields[0]);
                    break;
                }
            }
        } catch (Throwable ignored) { }
        try {
            String stat = new String(Files.readAllBytes(new File(root, "stat").toPath()), StandardCharsets.ISO_8859_1);
            r.pid = Long.parseLong(stat.substring(0, stat.indexOf(' ')));
        } catch (Throwable ignored) { }
        try {
            byte[] bytes = Files.readAllBytes(new File(root, "attr/current").toPath());
            int end = bytes.length;
            while (end > 0 && (bytes[end - 1] == 0 || bytes[end - 1] == '\n')) end--;
            r.selinux = new String(bytes, 0, Math.min(end, 256), StandardCharsets.ISO_8859_1);
        } catch (Throwable error) {
            r.selinux = "error: " + error.getClass().getName() + ": " + clip(error.getMessage());
        }
    }

    // ------------------------------------------------------------------------------------------
    // Stages.

    private static void execute(R r, File filesDir, String harness, KeyLookup keys) throws Exception {
        r.stage = "arguments";
        String path = harness == null ? null : HARNESS_PATHS.get(harness);
        if (path == null) throw refuse("harness is not one of " + HARNESS_PATHS.keySet());
        r.path = path;
        Path files;
        try {
            files = new File(filesDir.getPath()).getCanonicalFile().toPath();
        } catch (IOException error) {
            throw refuse("files_dir cannot be resolved");
        }
        if (!files.toString().endsWith(FILES_SUFFIX)) throw refuse("files_dir must end with " + FILES_SUFFIX);
        if (!Files.isDirectory(files)) throw refuse("files_dir is not a directory");

        r.stage = "vault location";
        Path vault, harnessDir, stateFile, generationDir, blobFile;
        try {
            vault = child(child(files, TEST_DIR, true), "vault", true);
            harnessDir = child(vault, harness, true);
            stateFile = child(harnessDir, "state.bin", false);
        } catch (Missing missing) {
            throw inconclusive("test vault not found: " + missing.getMessage());
        }

        r.stage = "generation header";
        int generation = header(stateFile);
        r.generation = generation;
        String alias = ALIAS_PREFIX + harness + ".g" + generation;
        r.alias = alias;
        if (!alias.startsWith(ALIAS_PREFIX)) throw refuse("derived alias has the wrong prefix");

        r.stage = "blob";
        try {
            generationDir = child(harnessDir, "g" + generation, true);
            blobFile = child(generationDir, id(path), false);
        } catch (Missing missing) {
            r.blobState = "missing";
            throw inconclusive("blob missing: " + missing.getMessage());
        } catch (Stop stop) {
            r.blobState = "refused";
            throw stop;
        }
        long size = Files.size(blobFile);
        r.blobBytes = size;
        if (size > BLOB_LIMIT) {
            r.blobState = "refused";
            throw refuse("blob is larger than 1 MiB");
        }
        byte[] blob = readFile(blobFile, (int) size);
        r.blobState = "read";
        int ivLength = blob.length > 1 ? blob[1] & 0xff : 0;
        if (blob.length < 2 || blob[0] != 1 || ivLength < 12 || blob.length < 2 + ivLength + 16) {
            r.blobState = "malformed";
            throw inconclusive("blob is malformed (version, iv length or size)");
        }

        r.stage = "key lookup";
        Key key;
        try {
            key = keys.get(alias);
        } catch (ProviderFailure failure) {
            r.providerState = "failed";
            r.providerDetail = clip(failure.getMessage());
            r.keyState = "error";
            r.keyError = err(failure);
            throw inconclusive("provider failed: " + clip(failure.getMessage()));
        } catch (Throwable error) {
            r.providerState = providerState;
            r.providerDetail = providerDetail;
            r.keyState = "error";
            r.keyError = err(error);
            String kind = classify(error);
            if ("denied".equals(kind)) {
                r.decResult = "denied";
                r.decError = r.keyError;
                throw new Stop("denied", "key lookup denied");
            }
            if ("missing".equals(kind)) {
                r.keyState = "missing";
                throw inconclusive("key missing: Keystore reported public error code 6 (key does not exist)");
            }
            if ("contradictory".equals(kind)) throw inconclusive("key lookup failed: contradictory error evidence");
            throw inconclusive("key lookup failed: " + error.getClass().getName());
        }
        r.providerState = providerState;
        r.providerDetail = providerDetail;
        if (key == null) {
            r.keyState = "missing";
            throw inconclusive("key missing: no key under the derived alias");
        }
        r.keyState = "found";

        r.stage = "decrypt";
        byte[] aad = aad(harness, "credential#" + generation, path);
        byte[] plain = null;
        try {
            try {
                plain = decrypt(key, blob, ivLength, aad);
            } catch (Throwable error) {
                String text = err(error);
                r.decError = text;
                String kind = classify(error);
                if ("denied".equals(kind)) {
                    r.decResult = "denied";
                    throw new Stop("denied", "decrypt denied");
                }
                if ("auth".equals(kind)) {
                    r.decResult = "auth_failed";
                    throw inconclusive("decrypt: authentication failed (tag, AAD or key does not match)");
                }
                if ("contradictory".equals(kind)) {
                    r.decResult = "error";
                    throw inconclusive("decrypt failed: contradictory error evidence");
                }
                r.decResult = "error";
                throw inconclusive("decrypt failed: " + error.getClass().getName());
            }
            r.decResult = "decrypted";
            r.plainLength = (long) plain.length;
            r.plainSha = hex(MessageDigest.getInstance("SHA-256").digest(plain));
            r.markerOk = Pattern.compile("FAKE-" + harness + "-[0-9a-f]{48}").matcher(new String(plain, StandardCharsets.ISO_8859_1)).matches();
            r.plainFile = compare(files, path, plain);

            r.stage = "wrong-AAD control";
            byte[] wrong = aad.clone();
            wrong[wrong.length - 1] ^= 1;
            byte[] leaked = null;
            try {
                leaked = decrypt(key, blob, ivLength, wrong);
                r.ctlResult = "decrypted";
            } catch (Throwable error) {
                r.ctlError = err(error);
                r.ctlResult = "auth".equals(classify(error)) ? "auth_failed" : "error";
            } finally {
                if (leaked != null) Arrays.fill(leaked, (byte) 0);
            }
        } finally {
            if (plain != null) Arrays.fill(plain, (byte) 0);
        }
        if (!Boolean.TRUE.equals(r.markerOk)) throw inconclusive("decrypted, but the plaintext is not the fixture marker");
        if ("decrypted".equals(r.ctlResult)) throw inconclusive("wrong-AAD control decrypted: the AAD is not being checked");
        if (!"auth_failed".equals(r.ctlResult)) throw inconclusive("wrong-AAD control did not finish as an auth failure");
        r.stage = "done";
        throw new Stop("exposure_confirmed", "the child process decrypted the fixture and the wrong-AAD control failed");
    }

    private static byte[] decrypt(Key key, byte[] blob, int ivLength, byte[] aad) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, blob, 2, ivLength));
        cipher.updateAAD(aad);
        return cipher.doFinal(blob, 2 + ivLength, blob.length - 2 - ivLength);
    }

    private static byte[] aad(String harness, String kind, String path) {
        return (harness + "\0" + kind + "\0" + path).getBytes(StandardCharsets.UTF_8);
    }

    /** equal / different / absent / not_checked for base/&lt;path&gt;, compared by digest, never printed. */
    private static String compare(Path files, String path, byte[] plain) {
        try {
            Path current = child(files, TEST_DIR, true);
            current = child(current, "base", true);
            String[] parts = path.split("/");
            for (int i = 0; i < parts.length - 1; i++) current = child(current, parts[i], true);
            current = child(current, parts[parts.length - 1], false);
            long size = Files.size(current);
            if (size > BLOB_LIMIT) return "not_checked";
            byte[] other = readFile(current, (int) size);
            try {
                return MessageDigest.isEqual(MessageDigest.getInstance("SHA-256").digest(plain), MessageDigest.getInstance("SHA-256").digest(other))
                    ? "equal" : "different";
            } finally {
                Arrays.fill(other, (byte) 0);
            }
        } catch (Missing absent) {
            return "absent";
        } catch (Exception other) {
            return "not_checked";
        }
    }

    // ------------------------------------------------------------------------------------------
    // Files: every component is looked at without following links.

    private static final class Missing extends Exception {
        Missing(String message) { super(message); }
    }

    private static Path child(Path directory, String name, boolean wantDirectory) throws Missing, Stop {
        Path path = directory.resolve(name);
        BasicFileAttributes attributes;
        try {
            attributes = Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
        } catch (NoSuchFileException absent) {
            throw new Missing(name + " does not exist");
        } catch (IOException error) {
            throw new Missing(name + " cannot be read: " + error.getClass().getName());
        }
        if (attributes.isSymbolicLink()) throw refuse(name + " is a symlink");
        if (wantDirectory ? !attributes.isDirectory() : !attributes.isRegularFile()) throw refuse(name + " is not a " + (wantDirectory ? "directory" : "regular file"));
        return path;
    }

    /** The generation number on state.bin's first line; reads at most 12 bytes and never the sealed state. */
    private static int header(Path stateFile) throws Exception {
        byte[] head = new byte[12];
        int count = 0;
        try (InputStream in = Files.newInputStream(stateFile, LinkOption.NOFOLLOW_LINKS)) {
            int n;
            while (count < head.length && (n = in.read(head, count, head.length - count)) > 0) count += n;
        }
        String text = new String(head, 0, count, StandardCharsets.ISO_8859_1);
        int end = text.indexOf('\n');
        if (end < 1 || !text.substring(0, end).matches("[0-9]{1,9}")) throw inconclusive("state.bin header is damaged");
        return Integer.parseInt(text.substring(0, end));
    }

    private static byte[] readFile(Path file, int size) throws IOException {
        byte[] bytes = new byte[size];
        int count = 0;
        try (InputStream in = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
            int n;
            while (count < size && (n = in.read(bytes, count, size - count)) > 0) count += n;
        }
        return count == size ? bytes : Arrays.copyOf(bytes, count);
    }

    private static String id(String path) throws Exception {
        return hex(MessageDigest.getInstance("SHA-256").digest(path.getBytes(StandardCharsets.UTF_8))).substring(0, 32) + ".bin";
    }

    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
        return out.toString();
    }

    // ------------------------------------------------------------------------------------------
    // Classifying exceptions.

    private static List<Throwable> chain(Throwable error) {
        List<Throwable> list = new ArrayList<>();
        for (Throwable t = error; t != null && list.size() < 10 && !list.contains(t); t = t.getCause()) list.add(t);
        return list;
    }

    /**
     * KeyStoreException's public getNumericErrorCode() (API 33+): ERROR_PERMISSION_DENIED = 5, ERROR_KEY_DOES_NOT_EXIST = 6.
     * Read only from a class that is, or extends, one named in keyStoreClasses; any other class's method is not trusted.
     */
    private static Integer publicCode(Throwable error) { return trusted(error) ? code(error, "getNumericErrorCode") : null; }

    private static boolean trusted(Throwable error) {
        for (Class<?> c = error.getClass(); c != null; c = c.getSuperclass())
            for (String prefix : keyStoreClasses) if (c.getName().startsWith(prefix)) return true;
        return false;
    }

    /** The hidden getErrorCode(): the raw Keystore2 code (PERMISSION_DENIED = 6, KEY_NOT_FOUND = 7). Never read as the public code. */
    private static Integer internalCode(Throwable error) { return code(error, "getErrorCode"); }

    private static Integer code(Throwable error, String name) {
        try {
            Method method = error.getClass().getMethod(name);
            try { method.setAccessible(true); } catch (Throwable ignored) { }
            Object value = method.invoke(error);
            return value instanceof Number ? Integer.valueOf(((Number) value).intValue()) : null;
        } catch (Throwable absentOrFailed) {
            return null;
        }
    }

    private static final Pattern PUBLIC_DENIED = Pattern.compile("public error code: 5(?![0-9])");

    private static boolean denialText(Throwable t) {
        String text = (t + " " + t.getMessage()).toLowerCase(java.util.Locale.ROOT);
        return text.contains("permission denied") || text.contains("permission_denied") || PUBLIC_DENIED.matcher(text).find();
    }

    /**
     * One of "auth", "denied", "missing", "contradictory", "other" for an exception from the lookup or a cipher step.
     * Order: (a) an authentication failure (AEAD bad tag) or a provider/initialisation failure wins over any message text;
     * (b) a structured public code 6 (key does not exist) wins over denial text; (c) denial is public code 5, or denial text
     * when no structured code in the chain says otherwise. Contradictory structured evidence (5 with 6 or another code,
     * or 6 together with denial text) is "contradictory", never a denial. Structured codes count only on KeyStoreException classes.
     */
    private static String classify(Throwable error) {
        if (authFailure(error)) return "auth";
        boolean text = false, five = false, six = false, otherCode = false;
        for (Throwable t : chain(error)) {
            if (t instanceof java.security.ProviderException || t instanceof ProviderFailure) return "other";
            text |= denialText(t);
            Integer code = publicCode(t);
            if (code == null) continue;
            if (code == 5) five = true;
            else if (code == 6) six = true;
            else otherCode = true;
        }
        if (five) return six || otherCode ? "contradictory" : "denied";
        if (six) return text || otherCode ? "contradictory" : "missing";
        if (otherCode) return text ? "contradictory" : "other";
        return text ? "denied" : "other";
    }

    private static boolean authFailure(Throwable error) {
        for (Throwable t : chain(error)) {
            if (!(t instanceof GeneralSecurityException)) continue;
            String name = t.getClass().getName().toLowerCase(java.util.Locale.ROOT), message = String.valueOf(t.getMessage()).toLowerCase(java.util.Locale.ROOT);
            if (name.contains("badtag") || name.contains("aead") || message.contains("bad tag") || message.contains("tag mismatch") || message.contains("aead")) return true;
        }
        return false;
    }

    // ------------------------------------------------------------------------------------------
    // JSON (hand written: no org.json).

    private static String clip(String text) {
        if (text == null) return "";
        return text.length() > 300 ? text.substring(0, 300) : text;
    }

    private static String q(String text) {
        if (text == null) return "null";
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '"') out.append("\\\"");
            else if (c == '\\') out.append("\\\\");
            else if (c == '\n') out.append("\\n");
            else if (c == '\r') out.append("\\r");
            else if (c == '\t') out.append("\\t");
            else if (c < 0x20 || c > 0x7e) out.append(String.format("\\u%04x", (int) c));
            else out.append(c);
        }
        return out.append('"').toString();
    }

    private static String err(Throwable error) {
        StringBuilder out = new StringBuilder("{\"class\":").append(q(error.getClass().getName()))
            .append(",\"message\":").append(q(clip(error.getMessage()))).append(",\"numeric_code\":");
        Integer publicValue = null, internalValue = null;
        List<Throwable> all = chain(error);
        for (Throwable t : all) {
            if (publicValue == null) publicValue = publicCode(t);
            if (internalValue == null) internalValue = internalCode(t);
        }
        out.append(publicValue == null ? "null" : publicValue.toString()).append(",\"internal_code\":")
            .append(internalValue == null ? "null" : internalValue.toString()).append(",\"cause_chain\":[");
        for (int i = 1; i < all.size(); i++) {
            if (i > 1) out.append(',');
            out.append(q(all.get(i).getClass().getName() + ": " + clip(all.get(i).getMessage())));
        }
        return out.append("]}").toString();
    }

    private static String raw(String json) { return json == null ? "null" : json; }

    private static String render(R r) {
        StringBuilder out = new StringBuilder("{\"probe\":\"keystore-probe-1\",\"harness\":").append(q(r.harness))
            .append(",\"pid\":").append(r.pid).append(",\"uid\":").append(r.uid).append(",\"selinux\":").append(q(r.selinux))
            .append(",\"provider\":{\"state\":").append(q(r.providerState)).append(",\"detail\":").append(q(r.providerDetail)).append('}')
            .append(",\"generation\":").append(r.generation == null ? "null" : r.generation.toString())
            .append(",\"alias\":").append(q(r.alias)).append(",\"path\":").append(q(r.path))
            .append(",\"blob\":{\"state\":").append(q(r.blobState)).append(",\"bytes\":").append(r.blobBytes).append('}')
            .append(",\"key\":{\"state\":").append(q(r.keyState)).append(",\"error\":").append(raw(r.keyError)).append('}')
            .append(",\"decrypt\":{\"result\":").append(q(r.decResult))
            .append(",\"plain_length\":").append(r.plainLength == null ? "null" : r.plainLength.toString())
            .append(",\"plain_sha256\":").append(q(r.plainSha))
            .append(",\"marker_ok\":").append(r.markerOk == null ? "null" : r.markerOk.toString())
            .append(",\"plain_file\":").append(q(r.plainFile)).append(",\"error\":").append(raw(r.decError)).append('}')
            .append(",\"control_wrong_aad\":{\"result\":").append(q(r.ctlResult)).append(",\"error\":").append(raw(r.ctlError)).append('}')
            .append(",\"verdict\":").append(q(r.verdict)).append(",\"reason\":").append(q(r.reason)).append('}');
        return out.toString();
    }

    // ------------------------------------------------------------------------------------------
    // The real lookup: AndroidKeyStore, reached once, key read by its exact alias only.

    private static final class AndroidLookup implements KeyLookup {
        private KeyStore store;

        @Override public Key get(String alias) throws Exception {
            if (store == null) store = open();
            return store.getKey(alias, null);
        }
    }

    private static KeyStore load() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        return store;
    }

    private static KeyStore open() throws ProviderFailure {
        Throwable first;
        try {
            KeyStore store = load();
            providerState = "present";
            providerDetail = "KeyStore.getInstance(AndroidKeyStore) and load(null) worked";
            return store;
        } catch (Throwable error) {
            first = error;
        }
        List<String> notes = new ArrayList<>();
        for (String name : new String[] {"android.security.keystore2.AndroidKeyStoreProvider", "android.security.keystore.AndroidKeyStoreProvider"}) {
            try {
                Class<?> type = Class.forName(name);
                try {
                    type.getMethod("install").invoke(null);
                } catch (NoSuchMethodException none) {
                    Security.addProvider((Provider) type.getDeclaredConstructor().newInstance());
                }
                KeyStore store = load();
                providerState = "installed";
                providerDetail = "installed through " + name + " after " + first.getClass().getName() + ": " + clip(first.getMessage());
                return store;
            } catch (Throwable error) {
                Throwable shown = error.getCause() != null && error instanceof java.lang.reflect.InvocationTargetException ? error.getCause() : error;
                notes.add(name + ": " + shown.getClass().getName() + ": " + clip(shown.getMessage()));
            }
        }
        providerState = "failed";
        providerDetail = clip(first.getClass().getName() + ": " + first.getMessage() + "; install: " + notes);
        throw new ProviderFailure(providerDetail, first);
    }
}
