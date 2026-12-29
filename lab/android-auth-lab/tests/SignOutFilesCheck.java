package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * The file half of a sign-out (src/SignOutFiles.java) on a temporary directory of planted fakes ({@code FAKE-<harness>-<random>}, as VaultTest):
 * which files go, which stay byte for byte, and that Codex and Pi, both signed in to ChatGPT, stay independent. No harness, no account, no device.
 * Prints PASS or FAIL per check (tests/test_sign_out.py reads them) and ALL PASS at the end. Argument: an empty directory to plant the fakes in.
 */
public final class SignOutFilesCheck {
    interface Body { void run() throws Exception; }

    static int failures;
    static File root;

    static void check(String name, Body body) {
        try {
            plant();
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error.getClass().getSimpleName()); // never the message: it could name a planted value
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static final Map<String, byte[]> PLANTED = new LinkedHashMap<>();

    /** Every credential path of every agent, plus a config file each, holds its own fake; Pi's auth.json holds an openai entry. */
    static void plant() throws Exception {
        deleteTree(root);
        PLANTED.clear();
        SecureRandom random = new SecureRandom();
        for (Map.Entry<String, java.util.List<String>> entry : Vault.CREDENTIALS.entrySet()) {
            for (String path : entry.getValue()) {
                String value = "pi".equals(entry.getKey())
                    ? "{\"openai\": {\"type\": \"oauth\", \"refresh\": \"FAKE-pi-" + Long.toHexString(random.nextLong()) + "\"}}\n"
                    : "vibe".equals(entry.getKey()) && SignOutFiles.VIBE_OIDC.equals(path)
                        ? "{\"entries\":{\"cli-oidc:v1:tokens\":\"{\\\"access_token\\\":\\\"FAKE-vibe-oidc-" + Long.toHexString(random.nextLong()) + "\\\",\\\"refresh_token\\\":\\\"FAKE-vibe-ref-" + Long.toHexString(random.nextLong()) + "\\\"}\"},\"version\":1}\n"
                    : "vibe".equals(entry.getKey()) ? "OTHER_SETTING=kept\nMISTRAL_API_KEY=FAKE-vibe-" + Long.toHexString(random.nextLong()) + "\n"
                    : "FAKE-" + entry.getKey() + "-" + Long.toHexString(random.nextLong()) + "\n";
                put(path, value.getBytes(StandardCharsets.UTF_8));
            }
        }
        for (Map.Entry<String, java.util.List<String>> entry : Vault.CONFIG.entrySet())
            put(entry.getValue().get(0), ("config of " + entry.getKey() + "\n").getBytes(StandardCharsets.UTF_8));
    }

    /** A file a crash left: written, but not one of the planted sign-in files. */
    static void leave(String path, byte[] bytes) throws Exception {
        Files.write(new File(root, path).toPath(), bytes);
    }

    static void put(String path, byte[] bytes) throws Exception {
        File file = new File(root, path);
        file.getParentFile().mkdirs();
        Files.write(file.toPath(), bytes);
        PLANTED.put(path, bytes);
    }

    /** Every planted file outside {@code except} is still there, byte for byte. */
    static void othersUnchanged(String except) throws Exception {
        for (Map.Entry<String, byte[]> entry : PLANTED.entrySet()) {
            if (except != null && Vault.CREDENTIALS.get(except).contains(entry.getKey())) continue;
            File file = new File(root, entry.getKey());
            expect(file.isFile() && java.util.Arrays.equals(Files.readAllBytes(file.toPath()), entry.getValue()), "changed: " + entry.getKey());
        }
    }

    static void deleteTree(File file) {
        File[] children = Files.isSymbolicLink(file.toPath()) ? null : file.listFiles();
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }

    public static void main(String[] args) throws Exception {
        root = new File(args[0]);

        for (final String harness : SignOutFiles.DELETED) {
            check(harness + ": every credential file is deleted, nothing else changes", new Body() { @Override public void run() throws Exception {
                expect(SignOutFiles.remove(root, harness), "remove said nothing was there");
                expect(!SignOutFiles.left(root, harness), "a credential path still holds something");
                for (String path : Vault.CREDENTIALS.get(harness)) expect(!new File(root, path).exists(), "still there: " + path);
                othersUnchanged(harness);
            } });
            check(harness + ": a repeat finds nothing and changes nothing", new Body() { @Override public void run() throws Exception {
                SignOutFiles.remove(root, harness);
                expect(!SignOutFiles.remove(root, harness), "the repeat said something was there");
                othersUnchanged(harness);
            } });
        }

        check("agy: both the token file and credentials.enc go, settings.json stays", new Body() { @Override public void run() throws Exception {
            SignOutFiles.remove(root, "agy");
            expect(!new File(root, "harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token").exists(), "token file stayed");
            expect(!new File(root, "harness/agy/home/.gemini/antigravity-cli/credentials.enc").exists(), "credentials.enc stayed");
            expect(new File(root, "harness/agy/home/.gemini/antigravity-cli/settings.json").isFile(), "settings.json went");
        } });

        check("codex and pi both on ChatGPT: signing out of Codex leaves Pi's auth.json byte for byte", new Body() { @Override public void run() throws Exception {
            byte[] pi = PLANTED.get("harness/pi/home/.pi/agent/auth.json");
            SignOutFiles.remove(root, "codex");
            expect(java.util.Arrays.equals(Files.readAllBytes(new File(root, "harness/pi/home/.pi/agent/auth.json").toPath()), pi), "Pi's sign-in changed");
            othersUnchanged("codex");
        } });

        check("pi: the openai entry goes, every other entry stays; a repeat finds nothing", new Body() { @Override public void run() throws Exception {
            put("harness/pi/home/.pi/agent/auth.json", "{\"openai\": {\"type\": \"oauth\", \"refresh\": \"FAKE-pi-o\", \"expires\": 1790000000000}, \"anthropic\": {\"type\": \"api_key\", \"key\": \"FAKE-pi-a\"}}".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.left(root, "pi"), "openai entry not seen");
            expect(SignOutFiles.remove(root, "pi"), "remove found nothing");
            String auth = new String(Files.readAllBytes(new File(root, "harness/pi/home/.pi/agent/auth.json").toPath()), StandardCharsets.UTF_8);
            expect(!auth.contains("openai") && auth.contains("FAKE-pi-a"), "entries wrong after removal");
            expect(!SignOutFiles.left(root, "pi") && !SignOutFiles.remove(root, "pi"), "repeat not clean");
            othersUnchanged("pi");
        } });

        check("pi: a damaged auth.json is refused and left as it was", new Body() { @Override public void run() throws Exception {
            put("harness/pi/home/.pi/agent/auth.json", "not json".getBytes(StandardCharsets.UTF_8));
            boolean refused = false;
            try { SignOutFiles.remove(root, "pi"); } catch (Exception expected) { refused = true; }
            expect(refused && SignOutFiles.left(root, "pi"), "a damaged file counted as signed out");
            expect(new String(Files.readAllBytes(new File(root, "harness/pi/home/.pi/agent/auth.json").toPath()), StandardCharsets.UTF_8).equals("not json"), "changed");
        } });

        check("pi: a linked auth.json is refused before anything reads it", new Body() { @Override public void run() throws Exception {
            File auth = new File(root, "harness/pi/home/.pi/agent/auth.json");
            auth.delete();
            Files.createSymbolicLink(auth.toPath(), new File(root, "harness/codex/home/.codex/auth.json").toPath());
            boolean refused = false;
            try { SignOutFiles.remove(root, "pi"); } catch (java.io.IOException expected) { refused = true; }
            expect(refused && SignOutFiles.left(root, "pi"), "a linked auth.json was used");
            othersUnchanged("pi");
        } });

        check("vibe: a quoted key is found; a look-alike line inside another quoted value is kept", new Body() { @Override public void run() throws Exception {
            String text = "NOTE=\"line one\nMISTRAL_API_KEY=not-a-binding\nend\"\n'MISTRAL_API_KEY'='FAKE-vibe-q'\nZ=1\n";
            put("harness/vibe/home/.vibe/.env", text.getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.remove(root, "vibe"), "quoted key not found");
            String env = new String(Files.readAllBytes(new File(root, "harness/vibe/home/.vibe/.env").toPath()), StandardCharsets.UTF_8);
            expect(env.equals("NOTE=\"line one\nMISTRAL_API_KEY=not-a-binding\nend\"\nZ=1\n"), "other settings changed");
        } });

        check("a crash-left staging file at each known path is gone after app start's clear and at that agent's next sign-out; other files untouched", new Body() { @Override public void run() throws Exception {
            String piStaging = "harness/pi/home/.pi/agent/auth.json" + SignOutFiles.STAGING_SUFFIX;
            String vibeStaging = "harness/vibe/home/.vibe/.env" + SignOutFiles.STAGING_SUFFIX;
            expect(SignOutFiles.stagingPaths().equals(java.util.Arrays.asList(piStaging, vibeStaging)), "unexpected known paths");
            leave(piStaging, "{\"anthropic\":{\"key\":\"FAKE-kept\"}}\n".getBytes(StandardCharsets.UTF_8));
            leave(vibeStaging, "OTHER=FAKE\n".getBytes(StandardCharsets.UTF_8));
            leave("harness/codex/home/.codex/auth.json" + SignOutFiles.STAGING_SUFFIX, "not ours\n".getBytes(StandardCharsets.UTF_8));
            SignOutFiles.clearStaging(root);
            expect(!new File(root, piStaging).exists() && !new File(root, vibeStaging).exists(), "app start's clear left a staging file");
            expect(new File(root, "harness/codex/home/.codex/auth.json" + SignOutFiles.STAGING_SUFFIX).isFile(), "a file outside the known paths was deleted");
            othersUnchanged(null);
            new File(root, "harness/codex/home/.codex/auth.json" + SignOutFiles.STAGING_SUFFIX).delete();
            leave(vibeStaging, "OTHER=FAKE\n".getBytes(StandardCharsets.UTF_8));
            SignOutFiles.remove(root, "vibe");
            expect(!new File(root, vibeStaging).exists(), "Vibe's next sign-out left its staging file");
        } });

        check("a link at a known staging path (to a real credentials folder) blocks and stays; the folder survives; gone, the block lifts", new Body() { @Override public void run() throws Exception {
            File folder = new File(root, "harness/codex/home/.codex");
            File link = new File(root, "harness/pi/home/.pi/agent/auth.json" + SignOutFiles.STAGING_SUFFIX);
            SignOutFiles.clearStaging(root);
            Files.createSymbolicLink(link.toPath(), folder.toPath());
            boolean failed = false;
            try { SignOutFiles.clearStaging(root); } catch (java.io.IOException expected) { failed = true; }
            expect(failed && SignOutFiles.stagingStuck() && Files.isSymbolicLink(link.toPath()), "a link at a known staging path was not blocked");
            othersUnchanged(null);
            Files.delete(link.toPath());
            SignOutFiles.clearStaging(root);
            expect(!SignOutFiles.stagingStuck(), "the block stayed once the link was gone");
        } });

        check("a failed rewrite leaves no staging file behind", new Body() { @Override public void run() throws Exception {
            File target = new File(root, "harness/pi/home/.pi/agent/blocker");
            expect(new File(target, "inner").mkdirs(), "setup");
            boolean failed = false;
            try { SignOutFiles.replace(target, "FAKE-kept\n".getBytes(StandardCharsets.UTF_8)); } catch (java.io.IOException expected) { failed = true; }
            expect(failed, "the rename over a non-empty directory worked");
            expect(!new File(target.getPath() + SignOutFiles.STAGING_SUFFIX).exists(), "the failed rewrite left its staging file");
            deleteTree(target);
        } });

        check("vibe: the key in a vault staging copy keeps left() true (not proven signed out)", new Body() { @Override public void run() throws Exception {
            leave("harness/vibe/home/.vibe/" + Vault.STAGING + "1.tmp", PLANTED.get("harness/vibe/home/.vibe/.env"));
            SignOutFiles.remove(root, "vibe");
            expect(SignOutFiles.left(root, "vibe"), "a vault staging copy holding the key was ignored");
            new File(root, "harness/vibe/home/.vibe/" + Vault.STAGING + "1.tmp").delete();
        } });

        check("clears and rewrites are serialized: while one clear is held, another clear and a rewrite wait; the older clear never lifts a newer block", new Body() { @Override public void run() throws Exception {
            File piOdd = new File(root, "harness/pi/home/.pi/agent/auth.json" + SignOutFiles.STAGING_SUFFIX);
            File vibeOdd = new File(root, "harness/vibe/home/.vibe/.env" + SignOutFiles.STAGING_SUFFIX);
            final File piAuth = new File(root, "harness/pi/home/.pi/agent/auth.json");
            SignOutFiles.clearStaging(root);
            expect(!SignOutFiles.stagingStuck() && piOdd.mkdir(), "setup");
            try { SignOutFiles.clearStaging(root); } catch (java.io.IOException expected) { }
            expect(SignOutFiles.stagingStuck() && piOdd.delete(), "the first block was not set");
            final java.util.concurrent.CountDownLatch checked = new java.util.concurrent.CountDownLatch(1), release = new java.util.concurrent.CountDownLatch(1);
            final Throwable[] errors = new Throwable[3];
            Thread older = new Thread(new Runnable() { @Override public void run() {
                try {
                    SignOutFiles.clearStaging(root, new Runnable() { @Override public void run() {
                        checked.countDown(); // both paths seen clean; held here, inside the lock, before the lift
                        try { release.await(); } catch (InterruptedException interrupted) { throw new IllegalStateException(interrupted); }
                    } });
                } catch (Throwable error) { errors[0] = error; }
            } });
            Thread newer = new Thread(new Runnable() { @Override public void run() {
                try { SignOutFiles.clearStaging(root); } catch (Throwable error) { errors[1] = error; }
            } });
            Thread rewrite = new Thread(new Runnable() { @Override public void run() {
                try { SignOutFiles.replace(piAuth, "{}\n".getBytes(StandardCharsets.UTF_8)); } catch (Throwable error) { errors[2] = error; }
            } });
            try {
                older.start();
                expect(checked.await(10, java.util.concurrent.TimeUnit.SECONDS), "the older clear never reached its lift");
                expect(vibeOdd.mkdir(), "setup"); // a newer block, there before the waiting clear runs
                newer.start();
                rewrite.start();
                Thread.sleep(300);
                expect(newer.isAlive() && rewrite.isAlive(), "a clear or a rewrite ran while another clear was in progress");
            } finally {
                release.countDown();
                older.join(10000);
                newer.join(10000);
                rewrite.join(10000);
            }
            expect(errors[0] == null && errors[2] == null && errors[1] instanceof java.io.IOException, "the clears and the rewrite did not end as set up");
            expect(new String(Files.readAllBytes(piAuth.toPath()), StandardCharsets.UTF_8).equals("{}\n"), "the rewrite did not land");
            expect(SignOutFiles.stagingStuck(), "the older clear lifted the newer block");
            expect(vibeOdd.delete(), "cleanup");
            SignOutFiles.clearStaging(root);
            expect(!SignOutFiles.stagingStuck(), "a clear that saw every block gone did not lift them");
        } });

        check("a known staging path that is a directory, a link or a special file blocks with a status line; gone, the block lifts", new Body() { @Override public void run() throws Exception {
            File odd = new File(root, "harness/vibe/home/.vibe/.env" + SignOutFiles.STAGING_SUFFIX);
            File target = new File(root, "harness/codex/home/.codex/auth.json");
            String[] kinds = {"a directory", "a link", "a special file"};
            for (String kind : kinds) {
                SignOutFiles.clearStaging(root);
                expect(!SignOutFiles.stagingStuck(), "setup");
                if (kind.equals("a directory")) expect(odd.mkdir(), "setup");
                else if (kind.equals("a link")) Files.createSymbolicLink(odd.toPath(), target.toPath());
                else expect(new ProcessBuilder("mkfifo", odd.getPath()).start().waitFor() == 0, "setup: mkfifo");
                boolean failed = false;
                try { SignOutFiles.clearStaging(root); } catch (java.io.IOException expected) { failed = true; }
                String status = SignOutFiles.stagingBlock();
                expect(failed && SignOutFiles.stagingStuck() && status != null && status.startsWith("agents not admitted: ") && status.contains(" is " + kind + ","),
                    kind + " was not blocked with its status line");
                expect(Files.exists(odd.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS), kind + " was removed");
                Files.delete(odd.toPath());
                SignOutFiles.clearStaging(root);
                expect(!SignOutFiles.stagingStuck() && SignOutFiles.stagingBlock() == null, kind + ": the block stayed once it was gone");
            }
            othersUnchanged(null);
        } });

        check("vibe: an escaped single quote keeps a look-alike line inside the single-quoted value", new Body() { @Override public void run() throws Exception {
            String text = "NOTE='it\\'s\nMISTRAL_API_KEY=inside'\nMISTRAL_API_KEY=FAKE-vibe-s\n";
            put("harness/vibe/home/.vibe/.env", text.getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.remove(root, "vibe"), "key not found");
            String env = new String(Files.readAllBytes(new File(root, "harness/vibe/home/.vibe/.env").toPath()), StandardCharsets.UTF_8);
            expect(env.equals("NOTE='it\\'s\nMISTRAL_API_KEY=inside'\n"), "the quoted value changed");
        } });

        check("vibe: a key left in an interrupted .tmp_ write is not proven absent", new Body() { @Override public void run() throws Exception {
            put("harness/vibe/home/.vibe/.env", "A=1\n".getBytes(StandardCharsets.UTF_8));
            put("harness/vibe/home/.vibe/.tmp_abc", "MISTRAL_API_KEY=FAKE-vibe-t\n".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.left(root, "vibe"), "the .tmp_ key was missed");
        } });

        check("vibe: only the MISTRAL_API_KEY line goes; the other lines and files stay", new Body() { @Override public void run() throws Exception {
            expect(SignOutFiles.remove(root, "vibe"), "remove said no key was there");
            String env = new String(Files.readAllBytes(new File(root, "harness/vibe/home/.vibe/.env").toPath()), StandardCharsets.UTF_8);
            expect(env.contains("OTHER_SETTING=kept") && !env.contains("MISTRAL_API_KEY"), "the .env is not as expected");
            expect(!new File(root, SignOutFiles.VIBE_OIDC).exists(), "oidc_tokens.json stayed");
            expect(!SignOutFiles.left(root, "vibe"), "left() still sees a key");
            expect(!SignOutFiles.remove(root, "vibe"), "a repeat found a key");
            othersUnchanged("vibe");
        } });

        check("vibe: OIDC-only removes oidc_tokens.json and auth_mechanism.json, keeps .env untouched", new Body() { @Override public void run() throws Exception {
            byte[] envOnly = "OTHER_SETTING=kept\n".getBytes(StandardCharsets.UTF_8);
            put(SignOutFiles.VIBE_ENV, envOnly);
            leave(SignOutFiles.VIBE_AUTH_MECHANISM, "{\"version\":1,\"mechanism\":\"oidc\",\"source\":\"explicit\"}\n".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.left(root, "vibe"), "left() missed oidc_tokens.json");
            expect(SignOutFiles.remove(root, "vibe"), "remove said nothing was there");
            expect(!new File(root, SignOutFiles.VIBE_OIDC).exists(), "oidc_tokens.json stayed");
            expect(!new File(root, SignOutFiles.VIBE_AUTH_MECHANISM).exists(), "auth_mechanism.json stayed");
            expect(java.util.Arrays.equals(Files.readAllBytes(new File(root, SignOutFiles.VIBE_ENV).toPath()), envOnly), ".env changed");
            expect(!SignOutFiles.left(root, "vibe") && !SignOutFiles.remove(root, "vibe"), "repeat not clean");
            othersUnchanged("vibe");
        } });

        check("vibe: dual (.env key + OIDC + auth_mechanism.json) removes all credentials and keeps OTHER_SETTING", new Body() { @Override public void run() throws Exception {
            leave(SignOutFiles.VIBE_AUTH_MECHANISM, "{\"version\":1,\"mechanism\":\"oidc\",\"source\":\"explicit\"}\n".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.remove(root, "vibe"), "remove said nothing was there");
            String env = new String(Files.readAllBytes(new File(root, SignOutFiles.VIBE_ENV).toPath()), StandardCharsets.UTF_8);
            expect(env.equals("OTHER_SETTING=kept\n"), "unexpected .env");
            expect(!new File(root, SignOutFiles.VIBE_OIDC).exists() && !new File(root, SignOutFiles.VIBE_AUTH_MECHANISM).exists(), "OIDC files stayed");
            expect(!SignOutFiles.left(root, "vibe"), "left() still true");
            othersUnchanged("vibe");
        } });

        check("vibe: symlink or directory at oidc_tokens.json is refused and left() stays true", new Body() { @Override public void run() throws Exception {
            File target = new File(root, "oidc-keep.json");
            Files.write(target.toPath(), "keep\n".getBytes(StandardCharsets.UTF_8));
            File oidc = new File(root, SignOutFiles.VIBE_OIDC);
            oidc.delete();
            Files.createSymbolicLink(oidc.toPath(), target.toPath());
            boolean linkRefused = false;
            try { SignOutFiles.remove(root, "vibe"); } catch (java.io.IOException expected) { linkRefused = true; }
            expect(linkRefused && SignOutFiles.left(root, "vibe") && target.isFile(), "symlink oidc_tokens.json was not refused");
            oidc.delete();
            expect(new File(oidc, "inner").mkdirs(), "setup dir");
            boolean dirRefused = false;
            try { SignOutFiles.remove(root, "vibe"); } catch (java.io.IOException expected) { dirRefused = true; }
            expect(dirRefused && SignOutFiles.left(root, "vibe"), "directory oidc_tokens.json was not refused");
        } });

        check("vibe: .vibe-*.tmp with OIDC or truncated JSON keeps left() true; harmless JSON does not", new Body() { @Override public void run() throws Exception {
            put(SignOutFiles.VIBE_ENV, "OTHER_SETTING=kept\n".getBytes(StandardCharsets.UTF_8));
            new File(root, SignOutFiles.VIBE_OIDC).delete();
            File temp = new File(root, "harness/vibe/home/.vibe/.vibe-0123456789abcdef.tmp");
            Files.write(temp.toPath(), "{\"version\":1,\"mechanism\":\"oidc\"}\n".getBytes(StandardCharsets.UTF_8));
            expect(!SignOutFiles.left(root, "vibe"), "harmless auth_mechanism temp false-positived");
            Files.write(temp.toPath(), "{\"entries\":{\"cli-oidc:v1:tokens\":\"{}\"},\"version\":1}".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.left(root, "vibe"), "OIDC temp missed");
            Files.write(temp.toPath(), "{\"entries\":{\"cli-oid".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.left(root, "vibe"), "truncated temp missed");
            temp.delete();
        } });

        check("vibe: path-aware holds() treats oidc_tokens.json as a whole-file credential and checks .env bindings", new Body() { @Override public void run() throws Exception {
            expect(SignOutFiles.holds("vibe", SignOutFiles.VIBE_OIDC, new byte[] {1}), "oidc blob not treated as credential");
            expect(!SignOutFiles.holds("vibe", SignOutFiles.VIBE_OIDC, null), "null oidc blob");
            expect(!SignOutFiles.holds("vibe", SignOutFiles.VIBE_ENV, "A=1\n".getBytes(StandardCharsets.UTF_8)), "env without key");
            expect(SignOutFiles.holds("vibe", SignOutFiles.VIBE_ENV, "MISTRAL_API_KEY=x\n".getBytes(StandardCharsets.UTF_8)), "env with key");
        } });

        check("vibe: a CRLF .env line is removed and seen in a sealed copy", new Body() { @Override public void run() throws Exception {
            put("harness/vibe/home/.vibe/.env", "A=1\r\nMISTRAL_API_KEY=FAKE-vibe-crlf\r\nB=2\r\n".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.holds("vibe", "MISTRAL_API_KEY=x\r\n".getBytes(StandardCharsets.UTF_8)), "sealed CRLF key not seen");
            expect(SignOutFiles.remove(root, "vibe"), "CRLF key not found");
            String env = new String(Files.readAllBytes(new File(root, "harness/vibe/home/.vibe/.env").toPath()), StandardCharsets.UTF_8);
            expect(!env.contains("MISTRAL") && env.contains("A=1\r\n") && env.contains("B=2\r\n"), "CRLF lines not kept as they were");
        } });

        check("vibe: a bare CR keeps the next setting byte for byte", new Body() { @Override public void run() throws Exception {
            put("harness/vibe/home/.vibe/.env", "MISTRAL_API_KEY=FAKE-vibe-cr\rOTHER=kept\nLAST=1".getBytes(StandardCharsets.UTF_8));
            expect(SignOutFiles.remove(root, "vibe"), "key not found");
            String env = new String(Files.readAllBytes(new File(root, "harness/vibe/home/.vibe/.env").toPath()), StandardCharsets.UTF_8);
            expect(env.equals("OTHER=kept\nLAST=1"), "other settings changed");
        } });

        check("vibe: a planted link at the staging name refuses the sign-out and blocks; its target is unchanged", new Body() { @Override public void run() throws Exception {
            File staging = new File(root, "harness/vibe/home/.vibe/.env" + SignOutFiles.STAGING_SUFFIX);
            SignOutFiles.clearStaging(root);
            Files.createSymbolicLink(staging.toPath(), new File(root, "harness/codex/home/.codex/auth.json").toPath());
            boolean refused = false;
            try { SignOutFiles.remove(root, "vibe"); } catch (java.io.IOException expected) { refused = true; }
            expect(refused && SignOutFiles.stagingStuck(), "the sign-out went on past a link at its staging path");
            othersUnchanged(null);
            Files.delete(staging.toPath());
            SignOutFiles.clearStaging(root);
        } });

        check("a linked directory on the way to a sign-in file: nothing is deleted anywhere, and left() says not proven", new Body() { @Override public void run() throws Exception {
            File codexDir = new File(root, "harness/codex/home/.codex");
            deleteTree(codexDir);
            Files.createSymbolicLink(codexDir.toPath(), new File(root, "harness/pi/home/.pi/agent").toPath());
            Files.write(new File(root, "harness/pi/home/.pi/agent/auth.json").toPath(), PLANTED.get("harness/pi/home/.pi/agent/auth.json"));
            boolean refused = false;
            try { SignOutFiles.remove(root, "codex"); } catch (java.io.IOException expected) { refused = true; }
            expect(refused, "a linked parent was followed");
            expect(SignOutFiles.left(root, "codex"), "left() trusted a linked parent");
            expect(new File(root, "harness/pi/home/.pi/agent/auth.json").isFile(), "the link's target was deleted");
        } });

        check("a sealed copy: the same proof on bytes", new Body() { @Override public void run() throws Exception {
            expect(SignOutFiles.holds("codex", new byte[] {1}) && !SignOutFiles.holds("codex", null), "file agents");
            expect(!SignOutFiles.holds("vibe", "A=1\n".getBytes(StandardCharsets.UTF_8)) && SignOutFiles.holds("vibe", "MISTRAL_API_KEY=x".getBytes(StandardCharsets.UTF_8)), "vibe");
            expect(SignOutFiles.holds("pi", "{\"openai\": {}}".getBytes(StandardCharsets.UTF_8)) && !SignOutFiles.holds("pi", "{}".getBytes(StandardCharsets.UTF_8)), "pi");
        } });

        check("a link at a credential path is refused: nothing is deleted, its target stays, left() says not proven", new Body() { @Override public void run() throws Exception {
            File target = new File(root, "elsewhere.txt");
            Files.write(target.toPath(), "kept\n".getBytes(StandardCharsets.UTF_8));
            File auth = new File(root, "harness/codex/home/.codex/auth.json");
            auth.delete();
            Files.createSymbolicLink(auth.toPath(), target.toPath());
            boolean refused = false;
            try { SignOutFiles.remove(root, "codex"); } catch (java.io.IOException expected) { refused = true; }
            expect(refused && SignOutFiles.left(root, "codex"), "a linked credential path was used");
            expect(target.isFile(), "the link's target was deleted");
        } });

        check("a directory at a credential path is not a removed sign-in: remove throws and left() says so", new Body() { @Override public void run() throws Exception {
            File auth = new File(root, "harness/claude/home/.claude/.credentials.json");
            auth.delete();
            new File(auth, "inner").mkdirs();
            boolean threw = false;
            try { SignOutFiles.remove(root, "claude"); } catch (java.io.IOException expected) { threw = true; }
            expect(threw, "a directory counted as removed");
            expect(SignOutFiles.left(root, "claude"), "left() missed the directory");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
