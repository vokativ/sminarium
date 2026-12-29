package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.system.Os;
import android.system.OsConstants;
import org.json.JSONArray;
import org.json.JSONObject;
import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * Credential vault and configuration integrity (backlog §7, stage 1). Every harness runs as the app's one UID, so any
 * of them can read the others' tokens and plant code the others run. The vault keeps each harness's credential files
 * encrypted while it is not running, and checks the files another harness could use to plant code.
 *
 * Used by sessions only while the owner's switch is on (Gate, owner decision D22, 18 October 2026: the owner's real
 * sign-ins move into it only when the owner is present and says so). With the switch off, the default, nothing calls it
 * but VaultTest, on fake files it creates itself in its own directories. In a session SessionRunner.run() is the one
 * caller; AuthLabApplication's startup sweep seals what a crash left open.
 *
 * Paths are relative to a base directory (the app's files/ in the product). Under the vault directory, per harness:
 *   state.bin            "<n>\n", then {"state": "sealed"|"open", "generation": n, "files": [paths sealed in generation n]}
 *   g<n>/<id>.bin        the credential files of generation n
 *   manifest.bin         "<n>\n", then {"copies": n, "files": {path: SHA-256 or null}, "trees": {path: digest or null}}
 *   c<n>/<id>.bin        copies of the integrity-checked files, from snapshot n
 * Every blob is AES-256-GCM with a key held in Android Keystore. The associated data names the harness, the kind of blob
 * with its generation or snapshot number, and the path, so a blob moved to another harness, path or generation does
 * not decrypt.
 *
 * Freshness (PR #21 review rounds 2 and 3): each credential generation (with its state.bin, open or sealed) and each
 * snapshot has a key of its own (alias.<harness>.g<n>, alias.<harness>.c<n>), and the older one is deleted from Keystore
 * once a newer one is committed. Files saved from an earlier generation or snapshot and put back later (the blobs,
 * state.bin, manifest.bin with its copies) therefore no longer decrypt: the vault fails closed instead of bringing back
 * an old token or a configuration the user had changed. Older keys are retired right after each commit, before any
 * plaintext is deleted, and again whenever a state or manifest is read, so an app death between a commit and its
 * retirement leaves them only until the next vault operation (PR #21 review R4-2). A same-UID process could still ask
 * Keystore to decrypt for it, the residual risk stage 1 already discloses.
 *
 * Crash safety: a new generation is written, read back from disk and decrypted, and synced (files and directory
 * entries) before state.bin names it (the commit, itself synced), and plaintext is deleted only after that; unseal
 * writes and syncs every file before it marks the harness open. So no step deletes the only copy of a credential, even
 * after a power loss. While a harness is open, the plaintext is authoritative (the harness may refresh its token or log
 * out); while it is sealed, the vault is.
 *
 * Rule for generations: credential generations (g<n>) and their blobs are never deleted or overwritten unless an
 * authentic state.bin names them as superseded or the harness is being unsealed after authentication. The exceptions
 * (snapshot resets, snapshot retirement when the vault is switched off, next-generation residue, staging files by name
 * prefix, the test vault's own reset, and the name-only "baseline only" classification) are listed at refuseOrphanedData.
 *
 * Paths (round 1): the base and vault directories must still resolve to where they did when the Vault was made, and no
 * directory between them and a file may be a symlink, so a planted link cannot redirect a read, write or delete. Files
 * are written through a new staging file opened with O_CREAT|O_EXCL|O_NOFOLLOW (STAGING + random) and renamed into
 * place; staging files left by an interrupted write are removed by the next seal or verify. A delete that fails is an
 * error, never a silent "sealed". Missing or replaced integrity data fails closed once the harness is in the vault, and
 * a restored file must match the manifest's hash. These checks assume that no process of the app's UID runs while the
 * vault works (the session's stop and the startup sweep, backlog §9).
 */
final class Vault {
    /** Credential files per harness (backlog §7.1). */
    static final Map<String, List<String>> CREDENTIALS = new LinkedHashMap<>();
    /** Files another harness could change to plant code this harness runs (§7.2): hooks, MCP servers, git hooks. */
    static final Map<String, List<String>> CONFIG = new LinkedHashMap<>();
    /** Trees checked as a whole; a changed tree is deleted, so the app extracts it again (Pi's runtime). */
    static final Map<String, List<String>> TREES = new LinkedHashMap<>();
    static {
        // Paths are relative to the app's files/. Sources: backlog §7; the staged Antigravity binary (strings, names only)
        // and the public Antigravity CLI and OMP docs (docs/HARDENING_BACKLOG.md §7 "Where the paths come from").
        // UNCONFIRMED ON THE DEVICE until the owner-present migration: Antigravity's token file and OMP's config file
        // were not recorded, and listing the real homes is itself covered by D22. A path that does not exist is skipped
        // by seal and verify, so a wrong name leaves a token unsealed rather than breaking a session; the migration
        // lists the homes once to check.
        CREDENTIALS.put("codex", Arrays.asList("harness/codex/home/.codex/auth.json"));
        CREDENTIALS.put("claude", Arrays.asList("harness/claude/home/.claude/.credentials.json"));
        CREDENTIALS.put("agy", Arrays.asList("harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token",
            "harness/agy/home/.gemini/antigravity-cli/credentials.enc"));
        CREDENTIALS.put("pi", Arrays.asList("harness/pi/home/.pi/agent/auth.json"));
        CREDENTIALS.put("omp", Arrays.asList("harness/omp/home/.omp/agent/agent.db", "harness/omp/home/.omp/agent/agent.db-wal",
            "harness/omp/home/.omp/agent/agent.db-shm"));
        CONFIG.put("codex", Arrays.asList("harness/codex/home/.codex/config.toml", "harness/codex/home/.gitconfig"));
        CONFIG.put("claude", Arrays.asList("harness/claude/home/.claude/settings.json", "harness/claude/home/.gitconfig"));
        CONFIG.put("agy", Arrays.asList("harness/agy/home/.gemini/antigravity-cli/settings.json", "harness/agy/home/.gemini/config/mcp_config.json",
            "harness/agy/home/.gemini/config/config.json", "harness/agy/home/.gitconfig"));
        CONFIG.put("pi", Arrays.asList("harness/pi/home/.pi/agent/settings.json", "harness/pi/home/.gitconfig"));
        CONFIG.put("omp", Arrays.asList("harness/omp/home/.omp/agent/config.yml", "harness/omp/home/.omp/agent/config.yaml", "harness/omp/home/.gitconfig"));
        TREES.put("pi", Arrays.asList("pi-runtime"));
        // Mistral Vibe: its API key (the sign-in stores it in ~/.vibe/.env: Android has no keyring), its config (MCP servers,
        // hooks and tools it would run), the places it loads code from (custom tools, plugins), and the unpacked runtime.
        CREDENTIALS.put("vibe", Arrays.asList("harness/vibe/home/.vibe/.env", "harness/vibe/home/.vibe/oidc_tokens.json"));
        CONFIG.put("vibe", Arrays.asList("harness/vibe/home/.vibe/config.toml", "harness/vibe/home/.gitconfig"));
        TREES.put("vibe", Arrays.asList("vibe-runtime", "harness/vibe/home/.vibe/tools", "harness/vibe/home/.vibe/plugins",
            "harness/vibe/home/.vibe/agents", "harness/vibe/home/.vibe/skills", "harness/vibe/home/.agents"));
    }

    /**
     * Trees whose symlinks are part of the tree: the Vibe runtime links each native library back to the packaged library folder.
     * Such a link is hashed by its text and must point at a libvibe_*.so file of an installed app's library folder; any other
     * link in them is an IOException, and in every other tree any link is.
     */
    private static final java.util.Set<String> LINKED_TREES = new java.util.HashSet<>(Arrays.asList("vibe-runtime"));
    private static final java.util.regex.Pattern LIBRARY_LINK = java.util.regex.Pattern.compile("/data/app/[^\\x00]+/lib/[a-z0-9_-]+/libvibe_[A-Za-z0-9_.-]+\\.so");

    /** Largest credential or config file the vault takes; a blob adds 30 bytes (version, IV length, IV, tag). */
    static final int FILE_LIMIT = 16 * 1024 * 1024;
    private static final int BLOB_OVERHEAD = 64;
    static final String STAGING = ".vault-staging-";

    /** A sign-out rewrite's staging path is its credentials file's path plus this (SignOutFiles). */
    static final String SIGNOUT_STAGING_SUFFIX = ".pba-signout-tmp";

    /** The only sign-out staging paths there are: Pi's and Vibe's, the only agents whose sign-out rewrites a file (relative to filesDir). */
    static List<String> signOutStagingPaths() {
        return Arrays.asList(CREDENTIALS.get("pi").get(0) + SIGNOUT_STAGING_SUFFIX, CREDENTIALS.get("vibe").get(0) + SIGNOUT_STAGING_SUFFIX);
    }
    private final File base, vault;
    private final String baseCanonical, vaultCanonical, alias;
    private final int limit;
    private static final SecureRandom RANDOM = new SecureRandom();

    Vault(File base, File vault, String alias) throws IOException { this(base, vault, alias, FILE_LIMIT); }

    /** limit: the largest plaintext file (VaultTest uses a small one to test the boundary). */
    Vault(File base, File vault, String alias, int limit) throws IOException {
        this.base = base; this.vault = vault; this.alias = alias; this.limit = limit;
        baseCanonical = base.getCanonicalPath();
        vaultCanonical = vault.getCanonicalPath();
    }

    /** "sealed", "open", or "new" when the vault has never held this harness. */
    String state(String harness) throws Exception {
        JSONObject state = readState(harness);
        return state == null ? "new" : state.getString("state");
    }

    /** Total size in bytes of the vault's files (no link followed): a measurement, never contents. */
    long size() { return Gate.bytes(vault); }

    /** Seals every harness except running (null: all). Returns notes from the seals (see seal). */
    List<String> sealAllExcept(String running) throws Exception {
        List<String> notes = new ArrayList<>();
        for (String harness : CREDENTIALS.keySet()) if (!harness.equals(running)) notes.addAll(seal(harness));
        return notes;
    }

    /**
     * Before any harness of a session runs (owner-present migration included): every harness that has no integrity
     * baseline gets one first, then every harness except running is sealed. That is a harness the vault has never held
     * (no state, no manifest), or one whose baseline was retired on purpose by retireBaseline (its state carries the mark:
     * edits made while the vault was off are accepted as the new baseline). The mark counts even if a manifest file is
     * still there (an interrupted retirement, or a file that came back after a power loss): the old baseline is dropped
     * first, then a new one taken, so an interruption at any step converges. The baseline comes before the seal on
     * purpose: a kill between the two leaves a baseline and plaintext (the next call finishes the job), never a sealed
     * harness without a baseline, which verify refuses for good. A harness that has a state without the mark and no
     * manifest is not repaired here: that is the refusal verify exists for. Returns the seals' notes; the caller must
     * refuse to start a harness while unresolved(notes) is not empty.
     */
    synchronized List<String> prepare(String running) throws Exception {
        for (String harness : CREDENTIALS.keySet()) {
            File manifest = new File(harnessDir(harness), "manifest.bin");
            boolean hasManifest = manifest.exists() || isLink(manifest);
            JSONObject state = readState(harness);
            if (state != null && RETIRED.equals(state.optString("baseline"))) {
                dropBaseline(harness);
                snapshot(harness);
                state.remove("baseline"); // the mark has done its work
                writeState(harness, state);
            } else if (state == null && !hasManifest) snapshot(harness);
        }
        return sealAllExcept(running);
    }

    /** state.bin's "baseline" value that says the baseline was retired on purpose (retireBaseline), so prepare takes a new one. */
    private static final String RETIRED = "retired";

    /**
     * For switching the vault off, after every harness has been unsealed (state "open", or never held): retires the
     * harness's integrity baseline, that is its snapshot data only (manifest.bin, c<n> and their Keystore keys). Never a
     * generation g<n> and never state.bin, except that an open state is rewritten, authenticated, with the mark RETIRED;
     * the mark is written first, so a kill leaves a mark with the baseline still there, which is harmless. The next prepare
     * takes a new baseline from the files as they are then, so edits made while the vault was off are accepted. A harness
     * that is still sealed is refused.
     */
    synchronized void retireBaseline(String harness) throws Exception {
        JSONObject state = readState(harness);
        if (state != null) {
            if (!"open".equals(state.getString("state"))) throw new IOException(harness + ": still sealed; put it back before retiring its baseline");
            writeState(harness, state.put("baseline", RETIRED));
        }
        dropBaseline(harness);
    }

    /**
     * Deletes the snapshot data (manifest.bin, then every c<n>), makes those deletions durable by syncing the harness's vault
     * directory, and only then deletes the snapshot Keystore keys, which cannot be undone: a power loss can therefore never
     * bring back a manifest whose key is already gone. Never touches a g<n> or state.bin.
     */
    private void dropBaseline(String harness) throws Exception {
        File manifest = new File(harnessDir(harness), "manifest.bin");
        List<String> failed = new ArrayList<>();
        if (manifest.exists() || isLink(manifest)) remove(manifest, failed);
        if (!failed.isEmpty()) throw new IOException(harness + ": could not remove the integrity baseline: " + failed);
        deleteOtherGenerations(harness, "c", -1);
        syncDir(harnessDir(harness));
        retireKeys(harness, "c", -1);
    }

    /**
     * The decrypted copy of path in the harness's current generation, or null if it holds none: lets VaultTest prove that a
     * generation still decrypts after a baseline retirement. Reads only the vault; the caller already has this ability.
     */
    synchronized byte[] sealedCopy(String harness, String path) throws Exception {
        JSONObject state = readState(harness);
        if (state == null || !strings(state.getJSONArray("files")).contains(path)) return null;
        return credential(harness, state.getInt("generation"), path);
    }

    /** Prefix of a note that blocks: plaintext the vault did not put there sits at a credential path (see seal). */
    static final String UNRESOLVED = "unresolved: ";

    /** The blocking notes among those seal, sealAllExcept and prepare return; staging clean-up notes are harmless. */
    static List<String> unresolved(List<String> notes) {
        List<String> blocking = new ArrayList<>();
        for (String note : notes) if (note.startsWith(UNRESOLVED)) blocking.add(note);
        return blocking;
    }

    /**
     * Moves the harness's credential files into a new generation of the vault and deletes the plaintext. A file the
     * harness deleted while open (a logout) is not carried over. If the harness is already sealed, deletes plaintext
     * left by an interrupted seal (identical to the vault's copy) and reports any other plaintext at a credential path
     * without touching it. Staging files next to the credentials are removed either way. Returns those reports; throws
     * if plaintext could not be removed (the harness then stays sealed, and nothing else may run before it is fixed), or
     * if a file is larger than the limit (nothing changes then).
     */
    synchronized List<String> seal(String harness) throws Exception {
        List<String> notes = new ArrayList<>(), failed = new ArrayList<>();
        JSONObject state = readState(harness);
        removeStaging(CREDENTIALS.get(harness), notes, failed);
        List<File> dotenvLeftovers = recoverDotenvTemps(harness, state, notes);
        checkVibeOidcTemps(harness, notes);
        if (state != null && "sealed".equals(state.getString("state"))) {
            int generation = state.getInt("generation");
            List<String> sealed = strings(state.getJSONArray("files"));
            for (String path : CREDENTIALS.get(harness)) {
                File plain = checked(path, false);
                if (!plain.exists() && !isLink(plain)) continue;
                byte[] copy = sealed.contains(path) ? credential(harness, generation, path) : null;
                if (copy != null && !isLink(plain) && plain.isFile() && Arrays.equals(readNoFollow(plain, limit + 1), copy)) remove(plain, failed);
                else notes.add(UNRESOLVED + harness + ": unexpected plaintext at " + path + " while sealed; left in place");
            }
            finishDotenvTemps(harness, dotenvLeftovers, sealed.contains(DOTENV_FILE), notes, failed);
            if (!failed.isEmpty()) throw new IOException(harness + ": sealed, but plaintext remains: " + failed);
            return notes;
        }
        int generation = state == null ? 1 : state.getInt("generation") + 1;
        // Before anything is created or deleted: a directory, FIFO or other non-regular entry at a credential path is not a
        // credential, and sealing around it would drop the previous generation's copy of that file (third review, M1).
        for (String path : CREDENTIALS.get(harness)) {
            File plain = checked(path, false);
            if (isLink(plain)) throw new IOException(harness + ": credential path is a symlink: " + path + "; no credential or generation was deleted");
            if (plain.exists() && !plain.isFile()) throw new IOException(harness + ": not a regular file at credential path " + path + "; no credential or generation was deleted");
        }
        File dir = new File(harnessDir(harness), "g" + generation);
        deleteTree(dir); // a seal interrupted before its commit
        directory(dir);
        SecretKey key = key(keyAlias(harness, "g", generation), true);
        JSONArray files = new JSONArray();
        for (String path : CREDENTIALS.get(harness)) {
            File plain = checked(path, false);
            if (isLink(plain)) throw new IOException(harness + ": credential path is a symlink: " + path);
            if (!plain.isFile()) continue;
            byte[] bytes = readNoFollow(plain, limit);
            writeNew(new File(dir, id(path)), close(key, aad(harness, "credential#" + generation, path), bytes));
            // Read back what is on disk, through the same path unseal will take (round 2).
            if (!Arrays.equals(credential(harness, generation, path), bytes)) throw new IOException(harness + ": round trip failed for " + path);
            files.put(path);
        }
        syncDir(harnessDir(harness));
        writeState(harness, new JSONObject().put("state", "sealed").put("generation", generation).put("files", files));
        // Retire the older keys first, then delete: the window in which an older state.bin could still decrypt ends here.
        retireKeys(harness, "g", generation);
        for (int i = 0; i < files.length(); i++) remove(checked(files.getString(i), false), failed);
        for (int i = 0; i < files.length(); i++) syncDir(checked(files.getString(i), false).getParentFile());
        deleteOtherGenerations(harness, "g", generation);
        finishDotenvTemps(harness, dotenvLeftovers, strings(files).contains(DOTENV_FILE), notes, failed);
        if (!failed.isEmpty()) throw new IOException(harness + ": sealed, but plaintext remains: " + failed);
        return notes;
    }

    /**
     * Writes the harness's sealed credential files back into its home and marks it open. Nothing to do unless sealed.
     * Everything that can fail is checked before the first file is written (PR #21 review R5-2): every blob is
     * decrypted, every directory is made or checked, and a directory at any credential path is refused. Plaintext the
     * vault did not put there (any regular file at a credential path that differs from the sealed copy, or at a path
     * the generation does not hold, such as a planted agent.db-wal that SQLite would replay) is never deleted or
     * overwritten: unseal refuses, writes nothing and leaves the harness sealed, so the caller must not start it. A
     * symlink at a credential path holds no content and is replaced; plaintext identical to the sealed copy (left by
     * an interrupted seal) is rewritten.
     */
    synchronized void unseal(String harness) throws Exception {
        JSONObject state = readState(harness);
        if (state == null || !"sealed".equals(state.getString("state"))) return;
        int generation = state.getInt("generation");
        List<String> files = strings(state.getJSONArray("files")), all = CREDENTIALS.get(harness), unexpected = new ArrayList<>();
        List<byte[]> contents = new ArrayList<>();
        List<File> targets = new ArrayList<>(), links = new ArrayList<>();
        for (String path : files) {
            if (!all.contains(path)) throw new IOException(harness + ": the vault names a path that is not a credential path: " + path);
            byte[] copy = credential(harness, generation, path);
            contents.add(copy);
            File plain = checked(path, true);
            if (plain.isDirectory() && !isLink(plain)) throw new IOException(harness + ": directory at credential path " + path);
            if (!isLink(plain) && plain.exists() && !sameContent(plain, copy)) unexpected.add(path);
            targets.add(plain);
        }
        for (String path : all) {
            if (files.contains(path)) continue;
            File plain = checked(path, false);
            if (plain.isDirectory() && !isLink(plain)) throw new IOException(harness + ": directory at credential path " + path);
            if (isLink(plain)) links.add(plain); else if (plain.exists()) unexpected.add(path);
        }
        if (!unexpected.isEmpty()) throw new IOException(harness + ": unexpected plaintext at credential path " + unexpected
            + "; left in place and nothing was written. Move or delete it, then try again");
        List<String> failed = new ArrayList<>();
        for (File link : links) remove(link, failed);
        if (!failed.isEmpty()) throw new IOException(harness + ": could not remove a link at a credential path: " + failed);
        for (int i = 0; i < targets.size(); i++) writeNew(targets.get(i), contents.get(i)); // the rename replaces a link planted there; it never writes through it
        writeState(harness, state.put("state", "open"));
    }

    private boolean sameContent(File plain, byte[] copy) {
        try { return plain.isFile() && Arrays.equals(readNoFollow(plain, limit + 1), copy); } catch (Exception unreadable) { return false; }
    }

    /**
     * Records the harness's configuration as it is now (after its own session, so its own changes are accepted): the
     * SHA-256 and an encrypted copy of each CONFIG file (null if absent), and a digest of each TREES path. A symlink at
     * a config path, or inside a tree, is refused: the content behind it would not be covered.
     */
    synchronized void snapshot(String harness) throws Exception {
        // The number comes from the authenticated manifest, never from the unauthenticated header (PR #21 review R5-1, second half).
        JSONObject previous = readManifest(harness);
        int copies = previous == null ? 1 : previous.getInt("copies") + 1;
        File dir = new File(harnessDir(harness), "c" + copies);
        deleteTree(dir);
        directory(dir);
        SecretKey key = key(keyAlias(harness, "c", copies), true);
        JSONObject files = new JSONObject(), trees = new JSONObject();
        for (String path : CONFIG.get(harness)) {
            File config = checked(path, false);
            if (isLink(config)) throw new IOException(harness + ": config path is a symlink: " + path);
            if (config.isDirectory()) throw new IOException(harness + ": directory at config path " + path);
            if (!config.isFile()) { files.put(path, JSONObject.NULL); continue; }
            byte[] bytes = readNoFollow(config, limit);
            writeNew(new File(dir, id(path)), close(key, aad(harness, "config#" + copies, path), bytes));
            files.put(path, sha256(bytes));
        }
        List<String> treePaths = TREES.containsKey(harness) ? TREES.get(harness) : new ArrayList<String>();
        for (String path : treePaths) {
            File tree = checked(path, false);
            trees.put(path, tree.exists() || isLink(tree) ? treeDigest(tree) : JSONObject.NULL);
        }
        syncDir(harnessDir(harness));
        JSONObject manifest = new JSONObject().put("copies", copies).put("files", files).put("trees", trees);
        byte[] sealed = close(key, aad(harness, "manifest#" + copies, ""), manifest.toString().getBytes(StandardCharsets.UTF_8));
        writeNew(new File(harnessDir(harness), "manifest.bin"), withHeader(copies, sealed));
        retireKeys(harness, "c", copies);
        deleteOtherGenerations(harness, "c", copies);
    }

    /**
     * Compares the harness's configuration with its last snapshot and puts back whatever changed since: a changed file
     * gets the snapshot's copy (only if that copy has the manifest's hash), a file that appeared is deleted, a changed
     * tree is deleted (to be extracted again). Returns the paths it restored; empty if nothing changed, or if the harness
     * has never been in the vault. Once it has (state.bin exists), a missing, replaced or retired manifest is an error.
     */
    synchronized List<String> verify(String harness) throws Exception {
        List<String> changed = new ArrayList<>(), failed = new ArrayList<>();
        JSONObject manifest = readManifest(harness);
        if (manifest == null) {
            if (stateFile(harness).exists() || isLink(stateFile(harness))) throw new IOException(harness + ": integrity baseline missing");
            return changed;
        }
        removeStaging(CONFIG.get(harness), new ArrayList<String>(), failed);
        JSONObject files = manifest.getJSONObject("files"), trees = manifest.getJSONObject("trees");
        int copies = manifest.getInt("copies");
        for (Iterator<String> keys = files.keys(); keys.hasNext(); ) {
            String path = keys.next();
            Object expected = files.get(path);
            File config = checked(path, false);
            // A file over the limit is a mismatch without reading it, so it can still be replaced or removed (R3-3).
            String current = isLink(config) ? "link" : config.isFile() ? (config.length() > limit ? "oversized" : sha256(readNoFollow(config, limit)))
                : config.isDirectory() ? "directory" : null;
            if (expected == JSONObject.NULL ? current == null : expected.equals(current)) continue;
            byte[] wanted = null;
            if (expected != JSONObject.NULL) {
                // Decrypt and check the copy before touching the live file: a copy from another snapshot must not come
                // back (its key and associated data name its snapshot, and its hash must be the manifest's).
                File copy = new File(new File(harnessDir(harness), "c" + copies), id(path));
                wanted = open(key(keyAlias(harness, "c", copies), false), aad(harness, "config#" + copies, path), readNoFollow(copy, limit + BLOB_OVERHEAD));
                if (!expected.equals(sha256(wanted))) throw new IOException(harness + ": snapshot copy does not match the manifest: " + path);
            }
            if (isLink(config) || config.isFile()) remove(config, failed);
            else if (config.isDirectory()) deleteTree(config);
            if (wanted != null) writeNew(checked(path, true), wanted);
            changed.add(path);
        }
        for (Iterator<String> keys = trees.keys(); keys.hasNext(); ) {
            String path = keys.next();
            Object expected = trees.get(path);
            File tree = checked(path, false);
            String current;
            try { current = tree.exists() || isLink(tree) ? treeDigest(tree) : null; } catch (IOException link) { current = "link"; }
            if (expected == JSONObject.NULL ? current == null : expected.equals(current)) continue;
            deleteTree(tree);
            if (tree.exists() || isLink(tree)) failed.add(path);
            changed.add(path);
        }
        if (!failed.isEmpty()) throw new IOException(harness + ": could not remove " + failed);
        return changed;
    }

    // ---------------------------------------------------------------------------------------
    // Paths and files.

    /**
     * The file at path under base, after checking that base still resolves where it did and that no directory between
     * base and the file is a symlink. With create, missing directories are made. The leaf itself is not checked.
     */
    private File checked(String path, boolean create) throws Exception {
        if (isLink(base) || !base.getCanonicalPath().equals(baseCanonical)) throw new IOException("Base directory moved: " + base);
        for (String part : path.split("/", -1)) if (part.isEmpty() || part.equals(".") || part.equals("..")) throw new IOException("Invalid vault path: " + path);
        File current = base;
        String[] parts = path.split("/");
        for (int i = 0; i < parts.length - 1; i++) {
            current = new File(current, parts[i]);
            if (isLink(current)) throw new IOException("Redirected path " + path + ": " + parts[i] + " is a symlink");
            if (current.isDirectory()) continue;
            if (current.exists()) throw new IOException("Not a directory in " + path + ": " + parts[i]);
            if (!create) break; // absent, so the file is absent too
            directory(current);
            syncDir(current.getParentFile());
        }
        return new File(base, path);
    }

    /** The harness's vault directory, after the same checks for the vault directory. */
    private File harnessDir(String harness) throws Exception {
        if (isLink(vault) || !vault.getCanonicalPath().equals(vaultCanonical)) throw new IOException("Vault directory moved: " + vault);
        File dir = new File(vault, harness);
        if (isLink(dir)) throw new IOException("Vault directory of " + harness + " is a symlink");
        if (dir.isDirectory()) return dir;
        directory(dir);
        syncDir(vault); // the new entry must survive a power loss before any plaintext is deleted (R3-2)
        return dir;
    }

    /**
     * Writes a new staging file (exclusive, not following links), syncs it, renames it over the target and syncs the
     * directory, so the new name survives a power loss.
     */
    private void writeNew(File target, byte[] bytes) throws Exception { writeExclusive(target, bytes); }

    /** writeNew without a Vault: also used by VaultTest for its fixtures and result. */
    static void writeExclusive(File target, byte[] bytes) throws Exception {
        File staging = new File(target.getParentFile(), STAGING + Long.toHexString(RANDOM.nextLong() & Long.MAX_VALUE) + ".tmp");
        FileDescriptor fd = Os.open(staging.getAbsolutePath(), OsConstants.O_WRONLY | OsConstants.O_CREAT | OsConstants.O_EXCL
            | OsConstants.O_NOFOLLOW, 0600);
        try {
            int done = 0;
            while (done < bytes.length) done += Os.write(fd, bytes, done, bytes.length - done);
            Os.fsync(fd);
        } catch (Exception error) {
            staging.delete();
            throw error;
        } finally {
            Os.close(fd);
        }
        Os.rename(staging.getAbsolutePath(), target.getAbsolutePath());
        syncDir(target.getParentFile());
    }

    /** fsync on a directory, so entries created, renamed or removed in it are durable. */
    private static void syncDir(File dir) throws Exception {
        if (!dir.isDirectory()) return;
        FileDescriptor fd = Os.open(dir.getAbsolutePath(), OsConstants.O_RDONLY | OsConstants.O_NOFOLLOW | OsConstants.O_NONBLOCK, 0);
        try {
            if (!OsConstants.S_ISDIR(Os.fstat(fd).st_mode)) throw new IOException("Not a directory: " + dir);
            Os.fsync(fd);
        } finally {
            Os.close(fd);
        }
    }

    /** Reads a regular file of at most max bytes without following a link at its own name. */
    private static byte[] readNoFollow(File file, int max) throws Exception {
        // O_NONBLOCK: a FIFO planted here must fail at once, not block until a writer appears (PR #21 review R4-3).
        FileDescriptor fd = Os.open(file.getAbsolutePath(), OsConstants.O_RDONLY | OsConstants.O_NOFOLLOW | OsConstants.O_NONBLOCK, 0);
        try {
            if (!OsConstants.S_ISREG(Os.fstat(fd).st_mode)) throw new IOException("Not a regular file: " + file);
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[65536];
            int n;
            while ((n = Os.read(fd, buffer, 0, buffer.length)) > 0) {
                out.write(buffer, 0, n);
                if (out.size() > max) throw new IOException("File larger than " + max + " bytes: " + file);
            }
            return out.toByteArray();
        } finally {
            Os.close(fd);
        }
    }

    /** Deletes file (or the link at its name) and records its path in failed if it is still there afterwards. */
    private static void remove(File file, List<String> failed) {
        file.delete();
        if (file.exists() || isLink(file)) failed.add(file.getPath());
    }

    /**
     * python-dotenv (Vibe's key writer) puts the new .env content in a sibling ".tmp_*" file and renames it over .env, so a kill between
     * the flush and the rename leaves the API key in .vibe/.tmp_*. Such a file may be the only copy of a fresh key, and it is plaintext
     * in a home every harness can read, so it never stays and is never parked anywhere else in plaintext (DotenvResidue decides):
     * a complete leftover newer than .env (or with no .env) is renamed over .env, the rename the writer did not get to make, so the seal
     * that follows holds it as the new generation; an empty one, one that repeats .env, one older than .env and a fragment of a write that
     * never finished are returned to the caller, which deletes them only once the sealed copy exists. Where that cannot be established
     * (no .env to be sealed, a sealed copy that does not hold the leftover's lines, the same modification time with other content, an
     * unreadable or oversized file, a directory by that name) the file is left in place and reported with the UNRESOLVED prefix, so no
     * harness starts (fail closed). A link by that name is removed without being followed. Every move and removal is reported in notes.
     * Run by seal, so it is covered by the callers' quiet-process rule.
     */
    private List<File> recoverDotenvTemps(String harness, JSONObject state, List<String> notes) throws Exception {
        List<File> discard = new ArrayList<>();
        if (!"vibe".equals(harness)) return discard;
        File parent = checked(DOTENV_FILE, false).getParentFile();
        String[] names = parent.isDirectory() ? parent.list() : null;
        if (names == null) return discard;
        List<File> residues = new ArrayList<>();
        for (String name : names) if (name.startsWith(DOTENV_TEMP_PREFIX)) residues.add(new File(parent, name));
        // Oldest first: a later leftover is compared with what an earlier one made of .env.
        Collections.sort(residues, new java.util.Comparator<File>() {
            @Override public int compare(File a, File b) {
                long x = a.lastModified(), y = b.lastModified();
                return x != y ? Long.compare(x, y) : a.getName().compareTo(b.getName());
            }
        });
        boolean sealed = state != null && "sealed".equals(state.getString("state"));
        File env = checked(DOTENV_FILE, false);
        boolean changed = false;
        for (File residue : residues) {
            if (isLink(residue)) {
                removeOrThrow(residue, harness);
                notes.add("removed link " + residue.getPath());
                changed = true;
                continue;
            }
            if (!residue.isFile()) {
                notes.add(UNRESOLVED + harness + ": " + residue.getPath() + " is not a regular file; left in place");
                continue;
            }
            DotenvResidue.Verdict verdict;
            try {
                byte[] temp = readNoFollow(residue, limit);
                if (sealed) {
                    int generation = state.getInt("generation");
                    byte[] held = strings(state.getJSONArray("files")).contains(DOTENV_FILE) ? credential(harness, generation, DOTENV_FILE) : null;
                    verdict = DotenvResidue.decideSealed(temp, held);
                } else if (isLink(env) || (env.exists() && !env.isFile())) {
                    verdict = DotenvResidue.empty(temp) ? DotenvResidue.Verdict.EMPTY : DotenvResidue.Verdict.UNRESOLVED;
                } else {
                    byte[] current = env.isFile() ? readNoFollow(env, limit) : null;
                    verdict = DotenvResidue.decide(temp, residue.lastModified(), current, env.lastModified());
                }
            } catch (IOException unreadable) {
                verdict = DotenvResidue.Verdict.UNRESOLVED; // oversized, or not readable as a regular file
            }
            switch (verdict) {
                case EMPTY:
                    removeOrThrow(residue, harness);
                    notes.add("removed empty dotenv temporary file " + residue.getPath());
                    changed = true;
                    break;
                case PROMOTE:
                    Os.rename(residue.getAbsolutePath(), env.getAbsolutePath());
                    notes.add("dotenv temporary file " + residue.getPath() + " was newer and complete: it is now the credential file, sealed with it");
                    changed = true;
                    break;
                case DISCARD_AFTER_SEAL:
                    discard.add(residue);
                    break;
                default:
                    notes.add(UNRESOLVED + harness + ": dotenv temporary file " + residue.getPath() + " cannot be sealed or shown to be held by the sealed copy; left in place");
            }
        }
        if (changed) syncDir(parent);
        return discard;
    }

    /**
     * The second half of recoverDotenvTemps, after the seal (or, for a harness that was sealed already, after the leftovers were compared
     * with the sealed copy): deletes the leftovers, but only if the vault holds .env. Without it nothing is deleted.
     */
    private void finishDotenvTemps(String harness, List<File> discard, boolean sealedHoldsEnv, List<String> notes, List<String> failed) throws Exception {
        for (File residue : discard) {
            if (!sealedHoldsEnv) {
                notes.add(UNRESOLVED + harness + ": dotenv temporary file " + residue.getPath() + " is not held by a sealed copy; left in place");
                continue;
            }
            remove(residue, failed);
            notes.add("removed dotenv temporary file " + residue.getPath() + " (the sealed copy holds the credential file)");
        }
        if (!discard.isEmpty()) syncDir(checked(DOTENV_FILE, false).getParentFile());
    }

    private static void removeOrThrow(File file, String harness) throws IOException {
        file.delete();
        if (file.exists() || isLink(file)) throw new IOException(harness + ": could not remove " + file.getPath());
    }

    private static final String DOTENV_FILE = "harness/vibe/home/.vibe/.env";
    private static final String DOTENV_TEMP_PREFIX = ".tmp_";
    private static final String VIBE_TEMP_PREFIX = ".vibe-";
    private static final String VIBE_TEMP_SUFFIX = ".tmp";

    /**
     * Vibe 3.2.9 writes OIDC token updates through atomic_write_bytes() to a sibling ".vibe-<16 hex>.tmp" file (vibe/utils/io.py).
     * A crash mid-write can leave OIDC tokens there in plaintext: links are removed without following; any non-regular, unreadable,
     * oversized or credential-bearing (or truncated/unparseable) temp blocks admission (fail closed) until investigated.
     */
    private void checkVibeOidcTemps(String harness, List<String> notes) throws Exception {
        if (!"vibe".equals(harness)) return;
        File parent = checked(DOTENV_FILE, false).getParentFile();
        java.nio.file.attribute.BasicFileAttributes attributes;
        try {
            attributes = java.nio.file.Files.readAttributes(parent.toPath(), java.nio.file.attribute.BasicFileAttributes.class, java.nio.file.LinkOption.NOFOLLOW_LINKS);
        } catch (java.nio.file.NoSuchFileException absent) {
            return; // confirmed absent
        } catch (IOException | RuntimeException unreadable) {
            notes.add(UNRESOLVED + harness + ": Vibe credential directory " + parent.getPath() + " cannot be checked; left in place");
            return;
        }
        if (!attributes.isDirectory()) {
            String kind = attributes.isSymbolicLink() ? "a link" : attributes.isRegularFile() ? "a file" : "a special file";
            notes.add(UNRESOLVED + harness + ": Vibe credential directory " + parent.getPath() + " is " + kind + ", not a directory; left in place");
            return;
        }
        String[] names = parent.list();
        if (names == null) {
            notes.add(UNRESOLVED + harness + ": Vibe credential directory " + parent.getPath() + " cannot be listed; left in place");
            return;
        }
        boolean changed = false;
        for (String name : names) {
            if (!name.startsWith(VIBE_TEMP_PREFIX) || !name.endsWith(VIBE_TEMP_SUFFIX)) continue;
            File residue = new File(parent, name);
            if (isLink(residue)) {
                removeOrThrow(residue, harness);
                notes.add("removed link " + residue.getPath());
                changed = true;
                continue;
            }
            boolean holds;
            if (!residue.isFile()) holds = true;
            else {
                try { holds = SignOutFiles.holdsVibeOidcTemp(readNoFollow(residue, limit)); }
                catch (IOException unreadable) { holds = true; }
            }
            if (holds) notes.add(UNRESOLVED + harness + ": atomic write temporary file " + residue.getPath() + " may hold credentials; left in place");
        }
        if (changed) syncDir(parent);
    }

    /** Removes staging files (possibly plaintext from an interrupted write) next to the given paths. */
    private void removeStaging(List<String> paths, List<String> notes, List<String> failed) throws Exception {
        for (String path : paths) {
            File parent = checked(path, false).getParentFile();
            String[] names = parent.isDirectory() ? parent.list() : null;
            boolean removed = false;
            if (signOutStagingPaths().contains(path + SIGNOUT_STAGING_SUFFIX)) { // Pi's and Vibe's sign-out staging path only
                File staged = new File(parent, new File(path).getName() + SIGNOUT_STAGING_SUFFIX);
                // One no-follow lstat: nothing there or a regular file (removed) passes; anything else blocks, left in place.
                java.nio.file.attribute.BasicFileAttributes attributes = null;
                try {
                    attributes = java.nio.file.Files.readAttributes(staged.toPath(), java.nio.file.attribute.BasicFileAttributes.class, java.nio.file.LinkOption.NOFOLLOW_LINKS);
                } catch (java.nio.file.NoSuchFileException absent) {
                    // confirmed absent
                } catch (IOException unreadable) {
                    notes.add(UNRESOLVED + "the sign-out staging path " + path + SIGNOUT_STAGING_SUFFIX + " cannot be checked; left in place");
                }
                if (attributes != null && attributes.isRegularFile()) {
                    remove(staged, failed);
                    notes.add("removed sign-out staging file " + staged.getPath());
                    removed = true;
                } else if (attributes != null) {
                    String kind = attributes.isSymbolicLink() ? "a link" : attributes.isDirectory() ? "a directory" : "a special file";
                    notes.add(UNRESOLVED + "the sign-out staging path " + path + SIGNOUT_STAGING_SUFFIX + " is " + kind + ", not a file; left in place");
                }
            }
            if (names != null) for (String name : names) if (name.startsWith(STAGING)) {
                File residue = new File(parent, name);
                remove(residue, failed);
                notes.add("removed staging file " + residue.getPath());
                removed = true;
            }
            if (removed) syncDir(parent);
        }
    }

    // ---------------------------------------------------------------------------------------
    // Storage and encryption.

    static String id(String path) throws IOException { return sha256(path.getBytes(StandardCharsets.UTF_8)).substring(0, 32) + ".bin"; }

    /** The decrypted credential file at path from generation n, read from disk. */
    private byte[] credential(String harness, int generation, String path) throws Exception {
        File blob = new File(new File(harnessDir(harness), "g" + generation), id(path));
        return open(key(keyAlias(harness, "g", generation), false), aad(harness, "credential#" + generation, path),
            readNoFollow(blob, limit + BLOB_OVERHEAD));
    }

    private File stateFile(String harness) throws Exception { return new File(harnessDir(harness), "state.bin"); }

    /**
     * state.bin is "<n>\n" and the state, sealed with generation n's key, open or sealed alike (PR #21 review R3-1): a
     * state saved earlier and put back names a retired key, so it fails closed before anything is deleted or allocated.
     */
    private JSONObject readState(String harness) throws Exception {
        File file = stateFile(harness);
        if (!file.exists() && !isLink(file)) { refuseOrphanedData(harness); return null; }
        byte[] bytes = readNoFollow(file, 1 << 20);
        int generation = header(bytes, harness), start = String.valueOf(generation).length() + 1;
        JSONObject state = new JSONObject(new String(open(key(keyAlias(harness, "g", generation), false), aad(harness, "state#" + generation, ""),
            Arrays.copyOfRange(bytes, start, bytes.length)), StandardCharsets.UTF_8));
        if (state.getInt("generation") != generation) throw new IOException(harness + ": state does not match its header");
        // An app death between a commit and its key retirement left older keys behind: retire them now (R4-2).
        retireKeys(harness, "g", generation);
        return state;
    }

    private void writeState(String harness, JSONObject state) throws Exception {
        int generation = state.getInt("generation");
        writeNew(stateFile(harness), withHeader(generation, close(key(keyAlias(harness, "g", generation), false),
            aad(harness, "state#" + generation, ""), state.toString().getBytes(StandardCharsets.UTF_8))));
    }

    /**
     * The rule (PR #21 review R5-1; third review, M1): credential generations (g<n>) and the blobs they hold are never
     * deleted or overwritten unless an authentic state.bin names them as superseded (a committed newer generation) or the
     * harness is being unsealed after authentication. Exceptions, none of which touches a committed generation: (1) snapshot
     * data (manifest.bin, c<n>) is reset by snapshot, under the authenticated manifest or from scratch when there is none;
     * (2) advancing a generation deletes the unnamed residue in the next generation's directory, left by a seal killed before
     * its commit; (3) staging files are removed by name prefix; (4) the test vault's own reset deletes its fake folder with no
     * state; (5) "baseline only" below is decided by names alone, so a generation renamed to look like c<n> would pass, while
     * an existing g<n> cannot be hidden by adding baseline files; (6) switching the vault off retires snapshot data only
     * (retireBaseline: manifest.bin, c<n>, their keys) after every harness is unsealed, and marks the authenticated open state.
     * So a missing state.bin is read as "never enrolled" only if the harness's vault directory holds nothing but a baseline
     * (manifest.bin and snapshots c<n>, which enrolment takes before the first seal) and staging files. Anything else, above
     * all a generation g<n>, refuses before anything is changed, whatever sits at the credential paths: plaintext can be an
     * unrelated file, a directory or the planted copy of a lost sign-in, and a seal would delete the only sealed copy.
     * There is no automatic recovery and no app action to clear a harness's vault folder (backlog §7). A seal killed before
     * its first commit leaves such a generation too, with the plaintext still in place and an intact orphaned generation; it
     * is refused the same way.
     */
    private void refuseOrphanedData(String harness) throws Exception {
        String[] names = harnessDir(harness).list();
        if (names == null) throw new IOException(harness + ": the vault directory cannot be read; nothing was changed");
        for (String name : names) {
            if (name.equals("manifest.bin") || name.matches("c[0-9]+") || name.startsWith(STAGING)) continue;
            throw new IOException(harness + ": the vault's state file is missing but the vault still holds " + name + "; nothing was changed. "
                + "The sealed copy cannot be used without that file. If the harness's sign-in is still in its home, it is untouched. "
                + "There is no app action yet to clear this harness's folder in the vault: the owner restores state.bin, or, only while the sign-in in the home is present and working, "
                + "moves files/vault/<harness> aside by hand (adb run-as); signing in again is needed only if the sign-in in the home is gone too");
        }
    }

    /** The decimal number on the first line of a state or manifest file. */
    private static int header(byte[] bytes, String harness) throws IOException {
        String text = new String(bytes, 0, Math.min(bytes.length, 12), StandardCharsets.ISO_8859_1);
        int end = text.indexOf('\n');
        if (end < 1 || !text.substring(0, end).matches("[0-9]{1,9}")) throw new IOException(harness + ": damaged vault file header");
        return Integer.parseInt(text.substring(0, end));
    }

    private static byte[] withHeader(int number, byte[] sealed) {
        byte[] header = (number + "\n").getBytes(StandardCharsets.US_ASCII);
        byte[] file = new byte[header.length + sealed.length];
        System.arraycopy(header, 0, file, 0, header.length);
        System.arraycopy(sealed, 0, file, header.length, sealed.length);
        return file;
    }

    /** The snapshot number manifest.bin names, or 0 if there is none (a damaged header is an error). */
    private int latestSnapshot(String harness) throws Exception {
        File file = new File(harnessDir(harness), "manifest.bin");
        if (!file.exists() && !isLink(file)) return 0;
        return header(readNoFollow(file, 1 << 20), harness);
    }

    /**
     * Null only if there is nothing at manifest.bin. Anything else that is not the current manifest (a directory, a
     * damaged blob, a manifest whose snapshot key was retired) is an error.
     */
    private JSONObject readManifest(String harness) throws Exception {
        File file = new File(harnessDir(harness), "manifest.bin");
        if (!file.exists() && !isLink(file)) return null;
        byte[] bytes = readNoFollow(file, 1 << 20);
        int copies = latestSnapshot(harness), start = String.valueOf(copies).length() + 1;
        JSONObject manifest = new JSONObject(new String(open(key(keyAlias(harness, "c", copies), false), aad(harness, "manifest#" + copies, ""),
            Arrays.copyOfRange(bytes, start, bytes.length)), StandardCharsets.UTF_8));
        if (manifest.getInt("copies") != copies) throw new IOException(harness + ": manifest does not match its header");
        retireKeys(harness, "c", copies);
        return manifest;
    }

    private void deleteOtherGenerations(String harness, String prefix, int keep) throws Exception {
        File[] entries = harnessDir(harness).listFiles();
        if (entries != null) for (File entry : entries)
            if (entry.getName().matches(prefix + "[0-9]+") && !entry.getName().equals(prefix + keep)) deleteTree(entry);
    }

    private String keyAlias(String harness, String kind, int number) { return alias + "." + harness + "." + kind + number; }

    /** Deletes the harness's generation or snapshot keys other than keep: what they encrypted can no longer come back. */
    private void retireKeys(String harness, String kind, int keep) throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        String prefix = alias + "." + harness + "." + kind;
        for (String name : Collections.list(store.aliases()))
            if (name.startsWith(prefix) && name.substring(prefix.length()).matches("[0-9]+") && !name.equals(prefix + keep)) store.deleteEntry(name);
    }

    /** The Keystore key named name; created if missing and create, otherwise a missing key is an error (retired). */
    private static SecretKey key(String name, boolean create) throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(name)) return ((KeyStore.SecretKeyEntry) store.getEntry(name, null)).getSecretKey();
        if (!create) throw new IOException("No vault key " + name + " (retired or never made)");
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        // No user authentication: sessions run with nobody at the device.
        generator.init(new KeyGenParameterSpec.Builder(name, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).build());
        return generator.generateKey();
    }

    private static byte[] aad(String harness, String kind, String path) {
        return (harness + "\0" + kind + "\0" + path).getBytes(StandardCharsets.UTF_8);
    }

    /** Version byte, IV length, IV (chosen by Keystore), ciphertext with tag. */
    private static byte[] close(SecretKey key, byte[] aad, byte[] plain) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key);
        cipher.updateAAD(aad);
        byte[] sealed = cipher.doFinal(plain), iv = cipher.getIV();
        byte[] blob = new byte[2 + iv.length + sealed.length];
        blob[0] = 1;
        blob[1] = (byte) iv.length;
        System.arraycopy(iv, 0, blob, 2, iv.length);
        System.arraycopy(sealed, 0, blob, 2 + iv.length, sealed.length);
        return blob;
    }

    private static byte[] open(SecretKey key, byte[] aad, byte[] blob) throws Exception {
        if (blob.length < 2 || blob[0] != 1 || blob[1] < 12 || blob.length < 2 + blob[1] + 16) throw new IOException("Malformed vault blob");
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, blob, 2, blob[1]));
        cipher.updateAAD(aad);
        return cipher.doFinal(blob, 2 + blob[1], blob.length - 2 - blob[1]);
    }

    static boolean isLink(File file) {
        try { return OsConstants.S_ISLNK(Os.lstat(file.getAbsolutePath()).st_mode); } catch (Exception absent) { return false; }
    }

    /** SHA-256 over the tree's sorted entries: path, type and content. A symlink anywhere in it is an IOException, except in a
     *  LINKED_TREES tree, where a link to a libvibe_*.so of an app's library folder counts by its text. */
    private static String treeDigest(File root) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        addTree(digest, root, "", LINKED_TREES.contains(root.getName()));
        return hex(digest.digest());
    }

    private static void addTree(MessageDigest digest, File file, String name, boolean links) throws Exception {
        if (isLink(file)) {
            String target = links ? Os.readlink(file.getAbsolutePath()) : null;
            if (target == null || !LIBRARY_LINK.matcher(target).matches()) throw new IOException("Symlink in tree: " + name);
            digest.update(("L " + name + "\0" + target + "\0").getBytes(StandardCharsets.UTF_8));
            return;
        }
        if (file.isDirectory()) {
            digest.update(("D " + name + "\0").getBytes(StandardCharsets.UTF_8));
            String[] children = file.list();
            if (children == null) return;
            Arrays.sort(children);
            for (String child : children) addTree(digest, new File(file, child), name + "/" + child, links);
            return;
        }
        // Only regular files, opened without blocking: a FIFO or device in the tree is an error (a change), not a hang.
        MessageDigest content = MessageDigest.getInstance("SHA-256");
        FileDescriptor fd = Os.open(file.getAbsolutePath(), OsConstants.O_RDONLY | OsConstants.O_NOFOLLOW | OsConstants.O_NONBLOCK, 0);
        try {
            if (!OsConstants.S_ISREG(Os.fstat(fd).st_mode)) throw new IOException("Not a regular file in tree: " + name);
            byte[] buffer = new byte[65536];
            int n;
            while ((n = Os.read(fd, buffer, 0, buffer.length)) > 0) content.update(buffer, 0, n);
        } finally {
            Os.close(fd);
        }
        digest.update(("F " + name + "\0" + hex(content.digest()) + "\0").getBytes(StandardCharsets.UTF_8));
    }

    static String sha256(byte[] data) throws IOException {
        try { return hex(MessageDigest.getInstance("SHA-256").digest(data)); } catch (Exception error) { throw new IOException(error); }
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder();
        for (byte b : bytes) text.append(String.format(Locale.ROOT, "%02x", b));
        return text.toString();
    }

    private static List<String> strings(JSONArray array) throws Exception {
        List<String> list = new ArrayList<>();
        for (int i = 0; i < array.length(); i++) list.add(array.getString(i));
        return list;
    }

    /**
     * The vault as sessions use it, behind the owner's switch (owner decision D22, 18 October 2026: the real sign-ins
     * are never read, listed or moved until the owner is present and says go). The mode is kept in device-protected
     * storage, like Always on's flag:
     *   "off"   the default. No session, no startup sweep and no status call touches the vault or a harness home for it.
     *   "on"    the real vault: base files/, vault files/vault, Keystore keys phoneagent-vault.*.
     *   "test"  debuggable lab build only: fake homes this class makes itself under files/vault-wiring-test/ (the real
     *           relative paths of all five harnesses, sealed and snapshotted), so sessions can run through the wiring with
     *           no real sign-in. A harness the vault does not know (the job server's test shell) runs as the stand-in
     *           harness if one was given, otherwise as none.
     * Moves (action=vault), under the session gate with no other app process alive: off to on changes only the flag (the
     * first session after it seals the other harnesses); on to off first puts back every sealed harness, and stays on if
     * any cannot be put back; off or test to test makes new fakes; test to off deletes them.
     */
    static final class Gate {
        static final String OFF = "off", ON = "on", TEST = "test";
        private static final String PREFS = "vault", MODE = "mode", STAND_IN = "stand_in";
        private static final String ALIAS = "phoneagent-vault", TEST_ALIAS = "phoneagent-vault-wiring-test", TEST_DIR = "vault-wiring-test";

        private Gate() { }

        private static SharedPreferences prefs(Context context) {
            return context.createDeviceProtectedStorageContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        }

        static String mode(Context context) { return prefs(context).getString(MODE, OFF); }

        /** The vault for the current mode, or null while it is off. An unknown mode is an error, never "off". */
        static Vault open(Context context) throws Exception {
            String mode = mode(context);
            File files = context.getFilesDir();
            if (OFF.equals(mode)) return null;
            if (ON.equals(mode)) return new Vault(files, new File(files, "vault"), ALIAS);
            if (TEST.equals(mode)) {
                // Hard guard: the test vault may only resolve under files/vault-wiring-test, never the real homes.
                File root = new File(files, TEST_DIR);
                if (isLink(root) || !root.getCanonicalPath().equals(files.getCanonicalPath() + File.separator + TEST_DIR))
                    throw new IOException("The test vault is not at files/" + TEST_DIR + "; refusing to use it");
                return new Vault(new File(root, "base"), new File(root, "vault"), TEST_ALIAS);
            }
            throw new IOException("Unknown vault mode: " + mode);
        }

        /**
         * Throws unless no process of the app's UID is alive: the vault's checks assume none runs while it works (backlog §9).
         * Every vault operation (a session's before and after steps, the startup sweep, the switch) asks first, so a
         * survivor of an earlier session blocks all of them until it is gone. The startup sweep finishing does not mean quiet.
         */
        static void requireQuiet() throws IOException {
            List<Integer> alive = ProcessSupervisor.appProcesses();
            if (!alive.isEmpty()) throw new IOException("Processes of the app are still running " + alive + "; nothing in the vault moves while any runs");
        }

        /** Session admission with the vault on or in test mode: refused while a process of an earlier session is alive. Off: no check. */
        static void admit(Context context) throws IOException {
            if (!OFF.equals(mode(context))) requireQuiet();
        }

        /**
         * The vault harness a session of this harness runs as: itself; the test mode's stand-in for the test shell; else none.
         * Under the REAL vault (mode on) the test shell therefore runs as no harness: prepare seals all five, nothing is verified
         * or unsealed, and nothing is sealed or snapshotted afterwards, so a job there is an attacker with no sign-in whose
         * changes are not accepted as a baseline (tamper_test.py's script attacker relies on this). The test shell exists only
         * in the job server's test mode, a debuggable lab build with an explicit extra.
         */
        static String harnessFor(Context context, String harness) {
            if (CREDENTIALS.containsKey(harness)) return harness;
            return TEST.equals(mode(context)) ? prefs(context).getString(STAND_IN, null) : null;
        }

        static String message(Exception error) { return error.getMessage() != null ? error.getMessage() : error.getClass().getName(); }

        /** Total size of the regular files under dir, following no link; 0 if there are none. Measurement only. */
        static long bytes(File dir) {
            if (isLink(dir)) return 0;
            File[] entries = dir.listFiles();
            if (entries == null) return dir.isFile() ? dir.length() : 0;
            long total = 0;
            for (File entry : entries) total += bytes(entry);
            return total;
        }

        /**
         * The startup sweep's part (backlog §7): seals every harness a crash left open. Null while the vault is off. Never
         * throws; an error is in the result, and the next session fails closed on the same error.
         */
        static JSONObject sealAfterCrash(Context context) {
            try {
                Vault vault = open(context);
                if (vault == null) return null;
                JSONObject result = new JSONObject().put("mode", mode(context));
                try { requireQuiet(); } catch (IOException busy) { return result.put("skipped", message(busy)); }
                long start = System.nanoTime();
                List<String> notes = vault.prepare(null);
                List<String> blocking = unresolved(notes);
                if (!blocking.isEmpty()) result.put("unresolved", new JSONArray(blocking));
                return result.put("seal_millis", (System.nanoTime() - start) / 1_000_000).put("notes", new JSONArray(notes)).put("vault_bytes", vault.size());
            } catch (Exception error) {
                try { return new JSONObject().put("error", message(error)); } catch (Exception ignored) { return null; }
            }
        }

        /**
         * action=vault: on, off, test or status. The caller holds the session gate with no session alive and the startup
         * sweep done. Returns the status record (also for the moves); throws, leaving the mode as it was, if the move failed.
         * status never reads or lists a credential file: with the vault on it reads only the vault's own state files.
         */
        static JSONObject apply(Context context, String value, String standIn) throws Exception {
            if (!Arrays.asList(ON, OFF, TEST, "status").contains(value)) throw new IOException("vault needs on, off, test or status");
            if (standIn != null && !CREDENTIALS.containsKey(standIn)) throw new IOException("Unknown vault_harness " + standIn);
            String mode = mode(context);
            JSONArray putBack = null;
            if (!"status".equals(value)) requireQuiet();
            if (ON.equals(value)) {
                if (TEST.equals(mode)) throw new IOException("The test vault is on: send vault=off first");
                if (OFF.equals(mode)) save(context, ON, null);
            } else if (OFF.equals(value)) {
                if (ON.equals(mode)) {
                    putBack = unsealAll(context);
                    retireBaselines(context); // after everything is put back: edits made while off become the next baseline
                    save(context, OFF, null);
                } else if (TEST.equals(mode)) {
                    clearTest(context);
                    save(context, OFF, null);
                }
            } else if (TEST.equals(value)) {
                if (ON.equals(mode)) throw new IOException("The real vault is on: send vault=off first (it puts every sign-in back)");
                if ((context.getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) == 0) throw new IOException("The test vault needs a debuggable build");
                save(context, OFF, null); // while the fakes are made, no session may use half of them
                clearTest(context);
                makeTest(context);
                save(context, TEST, standIn);
            }
            JSONObject status = status(context);
            if (putBack != null) status.put("put_back", putBack).put("baselines", "retired: edits made to a harness's configuration while the vault is off are accepted as the new baseline when it is switched on again");
            return status;
        }

        static JSONObject status(Context context) throws Exception {
            String mode = mode(context);
            JSONObject status = new JSONObject().put("mode", mode).put("time_utc", SessionStore.now());
            if (TEST.equals(mode)) status.put("stand_in", prefs(context).getString(STAND_IN, "none"));
            if (OFF.equals(mode)) return status;
            Vault vault = open(context);
            JSONObject harnesses = new JSONObject();
            for (String harness : CREDENTIALS.keySet()) {
                try { harnesses.put(harness, vault.state(harness)); } catch (Exception error) { harnesses.put(harness, "error: " + message(error)); }
            }
            return status.put("harnesses", harnesses).put("vault_bytes", vault.size());
        }

        private static void save(Context context, String mode, String standIn) throws IOException {
            String previousMode = mode(context), previousStandIn = prefs(context).getString(STAND_IN, null);
            SharedPreferences.Editor editor = prefs(context).edit().putString(MODE, mode);
            if (standIn != null) editor.putString(STAND_IN, standIn); else editor.remove(STAND_IN);
            if (editor.commit()) return;
            // A failed commit() leaves the new value in memory; put the old one back, so no later write persists it.
            SharedPreferences.Editor undo = prefs(context).edit().putString(MODE, previousMode);
            if (previousStandIn != null) undo.putString(STAND_IN, previousStandIn); else undo.remove(STAND_IN);
            undo.apply();
            throw new IOException("Could not save the vault setting");
        }

        /** Puts back every sealed harness of the real vault; throws, naming each that could not be, if any failed. */
        private static JSONArray unsealAll(Context context) throws Exception {
            Vault vault = open(context);
            JSONArray putBack = new JSONArray();
            JSONObject failed = new JSONObject();
            for (String harness : CREDENTIALS.keySet()) {
                try {
                    if ("sealed".equals(vault.state(harness))) { vault.unseal(harness); putBack.put(harness); }
                } catch (Exception error) { failed.put(harness, message(error)); }
            }
            if (failed.length() > 0) throw new IOException("The vault stays on; could not put back " + failed);
            return putBack;
        }

        /** After unsealAll: retires every harness's integrity baseline (snapshot data only); throws, naming each that failed, if any did. */
        private static void retireBaselines(Context context) throws Exception {
            Vault vault = open(context);
            JSONObject failed = new JSONObject();
            for (String harness : CREDENTIALS.keySet()) {
                try { vault.retireBaseline(harness); } catch (Exception error) { failed.put(harness, message(error)); }
            }
            if (failed.length() > 0) throw new IOException("The vault stays on; could not retire the baselines " + failed);
        }

        private static void clearTest(Context context) throws Exception {
            File root = new File(context.getFilesDir(), TEST_DIR);
            deleteTree(root);
            if (root.exists() || isLink(root)) throw new IOException("Cannot remove " + root);
            KeyStore store = KeyStore.getInstance("AndroidKeyStore");
            store.load(null);
            for (String name : Collections.list(store.aliases())) if (name.startsWith(TEST_ALIAS + ".")) store.deleteEntry(name);
        }

        /** Fake sign-ins and configuration at the real relative paths of all five harnesses, then sealed and snapshotted. */
        private static void makeTest(Context context) throws Exception {
            File root = directory(new File(context.getFilesDir(), TEST_DIR));
            File base = directory(new File(root, "base")), vaultDirectory = directory(new File(root, "vault"));
            for (Map.Entry<String, List<String>> entry : CREDENTIALS.entrySet()) {
                for (String path : entry.getValue()) {
                    byte[] noise = new byte[24];
                    RANDOM.nextBytes(noise);
                    fixture(base, path, ("FAKE-" + entry.getKey() + "-" + hex(noise)).getBytes(StandardCharsets.UTF_8));
                }
            }
            for (List<String> paths : CONFIG.values()) fixture(base, paths.get(0), "{\"fake\": \"config\"}\n".getBytes(StandardCharsets.UTF_8));
            fixture(base, "pi-runtime/0000/cli.js", "console.log('fake pi');\n".getBytes(StandardCharsets.UTF_8));
            Vault vault = new Vault(base, vaultDirectory, TEST_ALIAS);
            vault.prepare(null);
        }

        private static void fixture(File base, String path, byte[] bytes) throws Exception {
            File file = new File(base, path);
            directory(file.getParentFile());
            writeExclusive(file, bytes);
        }
    }
}
