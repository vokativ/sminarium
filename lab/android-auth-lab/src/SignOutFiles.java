package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Signing an agent out of this device, on disk (docs/PHONE_CLIENT.md 5.6; owner, 23 November 2026). Plain Java, so the workstation test
 * (tests/SignOutFilesCheck.java) runs the same code on planted fakes. Nothing is revoked at a provider, and no vendor process runs.
 *
 *  - Codex, Claude Code, Antigravity: the sign-in is the whole file; its credential paths (Vault.CREDENTIALS) are deleted.
 *  - Pi: the "openai" entry of auth.json is removed and the other entries are kept (Pi's own logout rewrote the file in place, so a kill
 *    halfway could lose them).
 *  - Mistral Vibe: the MISTRAL_API_KEY binding of .vibe/.env is removed, found with python-dotenv's grammar (quoted keys, quoted values over
 *    several lines); every other byte is kept. Vibe 3.2.9's OIDC bundle (oidc_tokens.json) and persisted auth mechanism (auth_mechanism.json) are deleted.
 *
 * A rewrite goes to one fixed staging path next to its own credentials file (<file>.pba-signout-tmp), created exclusively without following
 * links, and deleted in a finally whether the rewrite worked or not; app start deletes only those known paths (stagingPaths). It is synced, renamed over the old file, and the directory is synced; a delete syncs its directory too.
 * Every path is refused when it, or a directory on the way below filesDir, is a link, or when it is not a regular file. No method returns or
 * logs a file's content.
 */
final class SignOutFiles {
    private SignOutFiles() { }

    static final List<String> DELETED = Collections.unmodifiableList(Arrays.asList("codex", "claude", "agy"));
    /** The only provider the phone signs Pi in with (R2-11), and so the only entry its sign-out removes (LoginFlows.PI_SIGN_OUT_PROVIDER). */
    static final String PI_PROVIDER = "openai";
    static final String VIBE_KEY = "MISTRAL_API_KEY";
    static final String VIBE_ENV = "harness/vibe/home/.vibe/.env";
    static final String VIBE_OIDC = "harness/vibe/home/.vibe/oidc_tokens.json";
    static final String VIBE_AUTH_MECHANISM = "harness/vibe/home/.vibe/auth_mechanism.json";
    private static final String VIBE_TEMP_PREFIX = ".vibe-";
    private static final String VIBE_TEMP_SUFFIX = ".tmp";
    /** Appended to a credentials file's name: the one staging path of its rewrite (Vault owns it, so its seal removes exactly these). */
    static final String STAGING_SUFFIX = Vault.SIGNOUT_STAGING_SUFFIX;

    static List<String> stagingPaths() { return Vault.signOutStagingPaths(); }

    static boolean deletes(String harness) { return DELETED.contains(harness); }

    /** Removes this agent's sign-in under filesDir. True if one was there. Throws (with nothing changed, or the old file intact) when unsafe. */
    static boolean remove(File filesDir, String harness) throws IOException {
        List<String> paths = Vault.CREDENTIALS.get(harness);
        if (paths == null || "omp".equals(harness)) throw new IOException("unknown agent");
        for (String path : paths) checkPath(filesDir, path);
        if ("pi".equals(harness)) return removePi(new File(filesDir, paths.get(0)));
        if ("vibe".equals(harness)) {
            checkPath(filesDir, VIBE_AUTH_MECHANISM);
            return removeVibe(filesDir);
        }
        boolean any = false;
        for (String path : paths) {
            File target = new File(filesDir, path);
            if (!present(target)) continue;
            any = true;
            Files.delete(target.toPath());
            syncDirectory(target.getParentFile());
            if (present(target)) throw new IOException("could not delete a sign-in file of " + harness);
        }
        return any;
    }

    /**
     * Deletes the known staging paths a crash left (stagingPaths: Pi's and Vibe's, nothing else, no directory listing). Run at app start, once no
     * harness process is left, at every admission while the block is set, and by a sign-out of Pi or Vibe for its own path. One no-follow lstat:
     * nothing there is fine, a regular file is unlinked; a directory, a link, a special file or a path whose type cannot be read sets the block
     * and throws (fail closed). A path below a linked directory is not touched (replace() never writes there, as checkPath refuses it).
     * Lifts only the block generations set before it began checking, never a newer one.
     */
    static void clearStaging(File filesDir) throws IOException { clearStaging(filesDir, null); }

    /**
     * One clear or one rewrite at a time (STAGING_LOCK): a clear never sees, and so never deletes, the staging file of a rewrite in progress.
     * beforeLift: run between the check and the lift, inside the lock (a test holds a clear there).
     */
    static void clearStaging(File filesDir, Runnable beforeLift) throws IOException {
        synchronized (STAGING_LOCK) {
            long seen = STUCK.get(); // before any check: whatever is set later was not seen gone by this clear
            for (String relative : stagingPaths()) clearStagingPath(filesDir, relative);
            if (beforeLift != null) beforeLift.run();
            for (;;) {
                long lifted = LIFTED.get();
                if (lifted >= seen || LIFTED.compareAndSet(lifted, seen)) return;
            }
        }
    }

    private static final Object STAGING_LOCK = new Object();

    /**
     * The block: STUCK counts each time a staging path was found that could not be removed (a rewrite's copy of the agent's other credentials
     * whose unlink failed, or a known path of the wrong type); LIFTED is the newest of those a clear has since proven gone. Every admission (a
     * session, a job, an ACP adapter) refuses while STUCK is ahead.
     */
    private static final java.util.concurrent.atomic.AtomicLong STUCK = new java.util.concurrent.atomic.AtomicLong(), LIFTED = new java.util.concurrent.atomic.AtomicLong();
    private static volatile String blockReason;

    static boolean stagingStuck() { return STUCK.get() > LIFTED.get(); }

    /** The status line while blocked; null otherwise. */
    static String stagingBlock() { return stagingStuck() ? "agents not admitted: " + blockReason : null; }

    private static IOException block(String reason) {
        blockReason = reason;
        STUCK.incrementAndGet();
        return new IOException(reason);
    }

    private static void clearStagingPath(File filesDir, String relative) throws IOException {
        File at = filesDir;
        String[] parts = relative.split("/");
        for (int i = 0; i < parts.length - 1; i++) {
            at = new File(at, parts[i]);
            if (Files.isSymbolicLink(at.toPath())) return;
        }
        unlinkStaging(new File(at, parts[parts.length - 1]));
    }

    private static void unlinkStaging(File staging) throws IOException {
        BasicFileAttributes attributes;
        try {
            attributes = Files.readAttributes(staging.toPath(), BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
        } catch (NoSuchFileException absent) {
            return;
        } catch (IOException | RuntimeException unreadable) {
            throw block("the sign-out staging path " + staging.getPath() + " cannot be checked");
        }
        if (!attributes.isRegularFile()) {
            String kind = attributes.isSymbolicLink() ? "a link" : attributes.isDirectory() ? "a directory" : "a special file";
            throw block("the sign-out staging path " + staging.getPath() + " is " + kind + ", not a file; nothing is admitted until it is gone");
        }
        try {
            Files.delete(staging.toPath());
            syncDirectory(staging.getParentFile());
            if (present(staging)) throw new IOException("still there");
        } catch (IOException | RuntimeException stuck) {
            throw block("the sign-out staging file " + staging.getPath() + " could not be removed");
        }
    }

    /** True while a sign-in of this agent is still on disk, or its absence cannot be proven (a link, an unreadable or unparseable file). */
    static boolean left(File filesDir, String harness) {
        try {
            List<String> paths = Vault.CREDENTIALS.get(harness);
            for (String path : paths) checkPath(filesDir, path);
            if ("pi".equals(harness)) return holds("pi", read(new File(filesDir, paths.get(0))));
            if ("vibe".equals(harness)) {
                File env = new File(filesDir, VIBE_ENV);
                File oidc = new File(filesDir, VIBE_OIDC);
                if (holds("vibe", VIBE_ENV, read(env)) || present(oidc)) return true;
                // Interrupted Vibe writes leave API keys in ".tmp_*" siblings (which the vault may later promote over .env) or OIDC bundles in ".vibe-*.tmp".
                File[] siblings = env.getParentFile().listFiles();
                if (siblings == null && present(env.getParentFile())) return true; // the directory cannot be listed: not proven
                if (siblings != null) for (File sibling : siblings) {
                    String name = sibling.getName(); // the vault's dotenv and staging writes too: an interrupted one can hold credentials
                    boolean dotenvTemp = name.startsWith(".tmp_") || name.equals(env.getName() + STAGING_SUFFIX);
                    boolean vaultStaging = name.startsWith(Vault.STAGING);
                    boolean vibeAtomicTemp = name.startsWith(VIBE_TEMP_PREFIX) && name.endsWith(VIBE_TEMP_SUFFIX);
                    if (!dotenvTemp && !vaultStaging && !vibeAtomicTemp) continue;
                    if (Files.isSymbolicLink(sibling.toPath()) || !sibling.isFile()) return true;
                    byte[] bytes = Files.readAllBytes(sibling.toPath());
                    if ((dotenvTemp || vaultStaging) && holds("vibe", VIBE_ENV, bytes)) return true;
                    if ((vaultStaging || vibeAtomicTemp) && holdsVibeOidcTemp(bytes)) return true;
                }
                return false;
            }
            for (String path : paths) if (present(new File(filesDir, path))) return true;
            return false;
        } catch (IOException | RuntimeException unproven) {
            return true;
        }
    }

    /** Path-aware proof on bytes (a sealed copy of the vault); null: no file. Vibe's oidc_tokens.json is a whole-file credential; .env holds MISTRAL_API_KEY. */
    static boolean holds(String harness, String path, byte[] bytes) {
        if (bytes == null) return false;
        if ("vibe".equals(harness) && VIBE_OIDC.equals(path)) return true;
        return holds(harness, bytes);
    }

    /** True when a Vibe atomic-write temp (".vibe-*.tmp") may hold OIDC token data (truncated/unparseable JSON fails closed). */
    static boolean holdsVibeOidcTemp(byte[] bytes) {
        if (bytes == null || bytes.length == 0) return false;
        String text = new String(bytes, StandardCharsets.UTF_8);
        Object parsed;
        try {
            parsed = Json.parse(text);
        } catch (RuntimeException unparseable) {
            return true;
        }
        if (!(parsed instanceof Map)) return true;
        Object entries = ((Map<?, ?>) parsed).get("entries");
        if (entries instanceof Map) {
            for (Object key : ((Map<?, ?>) entries).keySet()) {
                String name = String.valueOf(key).toLowerCase(java.util.Locale.ROOT);
                if (name.contains("cli-oidc") || name.contains("oidc")) return true;
            }
        }
        String lower = text.toLowerCase(java.util.Locale.ROOT);
        return lower.contains("access_token") || lower.contains("refresh_token") || lower.contains("id_token") || lower.contains("cli-oidc");
    }

    /** The same proof on bytes (a sealed copy of the vault); null: no file. For the file agents any file is a sign-in. Unparseable: holds. */
    static boolean holds(String harness, byte[] bytes) {
        if (bytes == null) return false;
        String text = new String(bytes, StandardCharsets.UTF_8);
        if ("pi".equals(harness)) {
            try {
                Object parsed = Json.parse(text);
                return !(parsed instanceof Map) || ((Map<?, ?>) parsed).containsKey(PI_PROVIDER);
            } catch (RuntimeException unparseable) {
                return true;
            }
        }
        if ("vibe".equals(harness)) {
            try {
                for (Binding binding : bindings(text)) if (VIBE_KEY.equals(binding.key)) return true;
                return false;
            } catch (IllegalArgumentException unparseable) {
                return true;
            }
        }
        return true;
    }

    // --- Pi -----------------------------------------------------------------------------------------------------------------

    private static boolean removePi(File auth) throws IOException {
        byte[] bytes = read(auth);
        if (bytes == null) return false;
        Object parsed = Json.parse(new String(bytes, StandardCharsets.UTF_8)); // throws for a damaged file: nothing is changed then
        if (!(parsed instanceof Map)) throw new IOException("Pi's auth.json is not an object; nothing was changed");
        if (!((Map<?, ?>) parsed).containsKey(PI_PROVIDER)) return false;
        Map<Object, Object> kept = new LinkedHashMap<>((Map<?, ?>) parsed);
        kept.remove(PI_PROVIDER);
        replace(auth, (Json.write(kept) + "\n").getBytes(StandardCharsets.UTF_8));
        return true;
    }

    // --- Vibe ---------------------------------------------------------------------------------------------------------------

    /** One dotenv binding: its key and the span [start, end) of its whole source, the line terminator included. */
    static final class Binding {
        final String key;
        final int start, end;
        Binding(String key, int start, int end) { this.key = key; this.start = start; this.end = end; }
    }

    /**
     * The bindings of a dotenv text as python-dotenv 1.x reads it: lines end with LF, CRLF or CR; blank and "#" lines are skipped; an optional
     * "export"; a key bare or in single or double quotes; "="; a value bare (to the end of the line) or quoted (single or double, over several lines,
     * a backslash escaping the quote in a double-quoted value), then the rest of that line. Anything else is an IllegalArgumentException: not proven.
     */
    static List<Binding> bindings(String text) {
        List<Binding> out = new ArrayList<>();
        int at = 0, n = text.length();
        while (at < n) {
            int start = at, i = skipBlanks(text, at);
            if (i >= n || isEol(text, i) || text.charAt(i) == '#') { at = lineEnd(text, i); continue; }
            if (text.startsWith("export", i) && i + 6 < n && (text.charAt(i + 6) == ' ' || text.charAt(i + 6) == '\t')) i = skipBlanks(text, i + 6);
            String key;
            if (i < n && (text.charAt(i) == '\'' || text.charAt(i) == '"')) {
                char quote = text.charAt(i);
                int close = text.indexOf(quote, i + 1);
                if (close < 0) throw new IllegalArgumentException("unclosed key");
                key = text.substring(i + 1, close);
                i = close + 1;
            } else {
                int k = i;
                while (k < n && !isEol(text, k) && text.charAt(k) != '=' && text.charAt(k) != ' ' && text.charAt(k) != '\t') k++;
                key = text.substring(i, k);
                i = k;
            }
            i = skipBlanks(text, i);
            if (i < n && text.charAt(i) == '=') {
                i = skipBlanks(text, i + 1);
                if (i < n && (text.charAt(i) == '\'' || text.charAt(i) == '"')) {
                    char quote = text.charAt(i);
                    int k = i + 1;
                    while (k < n && text.charAt(k) != quote) k += text.charAt(k) == '\\' ? 2 : 1; // python-dotenv: a backslash escapes in both quote kinds
                    if (k >= n) throw new IllegalArgumentException("unclosed value");
                    i = k + 1;
                }
            }
            at = lineEnd(text, i);
            if (!key.isEmpty()) out.add(new Binding(key, start, at));
        }
        return out;
    }

    private static boolean removeVibe(File filesDir) throws IOException {
        boolean removedEnv = removeVibeEnv(new File(filesDir, VIBE_ENV));
        boolean removedOidc = deleteIfPresent(new File(filesDir, VIBE_OIDC), "vibe");
        deleteIfPresent(new File(filesDir, VIBE_AUTH_MECHANISM), "vibe");
        return removedEnv || removedOidc;
    }

    private static boolean deleteIfPresent(File target, String harness) throws IOException {
        if (!present(target)) return false;
        Files.delete(target.toPath());
        syncDirectory(target.getParentFile());
        if (present(target)) throw new IOException("could not delete a sign-in file of " + harness);
        return true;
    }

    private static boolean removeVibeEnv(File env) throws IOException {
        byte[] bytes = read(env);
        if (bytes == null) return false;
        String text = new String(bytes, StandardCharsets.UTF_8);
        List<Binding> all = bindings(text); // a text it cannot read is refused: nothing is changed
        StringBuilder kept = new StringBuilder();
        int at = 0;
        boolean any = false;
        for (Binding binding : all) {
            if (!VIBE_KEY.equals(binding.key)) continue;
            kept.append(text, at, binding.start);
            at = binding.end;
            any = true;
        }
        if (!any) return false;
        kept.append(text.substring(at));
        replace(env, kept.toString().getBytes(StandardCharsets.UTF_8));
        return true;
    }

    // --- files --------------------------------------------------------------------------------------------------------------

    /** A new file beside target, created exclusively without following links, synced, renamed over target; then the directory is synced. */
    static void replace(File target, byte[] content) throws IOException {
        synchronized (STAGING_LOCK) { // no clear runs while the staging file exists
            File staging = new File(target.getParentFile(), target.getName() + STAGING_SUFFIX);
            unlinkStaging(staging); // an earlier crash's leftover; a path of the wrong type sets the block and refuses the sign-out
            try {
                try (FileChannel out = FileChannel.open(staging.toPath(), StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
                     OutputStream stream = java.nio.channels.Channels.newOutputStream(out)) {
                    stream.write(content);
                    stream.flush();
                    out.force(true);
                }
                Files.move(staging.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
                syncDirectory(target.getParentFile());
            } finally {
                unlinkStaging(staging); // success: already gone; failure: never left holding the other credentials (a failed unlink sets the block)
            }
        }
    }

    private static void syncDirectory(File directory) throws IOException {
        try (FileChannel dir = FileChannel.open(directory.toPath(), StandardOpenOption.READ)) {
            dir.force(true);
        }
    }

    /** No link at the path or on the way to it below filesDir; what is there is a regular file (or nothing). */
    static void checkPath(File filesDir, String path) throws IOException {
        File at = filesDir;
        for (String part : path.split("/")) {
            at = new File(at, part);
            if (Files.isSymbolicLink(at.toPath())) throw new IOException("a sign-in path or a directory on the way to it is a link; nothing was changed");
        }
        if (present(at) && !Files.isRegularFile(at.toPath(), LinkOption.NOFOLLOW_LINKS)) throw new IOException("not a regular file at a sign-in path; nothing was changed");
    }

    /** The file's bytes, or null when it is confirmed missing. */
    private static byte[] read(File file) throws IOException {
        if (!present(file)) return null;
        if (!Files.isRegularFile(file.toPath(), LinkOption.NOFOLLOW_LINKS)) throw new IOException("not a regular file at a sign-in path");
        return Files.readAllBytes(file.toPath());
    }

    /** True if anything is at the path (a link counts, not followed); false only when the path is confirmed missing; an access error throws. */
    private static boolean present(File file) throws IOException {
        try {
            Files.readAttributes(file.toPath(), BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            return true;
        } catch (NoSuchFileException missing) {
            return false;
        }
    }

    private static int skipBlanks(String text, int i) {
        while (i < text.length() && (text.charAt(i) == ' ' || text.charAt(i) == '\t')) i++;
        return i;
    }

    private static boolean isEol(String text, int i) { return text.charAt(i) == '\n' || text.charAt(i) == '\r'; }

    /** The index just after the line terminator at or after i (LF, CRLF or CR), or the text's end. */
    private static int lineEnd(String text, int i) {
        int n = text.length();
        while (i < n && !isEol(text, i)) i++;
        if (i < n && text.charAt(i) == '\r') return i + 1 < n && text.charAt(i + 1) == '\n' ? i + 2 : i + 1;
        return i < n ? i + 1 : n;
    }
}
