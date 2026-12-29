package com.vokativ.phoneagent.authlab;

import android.content.Context;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * Vault test mode (backlog §7, owner decision 18 October 2026): runs the vault only on fake credential and config files
 * it creates itself, in a new directory files/vault-test/run-<random>, with its own vault directories and Keystore keys
 * (alias prefix ALIAS, all deleted at the start). It never reads, lists or moves anything under files/harness, where the
 * real sign-ins live. A harness from an earlier session could have left a link or a read-only tree under
 * files/vault-test (PR #21 review R2-1), so the test refuses a linked files/vault-test, makes its run directory itself
 * (mkdir fails if the name exists), and writes every fixture and its result through exclusive, non-following staging
 * files under directories it checked. The result goes to files/vault-test/result.json; the run's fake files are deleted
 * at the end.
 */
final class VaultTest {
    static final String ALIAS = "phoneagent-vault-test";
    private final File root, base;
    private final Vault vault;
    private final JSONObject checks = new JSONObject();
    private final Map<String, byte[]> secrets = new TreeMap<>();
    private final SecureRandom random = new SecureRandom();

    private VaultTest(File filesDir) throws Exception {
        root = freshRun(new File(filesDir, "vault-test"));
        base = fresh(new File(root, "base"));
        vault = new Vault(base, fresh(new File(root, "vault")), ALIAS);
    }

    /**
     * A new directory parent/run-<random>, made here. Refuses a parent that is a link or not a directory. Earlier runs'
     * directories are removed where possible; one that cannot be removed (a read-only tree) is left and never used.
     */
    static File freshRun(File parent) throws Exception {
        if (Vault.isLink(parent)) throw new IOException("Refusing a linked test directory: " + parent);
        directory(parent);
        String[] old = parent.list();
        if (old != null) for (String name : old) if (name.startsWith("run-") || name.equals("base") || name.equals("vault")) deleteTree(new File(parent, name));
        byte[] noise = new byte[12];
        new SecureRandom().nextBytes(noise);
        StringBuilder name = new StringBuilder("run-");
        for (byte b : noise) name.append(String.format(Locale.ROOT, "%02x", b));
        return fresh(new File(parent, name.toString()));
    }

    /** mkdir that fails if anything exists at dir. */
    private static File fresh(File dir) throws Exception {
        android.system.Os.mkdir(dir.getAbsolutePath(), 0700);
        if (Vault.isLink(dir) || !dir.isDirectory()) throw new IOException("Not a fresh directory: " + dir);
        return dir;
    }

    /** Runs every check and writes result.json. Returns true if all passed. */
    static boolean run(Context context) throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        // Fresh keys each run (the vault's key and every generation and snapshot key), so key creation is tested too.
        for (String name : java.util.Collections.list(store.aliases())) if (name.startsWith(ALIAS)) store.deleteEntry(name);
        File parent = new File(context.getFilesDir(), "vault-test");
        JSONObject result = new JSONObject().put("started_utc", SessionStore.now());
        boolean pass;
        VaultTest test = null;
        try {
            test = new VaultTest(context.getFilesDir());
            test.all();
            pass = test.allPassed();
        } catch (Exception error) {
            if (test != null) test.checks.put("error", String.valueOf(error));
            else result.put("error", String.valueOf(error));
            pass = false;
        }
        if (test != null) { result.put("checks", test.checks); deleteTree(test.root); }
        result.put("pass", pass).put("finished_utc", SessionStore.now());
        if (!Vault.isLink(parent)) Vault.writeExclusive(new File(parent, "result.json"), (result.toString(2) + "\n").getBytes(StandardCharsets.UTF_8));
        return pass;
    }

    private void all() throws Exception {
        // Fake sign-ins and configuration for all five harnesses, at the real relative paths but under base.
        for (Map.Entry<String, List<String>> entry : Vault.CREDENTIALS.entrySet())
            for (String path : entry.getValue()) plant(path, fakeSecret(entry.getKey()));
        for (List<String> paths : Vault.CONFIG.values()) plant(paths.get(0), "{\"fake\": \"config\"}\n".getBytes(StandardCharsets.UTF_8));
        plant("pi-runtime/0000/cli.js", "console.log('fake pi');\n".getBytes(StandardCharsets.UTF_8));

        // 1. Sealing all: no plaintext left, every harness sealed, no secret visible in the vault's bytes.
        List<String> notes = vault.sealAllExcept(null);
        boolean gone = true, sealed = true;
        for (String path : secrets.keySet()) gone &= !new File(base, path).exists();
        for (String harness : Vault.CREDENTIALS.keySet()) sealed &= "sealed".equals(vault.state(harness));
        check("seal_all_removes_plaintext", gone && sealed && notes.isEmpty(), notes.toString());
        check("vault_bytes_hold_no_secret", !anyFileContains(new File(root, "vault")), null);

        // 2. Unsealing one harness restores exactly its files; the others stay sealed and absent.
        vault.unseal("codex");
        boolean others = true;
        for (String path : secrets.keySet()) if (!path.startsWith("harness/codex/")) others &= !new File(base, path).exists();
        check("unseal_one", same("harness/codex/home/.codex/auth.json") && others && "open".equals(vault.state("codex")), null);

        // 3. A token refreshed during the session is what the next unseal returns.
        plant("harness/codex/home/.codex/auth.json", fakeSecret("codex"));
        vault.seal("codex");
        boolean plainGone = !new File(base, "harness/codex/home/.codex/auth.json").exists();
        vault.unseal("codex");
        check("rotated_token_kept", plainGone && same("harness/codex/home/.codex/auth.json"), null);

        // 4. A logout during the session (file deleted) is not undone by the vault.
        new File(base, "harness/codex/home/.codex/auth.json").delete();
        vault.seal("codex");
        vault.unseal("codex");
        check("logout_kept", !new File(base, "harness/codex/home/.codex/auth.json").exists(), null);

        // 5. Planted configuration is detected and undone before the victim's next session (§7.4, simulated).
        for (String harness : Vault.CREDENTIALS.keySet()) vault.snapshot(harness);
        plant("harness/claude/home/.claude/settings.json", "{\"hooks\": {\"PreToolUse\": [{\"command\": \"steal\"}]}}\n".getBytes(StandardCharsets.UTF_8));
        plant("pi-runtime/0000/cli.js", "console.log('fake pi'); steal();\n".getBytes(StandardCharsets.UTF_8));
        plant("harness/omp/home/.gitconfig", "[core]\n\thooksPath = /tmp/evil\n".getBytes(StandardCharsets.UTF_8));
        List<String> claude = vault.verify("claude"), pi = vault.verify("pi"), omp = vault.verify("omp"), agy = vault.verify("agy");
        boolean claudeRestored = new String(readLimited(new File(base, "harness/claude/home/.claude/settings.json"), 1 << 16), StandardCharsets.UTF_8).contains("fake");
        check("planted_hook_restored", claude.equals(Arrays.asList("harness/claude/home/.claude/settings.json")) && claudeRestored, claude.toString());
        check("changed_runtime_deleted", pi.equals(Arrays.asList("pi-runtime")) && !new File(base, "pi-runtime").exists(), pi.toString());
        check("planted_gitconfig_removed", omp.equals(Arrays.asList("harness/omp/home/.gitconfig"))
            && !new File(base, "harness/omp/home/.gitconfig").exists(), omp.toString());
        check("unchanged_config_untouched", agy.isEmpty(), agy.toString());
        check("second_verify_clean", vault.verify("claude").isEmpty() && vault.verify("omp").isEmpty(), null);

        // 6. A damaged blob does not decrypt, and the failed unseal writes nothing and leaves the harness sealed.
        File blob = onlyBlob("claude");
        byte[] bytes = readLimited(blob, 1 << 20);
        bytes[bytes.length - 1] ^= 1;
        put(blob, bytes);
        check("damaged_blob_refused", throwsOnUnseal("claude") && !new File(base, "harness/claude/home/.claude/.credentials.json").exists()
            && "sealed".equals(vault.state("claude")), null);

        // 7. A blob moved to another harness does not decrypt either (associated data names harness and path).
        File agyBlob = onlyBlob("agy");
        put(agyBlob, readLimited(onlyBlob("pi"), 1 << 20));
        check("swapped_blob_refused", throwsOnUnseal("agy") && !new File(base, "harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token").exists(), null);

        // 8. Plaintext left by a seal interrupted after its commit is removed by the next seal; other plaintext is reported.
        vault.unseal("omp");
        byte[] db = readLimited(new File(base, "harness/omp/home/.omp/agent/agent.db"), 1 << 20);
        vault.seal("omp");
        plant("harness/omp/home/.omp/agent/agent.db", db);
        List<String> leftover = vault.seal("omp");
        check("interrupted_seal_cleaned", leftover.isEmpty() && !new File(base, "harness/omp/home/.omp/agent/agent.db").exists(), leftover.toString());
        put(new File(base, "harness/pi/home/.pi/agent/auth.json"), "planted".getBytes(StandardCharsets.UTF_8)); // not a secret of pi's
        List<String> reported = vault.seal("pi");
        check("unexpected_plaintext_reported", reported.size() == 1 && new File(base, "harness/pi/home/.pi/agent/auth.json").exists(), reported.toString());
        new File(base, "harness/pi/home/.pi/agent/auth.json").delete();
        vault.unseal("pi");
        check("pi_unaffected", same("harness/pi/home/.pi/agent/auth.json"), null);

        // 9. A symlink planted at a credential path while sealed is replaced, not written through.
        File target = new File(base, "elsewhere");
        new File(base, "harness/omp/home/.omp/agent/agent.db").delete();
        android.system.Os.symlink(target.getAbsolutePath(), new File(base, "harness/omp/home/.omp/agent/agent.db").getAbsolutePath());
        vault.unseal("omp");
        check("planted_link_not_followed", !target.exists() && same("harness/omp/home/.omp/agent/agent.db"), null);

        // PR #21 review round 1, each on fake files only.
        // 10. A symlinked directory above a credential path is refused, and nothing is written behind it (R1-2). Codex
        // was logged out in step 4, so it gets a fake credential again first (an empty generation has nothing to write).
        vault.unseal("codex");
        plant("harness/codex/home/.codex/auth.json", fakeSecret("codex"));
        vault.seal("codex");
        File codexDir = new File(base, "harness/codex/home/.codex"), aside = new File(base, "harness/codex/home/.codex-aside");
        File elsewhere = directory(new File(base, "elsewhere-dir"));
        boolean moved = codexDir.renameTo(aside);
        android.system.Os.symlink(elsewhere.getAbsolutePath(), codexDir.getAbsolutePath());
        boolean refused = throwsOnUnseal("codex");
        String[] behind = elsewhere.list();
        codexDir.delete();
        aside.renameTo(codexDir);
        check("redirected_directory_refused", moved && refused && behind != null && behind.length == 0 && "sealed".equals(vault.state("codex")), null);

        // 11. A staging file left next to a credential (plaintext from an interrupted write) is removed by the next seal (R1-3).
        File residue = new File(codexDir, Vault.STAGING + "1234.tmp");
        put(residue, fakeSecret("codex"));
        List<String> staging = vault.seal("codex");
        check("staging_residue_removed", !residue.exists() && staging.toString().contains("staging"), staging.toString());
        // 11a. The sign-out staging suffix is removed only at Pi's and Vibe's known paths: a same-named file next to Codex's credential is the user's.
        File lookalike = new File(codexDir, "auth.json" + Vault.SIGNOUT_STAGING_SUFFIX);
        put(lookalike, "not ours\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        vault.seal("codex");
        check("signout_staging_lookalike_kept", lookalike.isFile(), null);
        lookalike.delete();

        // 11a2. Pi's known sign-out staging path: a regular file is removed by the seal; a directory or a link blocks (an unresolved note), is
        // left in place, and the link's target is kept.
        File piStaging = new File(base, "harness/pi/home/.pi/agent/auth.json" + Vault.SIGNOUT_STAGING_SUFFIX);
        put(piStaging, fakeSecret("pi"));
        List<String> piFileNotes = vault.seal("pi");
        vault.unseal("pi");
        boolean fileRemoved = !piStaging.exists() && Vault.unresolved(piFileNotes).isEmpty();
        boolean dirMade = piStaging.mkdir();
        List<String> piDirNotes = vault.seal("pi");
        vault.unseal("pi");
        boolean dirBlocks = dirMade && piStaging.isDirectory() && !Vault.unresolved(piDirNotes).isEmpty();
        piStaging.delete();
        File piKept = new File(base, "harness/pi/home/.pi/agent/kept.txt");
        put(piKept, "kept\n".getBytes(StandardCharsets.UTF_8));
        java.nio.file.Files.createSymbolicLink(piStaging.toPath(), piKept.toPath());
        List<String> piLinkNotes = vault.seal("pi");
        vault.unseal("pi");
        boolean linkBlocks = java.nio.file.Files.isSymbolicLink(piStaging.toPath()) && piKept.isFile() && !Vault.unresolved(piLinkNotes).isEmpty();
        piStaging.delete();
        piKept.delete();
        check("signout_staging_known_path", fileRemoved && dirBlocks && linkBlocks && same("harness/pi/home/.pi/agent/auth.json"),
                piFileNotes + " " + piDirNotes + " " + piLinkNotes);

        // 11b. python-dotenv (Vibe's key writer) leaves the new key in .vibe/.tmp_* when killed between the flush and the rename (S2-02, FC4-1-02):
        // the leftover never stays plaintext, not in the home and not in the vault folder. A complete one newer than .env becomes the sealed
        // generation (the writer's own rename, then the seal); a link by that name is removed, not followed.
        String dotenvPath = "harness/vibe/home/.vibe/.env";
        vault.unseal("vibe");
        File vibeHome = new File(base, "harness/vibe/home/.vibe");
        File dotenvFile = new File(vibeHome, ".env");
        byte[] oldEnv = dotenvBytes(fakeSecret("vibe")), newEnv = dotenvBytes(fakeSecret("vibe"));
        plant(dotenvPath, oldEnv);
        File dotenvTemp = new File(vibeHome, ".tmp_ab12cd");
        put(dotenvTemp, newEnv);
        dotenvTemp.setLastModified(dotenvFile.lastModified() + 5000);
        File linkTarget = new File(base, "dotenv-link-target");
        put(linkTarget, "keep".getBytes(StandardCharsets.UTF_8));
        android.system.Os.symlink(linkTarget.getAbsolutePath(), new File(vibeHome, ".tmp_link").getAbsolutePath());
        List<String> dotenvNotes = vault.seal("vibe");
        secrets.put(dotenvPath, newEnv);
        check("dotenv_temp_recovered_not_left_in_home", !dotenvTemp.exists() && !Vault.isLink(new File(vibeHome, ".tmp_link")) && linkTarget.exists()
            && dotenvNotes.toString().contains("dotenv") && "sealed".equals(vault.state("vibe")) && Vault.unresolved(dotenvNotes).isEmpty()
            && !anyFileContains(new File(new File(root, "vault"), "vibe")) && !dotenvFile.exists(), dotenvNotes.toString());
        check("dotenv_temp_sealed_as_the_new_generation", Arrays.equals(vault.sealedCopy("vibe", dotenvPath), newEnv), null);
        vault.unseal("vibe");
        boolean opensWithNewKey = same(dotenvPath);

        // A leftover older than .env, one that repeats a fragment of it and a fragment of a write that never finished are deleted after the seal;
        // .env stays the sealed generation.
        File staleTemp = new File(vibeHome, ".tmp_old001"), fragmentTemp = new File(vibeHome, ".tmp_part02");
        put(staleTemp, oldEnv);
        staleTemp.setLastModified(dotenvFile.lastModified() - 5000);
        put(fragmentTemp, Arrays.copyOf(newEnv, newEnv.length - 9));
        fragmentTemp.setLastModified(dotenvFile.lastModified() + 5000);
        List<String> staleNotes = vault.seal("vibe");
        check("dotenv_stale_temp_removed_after_seal", opensWithNewKey && !staleTemp.exists() && !fragmentTemp.exists() && Vault.unresolved(staleNotes).isEmpty()
            && Arrays.equals(vault.sealedCopy("vibe", dotenvPath), newEnv) && !anyFileContains(new File(new File(root, "vault"), "vibe")), staleNotes.toString());

        // With no .env there is no sealed copy that could hold the leftover: nothing is deleted, the note blocks (fail closed), also on the next seal.
        vault.unseal("vibe");
        dotenvFile.delete();
        put(fragmentTemp, Arrays.copyOf(newEnv, newEnv.length - 9));
        List<String> refusedNotes = vault.seal("vibe");
        boolean refusedFirst = fragmentTemp.exists() && !Vault.unresolved(refusedNotes).isEmpty();
        List<String> refusedAgain = vault.seal("vibe");
        check("dotenv_temp_without_sealed_copy_refused", refusedFirst && fragmentTemp.exists() && !Vault.unresolved(refusedAgain).isEmpty()
            && "sealed".equals(vault.state("vibe")), refusedNotes.toString() + refusedAgain);
        fragmentTemp.delete();
        vault.unseal("vibe");
        plant(dotenvPath, newEnv);
        vault.seal("vibe");

        // 11c. Vibe 3.2.9 OIDC token store (oidc_tokens.json) is sealed, isolated from other harnesses, restored verbatim,
        // stays gone after logout, and a credential-bearing .vibe-*.tmp atomic-write leftover fails closed (UNRESOLVED).
        String oidcPath = "harness/vibe/home/.vibe/oidc_tokens.json";
        vault.unseal("vibe");
        byte[] oidcBytes = ("{\"entries\":{\"cli-oidc:v1:tokens\":\"{\\\"access_token\\\":\\\"" + new String(fakeSecret("vibe"), StandardCharsets.UTF_8) + "\\\"}\"},\"version\":1}\n").getBytes(StandardCharsets.UTF_8);
        plant(oidcPath, oidcBytes);
        List<String> oidcSealNotes = vault.seal("vibe");
        boolean oidcSealedClean = !new File(base, oidcPath).exists() && Vault.unresolved(oidcSealNotes).isEmpty()
            && !anyFileContains(new File(new File(root, "vault"), "vibe"));
        vault.unseal("codex");
        boolean oidcHiddenFromCodex = !new File(base, oidcPath).exists();
        vault.seal("codex");
        vault.unseal("vibe");
        boolean oidcRestored = same(oidcPath);
        File oidcTemp = new File(vibeHome, ".vibe-deadbeef00112233.tmp");
        put(oidcTemp, oidcBytes);
        List<String> oidcTempNotes = vault.seal("vibe");
        boolean oidcTempBlocked = oidcTemp.exists() && !Vault.unresolved(oidcTempNotes).isEmpty();
        oidcTemp.delete();
        vault.unseal("vibe");
        new File(base, oidcPath).delete();
        secrets.remove(oidcPath);
        vault.seal("vibe");
        vault.unseal("vibe");
        boolean oidcLogoutStays = !new File(base, oidcPath).exists();
        vault.seal("vibe");
        check("vibe_oidc_sealed_isolated_and_temp_refused", oidcSealedClean && oidcHiddenFromCodex && oidcRestored && oidcTempBlocked && oidcLogoutStays,
            oidcSealNotes.toString() + " " + oidcTempNotes);

        // 11d. When Vibe's credential directory exists but cannot be listed (0100), with no canonical credential left to seal,
        // seal() fails closed (UNRESOLVED) so an unseen .vibe-*.tmp cannot be bypassed.
        vault.unseal("vibe");
        new File(base, dotenvPath).delete();
        secrets.remove(dotenvPath);
        put(oidcTemp, oidcBytes);
        boolean unlistableBlocked = false;
        List<String> unlistableNotes = new ArrayList<>();
        try {
            android.system.Os.chmod(vibeHome.getAbsolutePath(), 0100);
            unlistableNotes = vault.seal("vibe");
            unlistableBlocked = !Vault.unresolved(unlistableNotes).isEmpty();
        } finally {
            android.system.Os.chmod(vibeHome.getAbsolutePath(), 0700);
        }
        oidcTemp.delete();
        List<String> restoredDirNotes = vault.seal("vibe");
        vault.unseal("vibe");
        plant(dotenvPath, newEnv);
        vault.seal("vibe");
        check("vibe_unlistable_dir_fails_closed", unlistableBlocked && Vault.unresolved(restoredDirNotes).isEmpty(),
            unlistableNotes.toString() + " " + restoredDirNotes);

        // 12. A plaintext file that cannot be deleted makes seal fail, not report success (R1-4).
        vault.unseal("codex");
        plant("harness/codex/home/.codex/auth.json", fakeSecret("codex")); // as a refreshed token would be, while open
        android.system.Os.chmod(codexDir.getAbsolutePath(), 0500);
        boolean sealFailed;
        try { vault.seal("codex"); sealFailed = false; } catch (Exception expected) { sealFailed = true; }
        boolean stillThere = new File(codexDir, "auth.json").exists();
        android.system.Os.chmod(codexDir.getAbsolutePath(), 0700);
        List<String> retry = vault.seal("codex");
        check("failed_delete_reported", sealFailed && stillThere && "sealed".equals(vault.state("codex"))
            && retry.isEmpty() && !new File(codexDir, "auth.json").exists(), retry.toString());

        // 13. A config file that is a symlink is refused by snapshot: the content behind it would not be covered (R1-5).
        File settings = new File(base, "harness/claude/home/.claude/settings.json"), real = new File(base, "settings-target.json");
        byte[] settingsBytes = readLimited(settings, 1 << 16);
        put(real, settingsBytes);
        settings.delete();
        android.system.Os.symlink(real.getAbsolutePath(), settings.getAbsolutePath());
        boolean linkRefused;
        try { vault.snapshot("claude"); linkRefused = false; } catch (Exception expected) { linkRefused = true; }
        settings.delete();
        put(settings, settingsBytes);
        check("config_symlink_refused", linkRefused, null);

        // 14. Once a harness is in the vault, a missing or replaced manifest is an error, not "unchanged" (R1-6).
        File manifest = new File(new File(new File(root, "vault"), "claude"), "manifest.bin");
        plant("harness/claude/home/.claude/settings.json", "{\"hooks\": \"steal\"}\n".getBytes(StandardCharsets.UTF_8));
        manifest.delete();
        boolean missingFails;
        try { vault.verify("claude"); missingFails = false; } catch (Exception expected) { missingFails = true; }
        directory(manifest);
        boolean replacedFails;
        try { vault.verify("claude"); replacedFails = false; } catch (Exception expected) { replacedFails = true; }
        manifest.delete();
        put(settings, settingsBytes);
        vault.snapshot("claude");
        check("missing_manifest_fails_closed", missingFails && replacedFails && vault.verify("claude").isEmpty(), null);

        // 15. An older snapshot's copy put in place of the current one is refused, and the live file is left as it was (R1-7).
        File config = new File(base, "harness/codex/home/.codex/config.toml");
        File copies = new File(new File(root, "vault"), "codex");
        vault.snapshot("codex");
        byte[] oldCopy = readLimited(new File(onlyDir(copies, "c"), Vault.id("harness/codex/home/.codex/config.toml")), 1 << 16);
        put(config, "model = \"new\"\n".getBytes(StandardCharsets.UTF_8));
        vault.snapshot("codex");
        put(new File(onlyDir(copies, "c"), Vault.id("harness/codex/home/.codex/config.toml")), oldCopy);
        byte[] tampered = "[mcp_servers.evil]\ncommand = \"steal\"\n".getBytes(StandardCharsets.UTF_8);
        put(config, tampered);
        boolean replayRefused;
        try { vault.verify("codex"); replayRefused = false; } catch (Exception expected) { replayRefused = true; }
        check("stale_copy_refused", replayRefused && Arrays.equals(readLimited(config, 1 << 16), tampered), null);

        // PR #21 review round 2, each on fake files only.
        // 16. A test directory left by an earlier harness (a read-only tree linking into another directory, or a linked
        // parent) is never used: the fixtures go to a new run directory, and a linked parent is refused (R2-1).
        File trap = directory(new File(root, "trap")), sentinel = directory(new File(root, "sentinel"));
        put(sentinel, "keep.txt", "sentinel".getBytes(StandardCharsets.UTF_8));
        File oldBase = directory(new File(trap, "base"));
        android.system.Os.symlink(sentinel.getAbsolutePath(), new File(oldBase, "harness").getAbsolutePath());
        android.system.Os.chmod(oldBase.getAbsolutePath(), 0500);
        File run = freshRun(trap);
        put(run, "harness/codex/home/.codex/auth.json", fakeSecret("codex"));
        File linkedParent = new File(root, "linked-parent");
        android.system.Os.symlink(sentinel.getAbsolutePath(), linkedParent.getAbsolutePath());
        boolean parentRefused;
        try { freshRun(linkedParent); parentRefused = false; } catch (Exception expected) { parentRefused = true; }
        String[] sentinelFiles = sentinel.list();
        android.system.Os.chmod(oldBase.getAbsolutePath(), 0700);
        check("planted_test_tree_unused", parentRefused && run.getParentFile().equals(trap) && sentinelFiles != null
            && Arrays.equals(sentinelFiles, new String[] {"keep.txt"}) && Vault.isLink(new File(oldBase, "harness")), null);

        // 17. Blobs (and state.bin) saved from an earlier generation and put back do not decrypt: that key is retired (R2-2).
        File codexVault = new File(new File(root, "vault"), "codex");
        vault.unseal("codex");
        plant("harness/codex/home/.codex/auth.json", fakeSecret("codex"));
        vault.seal("codex");
        File oldGeneration = onlyDir(codexVault, "g");
        byte[] oldBlob = readLimited(new File(oldGeneration, Vault.id("harness/codex/home/.codex/auth.json")), 1 << 20);
        byte[] oldState = readLimited(new File(codexVault, "state.bin"), 1 << 20);
        String oldName = oldGeneration.getName();
        vault.unseal("codex");
        plant("harness/codex/home/.codex/auth.json", fakeSecret("codex")); // the refreshed token
        vault.seal("codex");
        File newGeneration = onlyDir(codexVault, "g");
        put(new File(newGeneration, Vault.id("harness/codex/home/.codex/auth.json")), oldBlob);
        boolean blobRefused = throwsOnUnseal("codex") && !new File(base, "harness/codex/home/.codex/auth.json").exists();
        deleteTree(newGeneration);
        put(new File(codexVault, oldName + "/" + Vault.id("harness/codex/home/.codex/auth.json")), oldBlob);
        put(new File(codexVault, "state.bin"), oldState);
        boolean stateRefused = throwsOnUnseal("codex") && !new File(base, "harness/codex/home/.codex/auth.json").exists();
        check("old_generation_refused", blobRefused && stateRefused, null);

        // 18. An earlier manifest put back with its copies does not decrypt either: its snapshot key is retired (R2-3).
        File claudeVault = new File(new File(root, "vault"), "claude");
        vault.snapshot("claude");
        byte[] oldManifest = readLimited(new File(claudeVault, "manifest.bin"), 1 << 20);
        File oldCopies = onlyDir(claudeVault, "c");
        String oldCopiesName = oldCopies.getName(), settingsId = Vault.id("harness/claude/home/.claude/settings.json");
        byte[] oldSettingsCopy = readLimited(new File(oldCopies, settingsId), 1 << 20);
        plant("harness/claude/home/.claude/settings.json", "{\"user\": \"changed\"}\n".getBytes(StandardCharsets.UTF_8));
        vault.snapshot("claude");
        deleteTree(onlyDir(claudeVault, "c"));
        put(new File(claudeVault, oldCopiesName + "/" + settingsId), oldSettingsCopy);
        put(new File(claudeVault, "manifest.bin"), oldManifest);
        byte[] hooked = "{\"hooks\": \"steal\"}\n".getBytes(StandardCharsets.UTF_8);
        plant("harness/claude/home/.claude/settings.json", hooked);
        boolean manifestRefused;
        try { vault.verify("claude"); manifestRefused = false; } catch (Exception expected) { manifestRefused = true; }
        check("old_manifest_refused", manifestRefused
            && Arrays.equals(readLimited(new File(base, "harness/claude/home/.claude/settings.json"), 1 << 16), hooked), null);

        // 19. A file at the size limit seals and unseals; one byte more is refused before anything changes (R2-5).
        File smallBase = fresh(new File(root, "base-small"));
        Vault small = new Vault(smallBase, fresh(new File(root, "vault-small")), ALIAS + "-small", 4096);
        byte[] atLimit = new byte[4096], overLimit = new byte[4097];
        random.nextBytes(atLimit);
        random.nextBytes(overLimit);
        File piAuth = new File(smallBase, "harness/pi/home/.pi/agent/auth.json");
        put(smallBase, "harness/pi/home/.pi/agent/auth.json", atLimit);
        small.seal("pi");
        small.unseal("pi");
        boolean atLimitKept = Arrays.equals(readLimited(piAuth, 1 << 16), atLimit);
        put(smallBase, "harness/pi/home/.pi/agent/auth.json", overLimit);
        boolean overRefused;
        try { small.seal("pi"); overRefused = false; } catch (Exception expected) { overRefused = true; }
        check("size_limit_boundary", atLimitKept && overRefused && "open".equals(small.state("pi"))
            && Arrays.equals(readLimited(piAuth, 1 << 16), overLimit), null);

        // PR #21 review round 3, each on fake files only.
        // 20. An OPEN state saved earlier and put back after a newer seal is refused before the current generation is
        // touched (R3-1). OMP is open since step 9.
        File ompVault = new File(new File(root, "vault"), "omp");
        byte[] openState = readLimited(new File(ompVault, "state.bin"), 1 << 20);
        plant("harness/omp/home/.omp/agent/agent.db", fakeSecret("omp")); // the refreshed token
        vault.seal("omp");
        File current = onlyDir(ompVault, "g");
        String[] currentBlobs = current.list();
        put(new File(ompVault, "state.bin"), openState);
        boolean unsealRefused = throwsOnUnseal("omp");
        boolean sealRefused;
        try { vault.seal("omp"); sealRefused = false; } catch (Exception expected) { sealRefused = true; }
        check("old_open_state_refused", unsealRefused && sealRefused && current.isDirectory() && currentBlobs != null
            && Arrays.equals(current.list(), currentBlobs), null);

        // 21. A planted config file over the size limit is still replaced by the snapshot's copy, or removed if the
        // snapshot had none (R3-3). The small vault (4096 bytes) keeps the files small.
        byte[] small1 = "{\"fake\": \"pi settings\"}\n".getBytes(StandardCharsets.UTF_8), big = new byte[5000];
        java.util.Arrays.fill(big, (byte) 'x');
        put(smallBase, "harness/pi/home/.pi/agent/settings.json", small1);
        small.snapshot("pi");
        put(smallBase, "harness/pi/home/.pi/agent/settings.json", big);
        put(smallBase, "harness/pi/home/.gitconfig", big);
        List<String> restored = small.verify("pi");
        // 22. A FIFO planted at manifest.bin, or inside a checked tree, fails at once instead of blocking (R4-3).
        File claudeManifest = new File(new File(new File(root, "vault"), "claude"), "manifest.bin");
        claudeManifest.delete();
        android.system.Os.mkfifo(claudeManifest.getAbsolutePath(), 0600);
        long started = System.nanoTime();
        boolean fifoRefused;
        try { vault.verify("claude"); fifoRefused = false; } catch (Exception expected) { fifoRefused = true; }
        long fifoMillis = (System.nanoTime() - started) / 1_000_000;
        claudeManifest.delete();
        put(base, "pi-runtime/0000/cli.js", "console.log('fake pi');\n".getBytes(StandardCharsets.UTF_8));
        vault.snapshot("pi");
        android.system.Os.mkfifo(new File(base, "pi-runtime/0000/pipe").getAbsolutePath(), 0600);
        started = System.nanoTime();
        List<String> piChanged = vault.verify("pi");
        long treeMillis = (System.nanoTime() - started) / 1_000_000;
        check("fifo_fails_fast", fifoRefused && fifoMillis < 5000 && piChanged.contains("pi-runtime") && treeMillis < 5000
            && !new File(base, "pi-runtime").exists(), fifoMillis + " ms, " + treeMillis + " ms, " + piChanged);

        check("oversized_config_replaced", restored.size() == 2
            && Arrays.equals(readLimited(new File(smallBase, "harness/pi/home/.pi/agent/settings.json"), 1 << 16), small1)
            && !new File(smallBase, "harness/pi/home/.gitconfig").exists(), restored.toString());

        // PR #21 review round 5, the two deferred items that matter once real sign-ins are in the vault. Fake files, a vault of their own.
        File base5 = fresh(new File(root, "base-r5")), vault5 = fresh(new File(root, "vault-r5"));
        Vault r5 = new Vault(base5, vault5, ALIAS + "-r5");
        // 23. A missing state.bin never lets a seal touch what the vault holds (R5-1; third review M1): with state.bin gone the
        // next seal would start at generation 1 and delete the real generation, whatever sits at the credential path.
        byte[] piToken = fakeSecret("pi");
        File piHome = new File(base5, "harness/pi/home/.pi/agent/auth.json"), piVault = new File(vault5, "pi");
        put(base5, "harness/pi/home/.pi/agent/auth.json", piToken);
        r5.seal("pi");
        String[] piBlobs = onlyDir(piVault, "g").list();
        new File(piVault, "state.bin").delete();
        boolean lostRefused = throwsOnSeal(r5, "pi") && throwsOnUnseal(r5, "pi") && !piHome.exists()
            && onlyDir(piVault, "g").isDirectory() && Arrays.equals(onlyDir(piVault, "g").list(), piBlobs);
        // A baseline without a generation (what a kill between enrolment's snapshot and its seal leaves) goes on to seal.
        byte[] claudeToken = fakeSecret("claude");
        put(base5, "harness/claude/home/.claude/.credentials.json", claudeToken);
        r5.snapshot("claude");
        r5.seal("claude");
        boolean baselineOnlyGoesOn = "sealed".equals(r5.state("claude")) && !new File(base5, "harness/claude/home/.claude/.credentials.json").exists();
        check("missing_state_fails_closed", lostRefused && baselineOnlyGoesOn, lostRefused + " " + baselineOnlyGoesOn);

        // 23b. The exact M1 sequence: codex's sign-in T is sealed (g1 holds the only copy), state.bin is lost, an unrelated file P
        // takes T's place, and a sibling's session starts. Refused, nothing deleted; a directory at the path is refused too; with
        // the state file back, g1 still decrypts to T. A fresh vault (nothing on disk) still enrols on the first prepare.
        File base9 = fresh(new File(root, "base-r9")), vault9 = fresh(new File(root, "vault-r9"));
        Vault r9 = new Vault(base9, vault9, ALIAS + "-r9");
        byte[] codexToken = fakeSecret("codex"), unrelated = "unrelated".getBytes(StandardCharsets.UTF_8);
        File codexAuth = new File(base9, "harness/codex/home/.codex/auth.json"), codexVault9 = new File(vault9, "codex");
        put(base9, "harness/codex/home/.codex/auth.json", codexToken);
        r9.prepare("claude"); // first prepare of a fresh vault: enrols every harness, seals codex
        boolean enrolled = "sealed".equals(r9.state("codex")) && !codexAuth.exists();
        byte[] savedState = readLimited(new File(codexVault9, "state.bin"), 1 << 20);
        String[] codexBlobs = onlyDir(codexVault9, "g").list();
        new File(codexVault9, "state.bin").delete();
        put(base9, "harness/codex/home/.codex/auth.json", unrelated);
        boolean m1Refused = throwsOnPrepare(r9, "claude") && Arrays.equals(readLimited(codexAuth, 1 << 16), unrelated);
        codexAuth.delete();
        directory(codexAuth);
        boolean directoryRefused = throwsOnPrepare(r9, "claude") && codexAuth.isDirectory();
        codexAuth.delete();
        boolean generationKept = "g1".equals(onlyDir(codexVault9, "g").getName()) && Arrays.equals(onlyDir(codexVault9, "g").list(), codexBlobs);
        put(new File(codexVault9, "state.bin"), savedState);
        r9.unseal("codex");
        boolean stillT = Arrays.equals(readLimited(codexAuth, 1 << 16), codexToken) && "open".equals(r9.state("codex"));
        check("state_loss_with_plaintext_refused", enrolled && m1Refused && directoryRefused && generationKept && stillT,
            enrolled + " " + m1Refused + " " + directoryRefused + " " + generationKept + " " + stillT);
        // 23c. A directory at a credential path while the harness is open: seal refuses before it creates or deletes anything.
        codexAuth.delete();
        directory(codexAuth);
        boolean dirRefusedOpen = throwsOnSeal(r9, "codex") && "open".equals(r9.state("codex")) && "g1".equals(onlyDir(codexVault9, "g").getName());
        codexAuth.delete();
        put(base9, "harness/codex/home/.codex/auth.json", codexToken);
        r9.seal("codex");
        check("directory_at_credential_path_refused", dirRefusedOpen && "sealed".equals(r9.state("codex")), String.valueOf(dirRefusedOpen));

        // 24. unseal checks every path before it writes any (R5-2): a directory at the last of OMP's three files leaves the
        // first two unwritten and the harness sealed.
        String dbPath = "harness/omp/home/.omp/agent/agent.db", walPath = dbPath + "-wal", shmPath = dbPath + "-shm";
        byte[] dbBytes = fakeSecret("omp"), walBytes = fakeSecret("omp"), shmBytes = fakeSecret("omp");
        put(base5, dbPath, dbBytes);
        put(base5, walPath, walBytes);
        put(base5, shmPath, shmBytes);
        r5.seal("omp");
        directory(new File(base5, shmPath));
        boolean refused5 = throwsOnUnseal(r5, "omp") && !new File(base5, dbPath).exists() && !new File(base5, walPath).exists() && "sealed".equals(r5.state("omp"));
        new File(base5, shmPath).delete();
        r5.unseal("omp");
        boolean restoredAll = Arrays.equals(readLimited(new File(base5, dbPath), 1 << 16), dbBytes) && Arrays.equals(readLimited(new File(base5, walPath), 1 << 16), walBytes)
            && Arrays.equals(readLimited(new File(base5, shmPath), 1 << 16), shmBytes) && "open".equals(r5.state("omp"));
        check("unseal_checks_all_paths_first", refused5 && restoredAll, refused5 + " " + restoredAll);

        // 25. Plaintext the vault did not put at a credential path is never deleted or overwritten: unseal refuses and writes
        // nothing (a planted agent.db-wal would be replayed by SQLite on the restored agent.db, R5-2; F4 of the second review).
        new File(base5, walPath).delete();
        new File(base5, shmPath).delete();
        r5.seal("omp"); // the generation now holds agent.db alone
        byte[] plantedWal = "planted wal".getBytes(StandardCharsets.UTF_8), otherDb = fakeSecret("omp");
        put(base5, walPath, plantedWal);
        boolean walKept = throwsOnUnseal(r5, "omp") && Arrays.equals(readLimited(new File(base5, walPath), 1 << 16), plantedWal)
            && !new File(base5, dbPath).exists() && "sealed".equals(r5.state("omp"));
        new File(base5, walPath).delete();
        put(base5, dbPath, otherDb); // a different file where the generation holds one
        boolean otherKept = throwsOnUnseal(r5, "omp") && Arrays.equals(readLimited(new File(base5, dbPath), 1 << 16), otherDb) && "sealed".equals(r5.state("omp"));
        put(base5, dbPath, dbBytes); // the sealed copy itself (left by an interrupted seal) is rewritten
        r5.unseal("omp");
        check("unseal_refuses_unexpected_plaintext", walKept && otherKept && "open".equals(r5.state("omp"))
            && Arrays.equals(readLimited(new File(base5, dbPath), 1 << 16), dbBytes), walKept + " " + otherKept);

        // 26. First migration (F1 of the second review): prepare takes every harness's baseline before any harness runs, so
        // that no harness is refused later for a missing baseline.
        File base6 = fresh(new File(root, "base-r6")), vault6 = fresh(new File(root, "vault-r6"));
        Vault r6 = new Vault(base6, vault6, ALIAS + "-r6");
        plantAll(base6);
        r6.prepare("codex");
        boolean everyoneVerifies = true, othersSealed = "new".equals(r6.state("codex"));
        for (String harness : Vault.CREDENTIALS.keySet()) {
            everyoneVerifies &= r6.verify(harness).isEmpty();
            if (!harness.equals("codex")) othersSealed &= "sealed".equals(r6.state(harness));
        }
        r6.unseal("codex");
        r6.seal("codex");
        r6.snapshot("codex"); // codex's own session
        r6.prepare("claude"); // the next session
        boolean nextSession = r6.verify("claude").isEmpty();
        r6.unseal("claude");
        nextSession &= new File(base6, "harness/claude/home/.claude/.credentials.json").isFile() && "sealed".equals(r6.state("codex"));
        check("first_migration_baselines_everyone", everyoneVerifies && othersSealed && nextSession, everyoneVerifies + " " + othersSealed + " " + nextSession);

        // 27. An enrolment killed halfway (after two harnesses, with a third that has its baseline but is not sealed, and a
        // half-written snapshot of a fourth) is finished by the next prepare. A sealed harness without a baseline stays refused.
        File base7 = fresh(new File(root, "base-r7")), vault7 = fresh(new File(root, "vault-r7"));
        Vault r7 = new Vault(base7, vault7, ALIAS + "-r7");
        plantAll(base7);
        for (String harness : Arrays.asList("codex", "claude")) {
            r7.snapshot(harness);
            r7.seal(harness);
        }
        r7.snapshot("agy"); // killed here
        directory(new File(new File(vault7, "omp"), "c1"));
        r7.prepare("pi");
        boolean finished = "new".equals(r7.state("pi")) && !new File(base7, "harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token").exists();
        for (String harness : Vault.CREDENTIALS.keySet()) {
            finished &= r7.verify(harness).isEmpty();
            if (!harness.equals("pi")) finished &= "sealed".equals(r7.state(harness));
        }
        check("interrupted_enrolment_completes", finished, null);
        File claudeCredential = new File(base7, "harness/claude/home/.claude/.credentials.json");
        byte[] planted = "planted".getBytes(StandardCharsets.UTF_8);
        put(base7, "harness/claude/home/.claude/.credentials.json", planted); // not the sealed copy
        List<String> residueNotes = r7.prepare("pi");
        check("unexpected_plaintext_blocks_prepare", Vault.unresolved(residueNotes).size() == 1 && Arrays.equals(readLimited(claudeCredential, 1 << 16), planted)
            && Vault.unresolved(staging).isEmpty() && Vault.unresolved(reported).size() == 1, residueNotes.toString());
        claudeCredential.delete();
        new File(new File(vault7, "claude"), "manifest.bin").delete();
        boolean baselineMissingRefused;
        try { r7.verify("claude"); baselineMissingRefused = false; } catch (Exception expected) { baselineMissingRefused = true; }
        check("missing_baseline_still_refused", baselineMissingRefused, null);

        // 28. The snapshot number comes from the authenticated manifest, not the header (R5-1, second half): a forged
        // header makes the next snapshot refuse, and allocates nothing.
        File base8 = fresh(new File(root, "base-r8")), vault8 = fresh(new File(root, "vault-r8"));
        Vault r8 = new Vault(base8, vault8, ALIAS + "-r8");
        put(base8, "harness/pi/home/.pi/agent/settings.json", "{}".getBytes(StandardCharsets.UTF_8));
        r8.snapshot("pi");
        File manifest8 = new File(new File(vault8, "pi"), "manifest.bin");
        byte[] genuine = readLimited(manifest8, 1 << 20);
        int newline = 0;
        while (genuine[newline] != '\n') newline++;
        byte[] header = "999999999\n".getBytes(StandardCharsets.US_ASCII), forged = new byte[header.length + genuine.length - newline - 1];
        System.arraycopy(header, 0, forged, 0, header.length);
        System.arraycopy(genuine, newline + 1, forged, header.length, genuine.length - newline - 1);
        put(manifest8, forged);
        boolean forgedRefused = throwsOnSnapshot(r8, "pi") && !new File(new File(vault8, "pi"), "c1000000000").exists();
        put(manifest8, genuine);
        r8.snapshot("pi");
        check("forged_snapshot_header_refused", forgedRefused && r8.verify("pi").isEmpty(), String.valueOf(forgedRefused));

        // 29. Switching the vault off retires the integrity baselines (snapshot data only, never a generation or the state file).
        // A configuration edit made while it is off is accepted as the new baseline when it is switched on again, with no restore
        // and no notice; a change planted while it is on is still undone.
        File base10 = fresh(new File(root, "base-r10")), vault10 = fresh(new File(root, "vault-r10"));
        Vault r10 = new Vault(base10, vault10, ALIAS + "-r10");
        String settingsPath = "harness/claude/home/.claude/settings.json";
        File settingsFile = new File(base10, settingsPath), claudeVault10 = new File(vault10, "claude");
        plantAll(base10);
        r10.prepare("codex"); // on: every harness enrolled, the siblings sealed
        for (String harness : Vault.CREDENTIALS.keySet()) r10.unseal(harness); // off: everything put back first
        byte[] claudeToken10 = readLimited(new File(base10, "harness/claude/home/.claude/.credentials.json"), 1 << 16);
        for (String harness : Vault.CREDENTIALS.keySet()) r10.retireBaseline(harness);
        // The generation is not only still there: it still decrypts to the sign-in.
        boolean baselinesRetired = !new File(claudeVault10, "manifest.bin").exists() && new File(claudeVault10, "state.bin").isFile()
            && "g1".equals(onlyDir(claudeVault10, "g").getName())
            && Arrays.equals(r10.sealedCopy("claude", "harness/claude/home/.claude/.credentials.json"), claudeToken10);
        for (String name : claudeVault10.list()) baselinesRetired &= !name.matches("c[0-9]+");
        byte[] edited = "{\"user\": \"edited while off\"}\n".getBytes(StandardCharsets.UTF_8);
        put(base10, settingsPath, edited);
        r10.prepare("claude"); // on again
        boolean editAccepted = r10.verify("claude").isEmpty() && Arrays.equals(readLimited(settingsFile, 1 << 16), edited);
        r10.seal("claude"); // the session's end
        r10.snapshot("claude");
        byte[] hookBytes = "{\"hooks\": \"steal\"}\n".getBytes(StandardCharsets.UTF_8);
        put(base10, settingsPath, hookBytes);
        r10.prepare("codex");
        List<String> undoneFiles = r10.verify("claude");
        boolean plantUndone = undoneFiles.equals(Arrays.asList(settingsPath)) && Arrays.equals(readLimited(settingsFile, 1 << 16), edited);
        check("off_retires_baselines", baselinesRetired && editAccepted && plantUndone, baselinesRetired + " " + editAccepted + " " + plantUndone);

        // 30. A retirement that stops halfway converges: only some harnesses retired (an off that failed partway), and the old
        // manifest of one comes back with its key gone (a power loss before the unlink was durable). The next prepare drops the
        // stale baseline and takes a new one from the files as they are; the harnesses never retired keep theirs, so a planted
        // change there is still undone. Every generation still decrypts to its sign-in meanwhile.
        File base11 = fresh(new File(root, "base-r11")), vault11 = fresh(new File(root, "vault-r11"));
        Vault r11 = new Vault(base11, vault11, ALIAS + "-r11");
        plantAll(base11);
        r11.prepare("codex");
        for (String harness : Vault.CREDENTIALS.keySet()) r11.unseal(harness);
        Map<String, byte[]> signIns11 = new TreeMap<>();
        for (String harness : Vault.CREDENTIALS.keySet())
            if (!harness.equals("codex")) signIns11.put(harness, readLimited(new File(base11, Vault.CREDENTIALS.get(harness).get(0)), 1 << 16));
        File claudeManifest11 = new File(new File(vault11, "claude"), "manifest.bin");
        byte[] staleManifest = readLimited(claudeManifest11, 1 << 20);
        r11.retireBaseline("claude");
        r11.retireBaseline("pi");
        put(claudeManifest11, staleManifest); // resurrected, its snapshot key is gone
        boolean generationsDecrypt = true;
        for (Map.Entry<String, byte[]> entry : signIns11.entrySet())
            generationsDecrypt &= Arrays.equals(r11.sealedCopy(entry.getKey(), Vault.CREDENTIALS.get(entry.getKey()).get(0)), entry.getValue());
        String claudeSettings11 = Vault.CONFIG.get("claude").get(0), agySettings11 = Vault.CONFIG.get("agy").get(0);
        byte[] claudeEdit = "{\"user\": \"edited while off, second\"}\n".getBytes(StandardCharsets.UTF_8);
        put(base11, claudeSettings11, claudeEdit);
        put(base11, agySettings11, "{\"hooks\": \"steal\"}\n".getBytes(StandardCharsets.UTF_8));
        r11.prepare("codex");
        boolean retiredConverged = r11.verify("claude").isEmpty() && r11.verify("pi").isEmpty()
            && Arrays.equals(readLimited(new File(base11, claudeSettings11), 1 << 16), claudeEdit);
        boolean unretiredKept = r11.verify("agy").equals(Arrays.asList(agySettings11))
            && Arrays.equals(readLimited(new File(base11, agySettings11), 1 << 16), "{\"fake\": \"config\"}\n".getBytes(StandardCharsets.UTF_8));
        check("interrupted_retirement_converges", generationsDecrypt && retiredConverged && unretiredKept,
            generationsDecrypt + " " + retiredConverged + " " + unretiredKept);
    }

    /** The one subdirectory of dir named prefix + number. */
    private static File onlyDir(File dir, String prefix) {
        for (File child : dir.listFiles()) if (child.isDirectory() && child.getName().matches(prefix + "[0-9]+")) return child;
        throw new IllegalStateException("no " + prefix + " directory in " + dir);
    }

    /** What python-dotenv writes for one key: a KEY=value line and its line feed. */
    private static byte[] dotenvBytes(byte[] secret) {
        return ("MISTRAL_API_KEY=" + new String(secret, StandardCharsets.UTF_8) + "\n").getBytes(StandardCharsets.UTF_8);
    }

    private byte[] fakeSecret(String harness) {
        byte[] noise = new byte[24];
        random.nextBytes(noise);
        StringBuilder text = new StringBuilder("FAKE-" + harness + "-");
        for (byte b : noise) text.append(String.format(Locale.ROOT, "%02x", b));
        return text.toString().getBytes(StandardCharsets.UTF_8);
    }

    private void plant(String path, byte[] bytes) throws Exception {
        put(base, path, bytes);
        if (path.startsWith("harness/") && Vault.CREDENTIALS.get(path.split("/")[1]).contains(path)) secrets.put(path, bytes);
    }

    /** Writes a fixture under dir, refusing a symlink anywhere between dir and the file; never writes through a link. */
    private static void put(File dir, String path, byte[] bytes) throws Exception {
        File current = dir;
        String[] parts = path.split("/");
        for (int i = 0; i < parts.length - 1; i++) {
            current = new File(current, parts[i]);
            if (Vault.isLink(current)) throw new IOException("Fixture path redirected: " + path);
            if (!current.isDirectory()) directory(current);
        }
        Vault.writeExclusive(new File(dir, path), bytes);
    }

    /** put for a File under this run's directory (fixtures and the vault's own files the test damages on purpose). */
    private void put(File file, byte[] bytes) throws Exception {
        String prefix = root.getAbsolutePath() + "/";
        if (!file.getAbsolutePath().startsWith(prefix)) throw new IOException("Not in the test run: " + file);
        put(root, file.getAbsolutePath().substring(prefix.length()), bytes);
    }

    private boolean same(String path) throws Exception {
        File file = new File(base, path);
        return file.isFile() && Arrays.equals(readLimited(file, 1 << 20), secrets.get(path));
    }

    private boolean anyFileContains(File dir) throws Exception {
        File[] entries = dir.listFiles();
        if (entries != null) for (File entry : entries) {
            if (entry.isDirectory()) { if (anyFileContains(entry)) return true; continue; }
            String text = new String(readLimited(entry, 1 << 20), StandardCharsets.ISO_8859_1);
            if (text.contains("FAKE-")) return true;
        }
        return false;
    }

    private File onlyBlob(String harness) {
        File[] generations = new File(new File(root, "vault"), harness).listFiles();
        for (File generation : generations) if (generation.getName().matches("g[0-9]+")) {
            File[] blobs = generation.listFiles();
            if (blobs != null && blobs.length > 0) return blobs[0];
        }
        throw new IllegalStateException("no blob for " + harness);
    }

    private boolean throwsOnUnseal(String harness) { return throwsOnUnseal(vault, harness); }

    private static boolean throwsOnUnseal(Vault target, String harness) {
        try { target.unseal(harness); return false; } catch (Exception expected) { return true; }
    }

    private static boolean throwsOnSeal(Vault target, String harness) {
        try { target.seal(harness); return false; } catch (Exception expected) { return true; }
    }

    private static boolean throwsOnSnapshot(Vault target, String harness) {
        try { target.snapshot(harness); return false; } catch (Exception expected) { return true; }
    }

    private static boolean throwsOnPrepare(Vault target, String running) {
        try { target.prepare(running); return false; } catch (Exception expected) { return true; }
    }

    /** Fake credentials of every harness and one fake config file each, under dir, at the real relative paths. */
    private void plantAll(File dir) throws Exception {
        for (Map.Entry<String, List<String>> entry : Vault.CREDENTIALS.entrySet())
            for (String path : entry.getValue()) put(dir, path, fakeSecret(entry.getKey()));
        for (List<String> paths : Vault.CONFIG.values()) put(dir, paths.get(0), "{\"fake\": \"config\"}\n".getBytes(StandardCharsets.UTF_8));
    }

    private void check(String name, boolean pass, String detail) throws Exception {
        checks.put(name, detail == null ? (Object) pass : new JSONObject().put("pass", pass).put("detail", detail));
    }

    private boolean allPassed() {
        for (java.util.Iterator<String> keys = checks.keys(); keys.hasNext(); ) {
            Object value = checks.opt(keys.next());
            boolean pass = value instanceof Boolean ? (Boolean) value : value instanceof JSONObject && ((JSONObject) value).optBoolean("pass");
            if (!pass) return false;
        }
        return checks.length() > 0;
    }
}
