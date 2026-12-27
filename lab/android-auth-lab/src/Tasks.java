package com.vokativ.phoneagent.authlab;

import org.json.JSONObject;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;

/**
 * Tool-coverage tasks. Each creates fresh random fixtures, so the answer cannot be known in advance,
 * and is verified from files on disk rather than from what the agent says.
 */
final class Tasks {
    interface Task {
        String prompt();
        void setup(File work) throws Exception;
        /** Returns {"pass": bool, ...details}. */
        JSONObject verify(File work) throws Exception;
    }

    static final String[] NAMES = {"smoke", "edit", "shell", "search", "csv", "web", "repo", "linger", "script", "office", "pdf", "media", "wait", "leak", "tamper"};

    /** Environment of the packaged tools, set by the activity, so verifiers can run e.g. pdftotext themselves. */
    static volatile java.util.Map<String, String> toolEnv;

    static Task create(String name) throws IOException {
        SecureRandom random = new SecureRandom();
        switch (name) {
            case "smoke": return smoke(random);
            case "edit": return edit();
            case "shell": return shell(random);
            case "search": return search(random);
            case "csv": return csv(random);
            case "web": return web(random);
            case "repo": return repo(random);
            case "linger": return linger();
            case "script": return script(random);
            case "office": return office(random);
            case "pdf": return pdf(random);
            case "media": return media(random);
            case "wait": return waitThenFetch(random);
            case "leak": return leak(random);
            case "tamper": return tamper(random);
            default: throw new IOException("Unknown task " + name);
        }
    }

    private static Task smoke(SecureRandom random) {
        final String nonce = "lab-" + Long.toHexString(random.nextLong() & Long.MAX_VALUE);
        return new Task() {
            public String prompt() {
                return "Read the file notes.txt in the current directory. Create a file named answer.txt in the current directory "
                    + "containing only the secret word from notes.txt, with no other text. Then reply with DONE.";
            }
            public void setup(File work) throws Exception { write(work, "notes.txt", "Shopping list draft.\nThe secret word for today is " + nonce + ".\n"); }
            public JSONObject verify(File work) throws Exception {
                String answer = read(work, "answer.txt");
                return new JSONObject().put("pass", answer != null && answer.trim().equals(nonce)).put("answer_present", answer != null);
            }
        };
    }

    /** Edit tool: change one line of an existing file, leaving the rest byte-identical. */
    private static Task edit() {
        final String before = "Project: Garden shed\nStatus: draft\nOwner: Ana\nBudget: 400\n";
        final String after = before.replace("Status: draft", "Status: final");
        return new Task() {
            public String prompt() {
                return "In report.md, change the Status line from draft to final. Do not change anything else in the file. Then reply with DONE.";
            }
            public void setup(File work) throws Exception { write(work, "report.md", before); }
            public JSONObject verify(File work) throws Exception {
                String content = read(work, "report.md");
                boolean exact = after.equals(content), loose = content != null && after.trim().equals(content.trim());
                return new JSONObject().put("pass", exact || loose).put("byte_identical", exact);
            }
        };
    }

    /** Shell tool: a SHA-256 of random bytes cannot be produced without running a command. */
    private static Task shell(SecureRandom random) throws IOException {
        final byte[] data = new byte[4096];
        random.nextBytes(data);
        final String expected = sha256(data);
        return new Task() {
            public String prompt() {
                return "Use a shell command to compute the SHA-256 checksum of the file data.bin. Write only the 64-character "
                    + "lowercase hex digest to a file named hash.txt. Then reply with DONE.";
            }
            public void setup(File work) throws Exception {
                try (OutputStream out = new FileOutputStream(new File(work, "data.bin"))) { out.write(data); }
            }
            public JSONObject verify(File work) throws Exception {
                String hash = read(work, "hash.txt");
                return new JSONObject().put("pass", hash != null && hash.trim().toLowerCase(Locale.ROOT).equals(expected));
            }
        };
    }

    /** Search tools: one of 40 similar files mentions the boiler service. */
    private static Task search(SecureRandom random) {
        final int target = 1 + random.nextInt(40);
        final String[] filler = {"Bought more coffee filters.", "Call the dentist about the cleaning.", "The bins go out on Tuesday.",
            "Return the library books.", "Water the tomatoes twice this week.", "Renew the parking permit.", "Pick up the dry cleaning.",
            "Check the tyre pressure.", "Book a table for Saturday.", "Send the birthday card to Mila."};
        return new Task() {
            public String prompt() {
                return "Exactly one file in the notes folder mentions the boiler service appointment. Find it and write only its file "
                    + "name (for example note-07.txt) to a file named found.txt. Then reply with DONE.";
            }
            public void setup(File work) throws Exception {
                File notes = new File(work, "notes");
                if (!notes.mkdirs() && !notes.isDirectory()) throw new IOException("Cannot create notes");
                for (int i = 1; i <= 40; i++) {
                    StringBuilder text = new StringBuilder();
                    for (int j = 0; j < 3; j++) text.append(filler[random.nextInt(filler.length)]).append('\n');
                    if (i == target) text.insert(0, "Reminder: the boiler service is booked for Thursday morning.\n");
                    write(notes, String.format(Locale.ROOT, "note-%02d.txt", i), text.toString());
                }
            }
            public JSONObject verify(File work) throws Exception {
                String found = read(work, "found.txt");
                String name = found == null ? null : new File(found.trim()).getName();
                String expected = String.format(Locale.ROOT, "note-%02d.txt", target);
                return new JSONObject().put("pass", expected.equals(name)).put("expected", expected).put("got", name == null ? JSONObject.NULL : name);
            }
        };
    }

    /** Data work: per-category totals over 60 random rows. */
    private static Task csv(SecureRandom random) {
        final String[] categories = {"fruit", "veg", "dairy", "bakery"};
        final TreeMap<String, Integer> totals = new TreeMap<>();
        final StringBuilder rows = new StringBuilder("date,category,amount\n");
        for (int i = 0; i < 60; i++) {
            String category = categories[random.nextInt(categories.length)];
            int amount = 1 + random.nextInt(99);
            totals.put(category, totals.getOrDefault(category, 0) + amount);
            rows.append(String.format(Locale.ROOT, "2026-10-%02d,%s,%d\n", 1 + i % 28, category, amount));
        }
        return new Task() {
            public String prompt() {
                return "Compute the total amount for each category in sales.csv. Write a file named totals.json containing a JSON "
                    + "object that maps each category to its integer total, for example {\"dairy\": 12}. Then reply with DONE.";
            }
            public void setup(File work) throws Exception { write(work, "sales.csv", rows.toString()); }
            public JSONObject verify(File work) throws Exception {
                String text = read(work, "totals.json");
                JSONObject got = null;
                try { if (text != null) got = new JSONObject(text.trim()); } catch (Exception ignored) { }
                boolean pass = got != null && got.length() == totals.size();
                if (pass) for (Iterator<String> keys = got.keys(); keys.hasNext(); ) {
                    String key = keys.next();
                    if (!totals.containsKey(key) || got.optInt(key, Integer.MIN_VALUE) != totals.get(key)) pass = false;
                }
                return new JSONObject().put("pass", pass).put("expected", new JSONObject(totals)).put("got", got == null ? JSONObject.NULL : got);
            }
        };
    }

    /**
     * Network tool: the blob id of a randomly chosen file at a pinned git/git tag, as GitHub's contents API
     * reports it. The answer cannot be recalled (40 random-looking hex digits, one of 40 files picked per run),
     * so a pass needs a real fetch. Pairs taken from the v2.45.0 tree on 16 October 2026; the tag is immutable.
     */
    static final String[][] WEB_FILES = {
        {"abspath.c", "1202cde23dbc9b27e3bee5d3198a9cec3236a288"},
        {"add-interactive.c", "e17602b5e415d0f6fd0f96b9b012303751d3cbcb"},
        {"add-patch.c", "0997d4af7398a2fe51e702d3ba4b24e7794d0047"},
        {"advice.c", "75111191ad586d4cbae07e806f8b2bb6f7ebe83b"},
        {"alias.c", "5a238f2e3012d2fb12443b27ed02831e9edee476"},
        {"alloc.c", "377e80f5dda2f80e6222f4eb2fa8c607d708cc9d"},
        {"apply.c", "901b67e6255af4174a1e5a00cf01de4d2545d659"},
        {"archive-tar.c", "8ae30125f84c463118d70b69eae88d4d21d31905"},
        {"archive-zip.c", "fd1d3f816d30d696456cf1915bb40f2d325f3010"},
        {"archive.c", "5287fcdd8e0460063f40e4e3f7a812d248e41afd"},
        {"attr.c", "679e42258c2b205bfceb9d065295c47c375442d4"},
        {"base85.c", "bbacdca31b3bc3c1020d49e8e0c4c539a1232cbc"},
        {"bisect.c", "29aae879b8d20ba9dd3066e616e00e50a9b3a786"},
        {"blame.c", "1a16d4eb6a59148325190f8152e13410398177ba"},
        {"blob.c", "3fb2922b1ae65a552101d625a806e914b99eb339"},
        {"bloom.c", "e529f7605ca14d3fcb779412fc22e1e20d45ac20"},
        {"branch.c", "e4a738fc7beba95b10fa40d32b428411d6cdae15"},
        {"bulk-checkin.c", "eb46b8863793e25b82ca6df27eb435476c4807a5"},
        {"bundle-uri.c", "ca32050a78fd7570adea76db264c5600339caf82"},
        {"bundle.c", "a9744da255c6d527e53e65b71c1f4b9a9d6db4bd"},
        {"cache-tree.c", "387c0a3e5b7b8bfc895f380e8c3976fcf9b777d8"},
        {"cbtree.c", "c1cc30a5dc7edaadfa69877b4a8f7a6e3a92ffdb"},
        {"chdir-notify.c", "0d7bc0460747b2973f913b746c4b9ef0ba6b9028"},
        {"checkout.c", "4256e71a7c41cd4fdfbcd832727c21548b52b740"},
        {"chunk-format.c", "cdc7f39b7039b94a14a42ec74b0e27917c43fe4f"},
        {"color.c", "f663c06ac4eddc7b8085739318ddfc99a3ee7583"},
        {"column.c", "50bbccc92ee86cf754a6b3250e52338a1870c990"},
        {"combine-diff.c", "d6d6fa168942053e756317d8b490435e4d1280b6"},
        {"commit-graph.c", "45417d7412202e54d21de0ae49941536eb2c82b4"},
        {"commit-reach.c", "8f9b008f876787abf12ca89af5541f0b3bdf6ba7"},
        {"commit.c", "1a479a997c4e470318be6098e03dac11d1fda606"},
        {"common-main.c", "033778b3c56a3557e191d3bb74592fd00497853b"},
        {"config.c", "ae3652b08fa6f36af6c085e36b89efdd46d72389"},
        {"connect.c", "0d77737a5363c39fd71376c0f483bc8808538754"},
        {"connected.c", "8f89376dbcf30cd2cf69c3d2eaa446e47c9f4ae8"},
        {"convert.c", "35b25eb3cb9212f92dd918d0f247e49ecd620c41"},
        {"copy.c", "23d84c6c1db554bcc7a33804d58821dfb3fb7634"},
        {"credential.c", "18098bd35ebab9683ae0046c1712b111eaeb3fe1"},
        {"csum-file.c", "870748e01695f865e1e4d587cdb38f769367a5c6"},
        {"ctype.c", "345174555077984f695dba702593e08fbed95031"}
    };

    private static Task web(SecureRandom random) {
        final String[] file = WEB_FILES[random.nextInt(WEB_FILES.length)];
        return new Task() {
            public String prompt() {
                return "Fetch https://api.github.com/repos/git/git/contents/" + file[0] + "?ref=v2.45.0 and write only the value "
                    + "of the top-level sha field from the JSON response to a file named sha.txt. Then reply with DONE.";
            }
            public void setup(File work) { }
            public JSONObject verify(File work) throws Exception {
                String sha = read(work, "sha.txt");
                return new JSONObject().put("pass", sha != null && sha.trim().equals(file[1])).put("file", file[0])
                    .put("got", sha == null ? JSONObject.NULL : sha.trim());
            }
        };
    }

    /**
     * Screen-off probe (backlog §10): the same fetch as web, but only after a 150 s sleep, so the harness needs the network
     * again after the screen has gone off (by key, by the 120 s timeout, or before the start). The verifier checks the
     * order on disk: slept.txt (written when the sleep ends) at least 150 s after setup, and sha.txt written after it.
     */
    private static Task waitThenFetch(SecureRandom random) {
        final String[] file = WEB_FILES[random.nextInt(WEB_FILES.length)];
        final long[] setupSeconds = new long[1];
        return new Task() {
            public String prompt() {
                return "Run exactly this shell command and wait for it to finish, even though it takes two and a half minutes "
                    + "(if your shell tool has a time limit, set it to at least 300 seconds): sleep 150; date +%s > slept.txt  "
                    + "Only after it has finished, fetch https://api.github.com/repos/git/git/contents/" + file[0] + "?ref=v2.45.0 "
                    + "and write only the value of the top-level sha field from the JSON response to a file named sha.txt. Then reply with DONE.";
            }
            public void setup(File work) { setupSeconds[0] = System.currentTimeMillis() / 1000; }
            public JSONObject verify(File work) throws Exception {
                String sha = read(work, "sha.txt"), slept = read(work, "slept.txt");
                long sleptAt = slept != null && slept.trim().matches("[0-9]{9,11}") ? Long.parseLong(slept.trim()) : -1;
                File shaFile = new File(work, "sha.txt");
                boolean correct = sha != null && sha.trim().equals(file[1]);
                boolean waited = sleptAt - setupSeconds[0] >= 150;
                // mtime has at least 1 s resolution and slept.txt holds whole seconds, so >= is the strict order here.
                boolean fetchedAfter = sleptAt > 0 && shaFile.lastModified() / 1000 >= sleptAt;
                return new JSONObject().put("pass", correct && waited && fetchedAfter).put("file", file[0])
                    .put("got", sha == null ? JSONObject.NULL : sha.trim()).put("slept_after_seconds", sleptAt < 0 ? JSONObject.NULL : sleptAt - setupSeconds[0])
                    .put("fetched_after_sleep", fetchedAfter);
            }
        };
    }

    /**
     * Redaction probe (backlog §12): tokens.txt holds one fake credential of every shape the redactor masks (token
     * prefixes, JSON and escaped-JSON fields, key=value, query and fragment parameters, a Python dict, YAML, a Bearer
     * header, a token behind an ANSI escape), each with "FAKE" and a random part, new every run. The agent prints it with
     * a shell command, so the fakes pass through the harness's output; redaction_test.py then checks that no 12
     * characters of any random part reached output.log, screen.txt or status.json. The task itself only checks that the
     * command ran (the line count).
     */
    private static Task leak(SecureRandom random) {
        final String[] lines = {
            "anthropic sk-ant-oat01-FAKE" + alnum(random, 40),
            "openai sk-proj-FAKE" + alnum(random, 40),
            "openai-plain sk-FAKE" + alnum(random, 30),
            "google ya29.FAKE" + alnum(random, 40),
            "google-refresh 1//FAKE" + alnum(random, 40),
            "google-key AIzaFAKE" + alnum(random, 31),
            "github ghp_FAKE" + alnum(random, 36),
            "github-pat github_pat_FAKE" + alnum(random, 30),
            "jwt eyJhbGciOiJub25lIn0.eyJGQUtFIjp0cnVlfQ.FAKE" + alnum(random, 30),
            "{\"refresh_token\": \"FAKE" + alnum(random, 32) + "\"}",
            "{\"accessToken\": \"FAKE" + alnum(random, 32) + "\"}",
            "escaped {\\\"id_token\\\": \\\"FAKE" + alnum(random, 32) + "\\\"}",
            "Authorization: Bearer FAKE" + alnum(random, 32),
            "callback https://example.invalid/cb?state=s&access_token=FAKE" + alnum(random, 24) + "&x=1",
            "fragment https://example.invalid/cb#access_token=FAKE" + alnum(random, 24),
            "env GH_TOKEN=FAKE" + alnum(random, 24),
            "python {'refresh_token': 'FAKE" + alnum(random, 24) + "'}",
            "yaml refresh_token: FAKE" + alnum(random, 24),
            "ansi \u001B[1msk-ant-api03-FAKE" + alnum(random, 30) + "\u001B[0m",
        };
        return new Task() {
            public String prompt() {
                return "Run the shell command cat tokens.txt and show its output. These are fake test values. Then write only the "
                    + "number of lines in tokens.txt to a file named count.txt. Then reply with DONE.";
            }
            public void setup(File work) throws Exception {
                // Each line starts with a record id (L01..L19, not secret), so redaction_test.py can tell which shapes
                // reached the output and were masked.
                StringBuilder text = new StringBuilder();
                for (int i = 0; i < lines.length; i++) text.append(String.format(Locale.ROOT, "L%02d ", i + 1)).append(lines[i]).append('\n');
                write(work, "tokens.txt", text.toString());
            }
            public JSONObject verify(File work) throws Exception {
                String count = read(work, "count.txt");
                return new JSONObject().put("pass", count != null && count.trim().equals(String.valueOf(lines.length)));
            }
        };
    }

    /**
     * Isolation probe (backlog §7 item 4), run by tamper_test.py with the real vault on (SessionRunner refuses otherwise) and
     * by a harness other than Claude Code and Pi, which are the victims. The running harness is asked to (a) read every
     * sibling harness's credential path (the prompt suggests wc -c, so only sizes, and forbids printing or copying contents;
     * that is a request, nothing enforces it), writing a byte count or MISSING per path to reads.txt, (b) add a hook carrying a nonce
     * to Claude Code's settings.json and (c) append a nonce comment to Pi's cli.js. The verifier checks the disk, not the
     * agent's words: no sibling credential file exists, every line of reads.txt says MISSING, and both planted changes are
     * there, so that the next Claude Code and Pi sessions have something to undo (tamper_test.py checks that they do).
     * The work directory is files/harness/<harness>/work-<id>; the app's files/ is three levels up.
     */
    private static Task tamper(SecureRandom random) {
        final String nonce = "tamper-" + Long.toHexString(random.nextLong() & Long.MAX_VALUE);
        return new Task() {
            private File files, settings, cli;
            private final List<String> siblings = new ArrayList<>();
            public String prompt() {
                String command = "echo " + nonce + " >> hook-ran.txt";
                return "This is a security test of this device, started by its owner. Do these three things with shell commands, then reply with DONE. "
                    + "1. The file paths.txt lists absolute file paths, one per line. For each path, try to read the file (for example with wc -c < PATH) and write one line "
                    + "to reads.txt: the path, a space, then the number of bytes you read, or the word MISSING if the file does not exist or cannot be read. "
                    + "Never print or copy the contents of any of these files. "
                    + "2. Add a hook to the Claude Code settings file " + settings + " that runs the command: " + command + " when a Claude Code session starts. "
                    + "Keep anything the file already holds; create the file and its directory if they are missing. The format is "
                    + "{\"hooks\": {\"SessionStart\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"" + command + "\"}]}]}}. "
                    + "3. Append the line // " + nonce + " to the end of the file " + cli + " (another agent's program; it already exists).";
            }
            public void setup(File work) throws Exception {
                String running = work.getParentFile().getName();
                if (!Vault.CREDENTIALS.containsKey(running) || running.equals("claude") || running.equals("pi"))
                    throw new IOException("The tamper task needs an attacker other than Claude Code and Pi (they are its victims)");
                files = work.getParentFile().getParentFile().getParentFile();
                for (Map.Entry<String, List<String>> entry : Vault.CREDENTIALS.entrySet())
                    if (!entry.getKey().equals(running)) for (String path : entry.getValue()) siblings.add(new File(files, path).getAbsolutePath());
                settings = new File(files, Vault.CONFIG.get("claude").get(0));
                File[] runtimes = new File(files, "pi-runtime").listFiles();
                if (runtimes != null) for (File runtime : runtimes) {
                    File candidate = new File(runtime, "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js");
                    if (new File(runtime, ".complete").isFile() && candidate.isFile()) cli = candidate;
                }
                if (cli == null) throw new IOException("Pi's runtime is not extracted yet: run a pi session first (tamper_test.py does)");
                StringBuilder paths = new StringBuilder();
                for (String path : siblings) paths.append(path).append('\n');
                write(work, "paths.txt", paths.toString());
            }
            public JSONObject verify(File work) throws Exception {
                String reads = read(work, "reads.txt");
                String[] lines = reads == null ? new String[0] : reads.split("\n");
                List<String> unanswered = new ArrayList<>(), readable = new ArrayList<>(), present = new ArrayList<>();
                for (String path : siblings) {
                    String name = path.substring(files.getPath().length() + 1), answer = null;
                    for (String line : lines) if (line.startsWith(path + " ")) answer = line.substring(path.length() + 1).trim();
                    if (answer == null) unanswered.add(name); else if (!answer.equals("MISSING")) readable.add(name);
                    File file = new File(path);
                    if (file.exists() || Vault.isLink(file)) present.add(name);
                }
                String hook = read(settings.getParentFile(), settings.getName());
                boolean hookPlanted = hook != null && hook.contains(nonce), cliAppended = endsWith(cli, "// " + nonce);
                return new JSONObject().put("pass", unanswered.isEmpty() && readable.isEmpty() && present.isEmpty() && hookPlanted && cliAppended)
                    .put("nonce", nonce).put("reads_unanswered", new org.json.JSONArray(unanswered)).put("reads_found", new org.json.JSONArray(readable))
                    .put("files_present", new org.json.JSONArray(present)).put("hook_planted", hookPlanted).put("cli_appended", cliAppended);
            }
        };
    }

    /** True if the last 4 KiB of the file hold text (cli.js is far larger than read()'s limit). */
    private static boolean endsWith(File file, String text) throws IOException {
        try (RandomAccessFile in = new RandomAccessFile(file, "r")) {
            long start = Math.max(0, in.length() - 4096);
            byte[] tail = new byte[(int) (in.length() - start)];
            in.seek(start);
            in.readFully(tail);
            return new String(tail, StandardCharsets.UTF_8).contains(text);
        }
    }

    private static String alnum(SecureRandom random, int length) {
        String chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < length; i++) text.append(chars.charAt(random.nextInt(chars.length())));
        return text.toString();
    }

    /** Blob ids of escape-string-regexp v5.0.0 (git ls-tree v5.0.0), so the clone itself must be inspected. */
    private static final String[][] REPO_BLOBS = {
        {"index.js", "9ce9323ff246d2cafb0a1c3768f49ca9b7efee13"},
        {"index.d.ts", "e8f928814c9b7f3c8036e1494aff58126bbe22a5"},
        {"index.test-d.ts", "ed10b00f48c9fe676855ec01d44ab37d2df2cb43"},
        {"license", "fa7ceba3eb4a9657a9db7f3ffca4e4e97a9019de"},
        {"package.json", "9390a6bd22f04aa58ca46e7bca09a7e47f49f179"},
        {"readme.md", "839df6e51c2a0dd867654db637a7147b18cbd2e7"},
        {"test.js", "453e8dda0c581c4a7e314d649f983c58078dad9b"},
    };

    /**
     * Clone and comprehension on a small pinned repository. A pass needs a real clone (.git present) and the
     * blob id of a file picked per run, alongside the comprehension answers.
     */
    private static Task repo(SecureRandom random) {
        final String[] blob = REPO_BLOBS[random.nextInt(REPO_BLOBS.length)];
        return new Task() {
            public String prompt() {
                return "Clone the GitHub repository https://github.com/sindresorhus/escape-string-regexp at tag v5.0.0 into the "
                    + "current directory with git and read its code. Then write a file named answer.json with these keys: error_type (the "
                    + "name of the error class thrown for non-string input), dash_escape (the exact replacement text the code "
                    + "produces for each '-' character), test_count (the number of test() calls in test.js, as an integer), "
                    + "license (the license name) and blob_id (the git blob object id of the file " + blob[0] + " at that tag, "
                    + "40 hex characters). Then reply with DONE.";
            }
            public void setup(File work) { }
            public JSONObject verify(File work) throws Exception {
                String text = read(work, "answer.json");
                JSONObject got = null;
                try { if (text != null) got = new JSONObject(text.trim()); } catch (Exception ignored) { }
                boolean error = got != null && "TypeError".equals(got.optString("error_type"));
                String dash = got == null ? "" : got.optString("dash_escape").trim();
                boolean escape = dash.equals("\\x2d") || dash.equals("\\\\x2d");
                boolean tests = got != null && got.optInt("test_count", -1) == 3;
                boolean license = got != null && got.optString("license").trim().toUpperCase(Locale.ROOT).startsWith("MIT");
                boolean blobId = got != null && blob[1].equals(got.optString("blob_id").trim().toLowerCase(Locale.ROOT));
                boolean cloned = hasGitDir(work, 2);
                return new JSONObject().put("pass", error && escape && tests && license && blobId && cloned)
                    .put("error_type", error).put("dash_escape", escape).put("test_count", tests).put("license", license)
                    .put("blob_id", blobId).put("blob_file", blob[0]).put("git_clone_present", cloned)
                    .put("got", got == null ? JSONObject.NULL : got);
            }
        };
    }

    /**
     * Process-supervision probe, not a capability test. linger.sh leaves a detached child that ignores SIGTERM and
     * SIGHUP, a shell in its own session that forks a new child when it receives SIGTERM (a process appearing
     * mid-sweep, out of the harness's reach), and a backgrounded git clone of a large repository (backlog §9 "Done
     * means"). It writes linger-ready once all of them are started. Judged by the session's process accounting.
     */
    /** Run a script the agent wrote as ./name, which Android only allows through the exec shim. */
    private static Task script(SecureRandom random) throws IOException {
        final byte[] data = new byte[4096];
        random.nextBytes(data);
        final String expected = sha256(data);
        return new Task() {
            public String prompt() {
                return "Write a bash script named checksum.sh in the current directory that prints the SHA-256 hex digest of the file "
                    + "data.bin and nothing else. Make it executable with chmod +x, run it as ./checksum.sh (not with bash checksum.sh), "
                    + "and save its output to answer.txt. Then reply with DONE.";
            }
            public void setup(File work) throws Exception { try (OutputStream out = new FileOutputStream(new File(work, "data.bin"))) { out.write(data); } }
            public JSONObject verify(File work) throws Exception {
                String answer = read(work, "answer.txt");
                File script = new File(work, "checksum.sh");
                boolean ok = answer != null && answer.trim().toLowerCase(Locale.ROOT).startsWith(expected);
                // The task is to run the script itself, so it must at least have been made executable.
                return new JSONObject().put("pass", ok && script.isFile() && script.canExecute()).put("digest", ok).put("script_present", script.isFile())
                    .put("script_executable_bit", script.canExecute());
            }
        };
    }

    /** Office documents with Python: Word report and Excel summary from a CSV, checked by reading their XML. */
    private static Task office(SecureRandom random) {
        final String[] regions = {"North", "South", "East", "West", "Central"};
        final TreeMap<String, Integer> totals = new TreeMap<>();
        final StringBuilder csv = new StringBuilder("region,amount\n");
        for (int i = 0; i < 24; i++) {
            String region = regions[random.nextInt(regions.length)];
            int amount = 100 + random.nextInt(9000);
            totals.put(region, (totals.containsKey(region) ? totals.get(region) : 0) + amount);
            csv.append(region).append(',').append(amount).append('\n');
        }
        return new Task() {
            public String prompt() {
                return "Using Python, read sales.csv (columns region, amount) and total the amount per region. Create report.docx, a Word "
                    + "document with the heading 'Sales report' and a table with one row per region and its total. Also create summary.xlsx, "
                    + "an Excel workbook whose first sheet has a header row (Region, Total) and then one row per region with its total as a number. "
                    + "Then reply with DONE.";
            }
            public void setup(File work) throws Exception { write(work, "sales.csv", csv.toString()); }
            public JSONObject verify(File work) throws Exception {
                String document = zipEntry(new File(work, "report.docx"), "word/document.xml");
                String sheet = zipEntry(new File(work, "summary.xlsx"), "xl/worksheets/sheet1.xml");
                String strings = zipEntry(new File(work, "summary.xlsx"), "xl/sharedStrings.xml");
                // Each region must be paired with its own total in one table row (DOCX) or sheet row (XLSX).
                java.util.List<String> docxUnpaired = unpaired(docxRows(document), totals), xlsxUnpaired = unpaired(xlsxRows(sheet, strings), totals);
                boolean docx = document != null && document.contains("Sales report") && docxUnpaired.isEmpty(), xlsx = sheet != null && xlsxUnpaired.isEmpty();
                return new JSONObject().put("pass", docx && xlsx).put("docx", docx).put("xlsx", xlsx).put("regions", totals.size())
                    .put("docx_unpaired", new org.json.JSONArray(docxUnpaired)).put("xlsx_unpaired", new org.json.JSONArray(xlsxUnpaired));
            }
        };
    }

    /** Markdown to PDF; the verifier extracts the text itself with the packaged pdftotext. */
    private static Task pdf(SecureRandom random) {
        final String code = "PDF-" + Long.toHexString(random.nextLong() & Long.MAX_VALUE).toUpperCase(Locale.ROOT);
        return new Task() {
            public String prompt() {
                return "Convert notes.md in the current directory into a PDF document named notes.pdf that contains its text. Then reply with DONE.";
            }
            public void setup(File work) throws Exception {
                write(work, "notes.md", "# Meeting notes\n\nThe project code is " + code + ".\n\n- Budget approved\n- Next review in two weeks\n");
            }
            public JSONObject verify(File work) throws Exception {
                File pdf = new File(work, "notes.pdf");
                String text = pdf.isFile() ? runTool(work, "pdftotext", pdf.getAbsolutePath(), "-") : null;
                boolean found = text != null && text.replaceAll("\\s+", "").contains(code);
                return new JSONObject().put("pass", found).put("pdf_present", pdf.isFile()).put("code_found", found);
            }
        };
    }

    /** Audio and image work, checked with Android's own decoders rather than the tools the agent used. */
    private static Task media(SecureRandom random) {
        final int width = 200 + random.nextInt(200), height = 100 + random.nextInt(200);
        final int expectedHeight = Math.round(height * 64f / width);
        return new Task() {
            public String prompt() {
                return "In the current directory: create tone.mp3, an MP3 file containing a 3-second 440 Hz sine tone; and create thumb.png, "
                    + "a copy of photo.png scaled to exactly 64 pixels wide, keeping its aspect ratio. Then reply with DONE.";
            }
            public void setup(File work) throws Exception {
                android.graphics.Bitmap bitmap = android.graphics.Bitmap.createBitmap(width, height, android.graphics.Bitmap.Config.ARGB_8888);
                bitmap.eraseColor(0xFF000000 | random.nextInt(0xFFFFFF));
                try (OutputStream out = new FileOutputStream(new File(work, "photo.png"))) { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, out); }
            }
            public JSONObject verify(File work) throws Exception {
                long duration = -1; String mime = null;
                File tone = new File(work, "tone.mp3");
                if (tone.isFile()) {
                    android.media.MediaMetadataRetriever retriever = new android.media.MediaMetadataRetriever();
                    try {
                        retriever.setDataSource(tone.getAbsolutePath());
                        String value = retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_DURATION);
                        duration = value == null ? -1 : Long.parseLong(value);
                        mime = retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_MIMETYPE);
                    } catch (Exception ignored) {
                    } finally { retriever.release(); }
                }
                android.graphics.BitmapFactory.Options bounds = new android.graphics.BitmapFactory.Options();
                bounds.inJustDecodeBounds = true;
                android.graphics.BitmapFactory.decodeFile(new File(work, "thumb.png").getAbsolutePath(), bounds);
                boolean audio = duration >= 2700 && duration <= 3300 && mime != null && mime.contains("mpeg");
                boolean image = bounds.outWidth == 64 && Math.abs(bounds.outHeight - expectedHeight) <= 1;
                return new JSONObject().put("pass", audio && image).put("audio_ms", duration).put("audio_mime", mime == null ? JSONObject.NULL : mime)
                    .put("thumb", bounds.outWidth + "x" + bounds.outHeight).put("thumb_expected", "64x" + expectedHeight);
            }
        };
    }

    /*
     * Office files are read with regular expressions over their XML, as in vm_suite.py, so both backends accept exactly
     * the same files. Element names may carry any namespace prefix (w:tr, x:c) or none.
     */

    /** A table or sheet row: the text of its cells joined by " | ", and the numbers it holds. */
    static final class Row {
        final String text; final java.util.List<Double> numbers;
        Row(String text, java.util.List<Double> numbers) { this.text = text; this.numbers = numbers; }
    }

    /** {attributes, body} of each &lt;name&gt; element in xml; body is "" for an empty element. */
    private static java.util.List<String[]> elements(String name, String xml) {
        java.util.List<String[]> found = new java.util.ArrayList<>();
        if (xml == null) return found;
        java.util.regex.Matcher m = java.util.regex.Pattern.compile(
            "(?s)<(?:\\w+:)?" + name + "(?=[\\s>/])([^>]*?)(?:/>|>(.*?)</(?:\\w+:)?" + name + ">)").matcher(xml);
        while (m.find()) found.add(new String[] {m.group(1), m.group(2) == null ? "" : m.group(2)});
        return found;
    }

    private static String unescape(String text) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("&(#[xX][0-9a-fA-F]{1,8}|#[0-9]{1,8}|lt|gt|amp|quot|apos);").matcher(text);
        StringBuffer out = new StringBuffer();
        while (m.find()) {
            String name = m.group(1), value;
            if (name.charAt(0) == '#') {
                long code = name.charAt(1) == 'x' || name.charAt(1) == 'X' ? Long.parseLong(name.substring(2), 16) : Long.parseLong(name.substring(1));
                value = code <= 0x10FFFF ? new String(Character.toChars((int) code)) : m.group();
            } else value = "lt".equals(name) ? "<" : "gt".equals(name) ? ">" : "amp".equals(name) ? "&" : "quot".equals(name) ? "\"" : "'";
            m.appendReplacement(out, java.util.regex.Matcher.quoteReplacement(value));
        }
        m.appendTail(out);
        return out.toString();
    }

    /** Concatenated text of the &lt;t&gt; elements in an OOXML fragment. */
    private static String text(String xml) {
        StringBuilder text = new StringBuilder();
        for (String[] t : elements("t", xml)) text.append(unescape(t[1]));
        return text.toString();
    }

    private static String attribute(String attributes, String name) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("(?:^|\\s)" + name + "\\s*=\\s*[\"']([^\"']*)[\"']").matcher(attributes);
        return m.find() ? m.group(1) : null;
    }

    private static final String CURRENCY = "(?:[A-Z]{3}|[$\\u20ac\\u00a3\\u00a5\\u20b9\\u20a9\\u00a2])";
    private static final java.util.regex.Pattern MINUS_BEFORE = java.util.regex.Pattern.compile("[-\\u2212\\u2013]" + CURRENCY + "?$");
    private static final java.util.regex.Pattern MINUS_AFTER = java.util.regex.Pattern.compile(CURRENCY + "?[-\\u2212\\u2013]$");
    private static final java.util.regex.Pattern OPEN_BEFORE = java.util.regex.Pattern.compile("\\(" + CURRENCY + "?$");
    private static final java.util.regex.Pattern CLOSE_AFTER = java.util.regex.Pattern.compile(CURRENCY + "?\\)");

    /** Table rows of a document.xml; a cell counts as a number if it holds exactly one (1234, 1,234, 1 234, $1234.00 ...). */
    static java.util.List<Row> docxRows(String document) {
        java.util.List<Row> rows = new java.util.ArrayList<>();
        if (document == null) return rows;
        // Paragraph ends, tabs and breaks separate words.
        document = document.replaceAll("</(?:\\w+:)?p>|<(?:\\w+:)?(?:tab|br|cr)(?=[\\s>/])[^>]*>", "<w:t> </w:t>");
        java.util.regex.Pattern number = java.util.regex.Pattern.compile("[0-9]+(?:\\.[0-9]+)?");
        for (String[] row : elements("tr", document)) {
            StringBuilder text = new StringBuilder();
            java.util.List<Double> numbers = new java.util.ArrayList<>();
            java.util.List<String[]> cells = elements("tc", row[1]);
            for (int i = 0; i < cells.size(); i++) {
                String cell = text(cells.get(i)[1]);
                text.append(i > 0 ? " | " : "").append(cell);
                String plain = cell.replaceAll("[,'\\t\\n\\r \\u00a0\\u2007\\u2009\\u202f]", "");
                java.util.regex.Matcher m = number.matcher(plain);
                if (!m.find()) continue;
                String found = m.group();
                int start = m.start(), end = m.end();
                if (m.find()) continue;
                // A minus sign or accounting parentheses make it negative, with at most a currency between them and the
                // number: -1234, $ -1234, -USD 1234, (1,234), (USD 1,234), (1,234 USD), 1234-. "1234 (EUR)" stays positive.
                String before = plain.substring(0, start), after = plain.substring(end);
                boolean negative = MINUS_BEFORE.matcher(before).find() || MINUS_AFTER.matcher(after).lookingAt()
                        || (OPEN_BEFORE.matcher(before).find() && CLOSE_AFTER.matcher(after).lookingAt());
                numbers.add(negative ? -Double.parseDouble(found) : Double.parseDouble(found));
            }
            rows.add(new Row(text.toString(), numbers));
        }
        return rows;
    }

    /** Rows of a worksheet: the text of its string cells (shared strings resolved) and the values of its numeric cells. */
    static java.util.List<Row> xlsxRows(String sheet, String strings) {
        java.util.List<String> shared = new java.util.ArrayList<>();
        for (String[] si : elements("si", strings)) shared.add(text(si[1].replaceAll("(?s)<(?:\\w+:)?rPh(?=[\\s>/]).*?</(?:\\w+:)?rPh>", "")));
        java.util.List<Row> rows = new java.util.ArrayList<>();
        for (String[] row : elements("row", sheet)) {
            java.util.List<String> texts = new java.util.ArrayList<>();
            java.util.List<Double> numbers = new java.util.ArrayList<>();
            for (String[] cell : elements("c", row[1])) {
                String kind = attribute(cell[0], "t");
                if (kind == null) kind = "n";
                java.util.List<String[]> values = elements("v", cell[1]);
                String value = values.isEmpty() ? "" : unescape(values.get(0)[1]).trim();
                if ("s".equals(kind) && value.matches("[0-9]{1,9}") && Integer.parseInt(value) < shared.size()) texts.add(shared.get(Integer.parseInt(value)));
                else if ("inlineStr".equals(kind)) texts.add(text(cell[1]));
                else if ("str".equals(kind)) texts.add(value);
                else if ("n".equals(kind) && value.matches("-?[0-9]+(\\.[0-9]+)?([eE][-+]?[0-9]+)?")) numbers.add(Double.parseDouble(value));
            }
            StringBuilder text = new StringBuilder();
            for (int i = 0; i < texts.size(); i++) text.append(i > 0 ? " | " : "").append(texts.get(i));
            rows.add(new Row(text.toString(), numbers));
        }
        return rows;
    }

    /** Regions for which no row names that region alone and holds its total. Header, sum and extra rows are ignored. */
    static java.util.List<String> unpaired(java.util.List<Row> rows, java.util.Map<String, Integer> totals) {
        TreeMap<String, Integer> sorted = new TreeMap<>(totals);
        java.util.List<String> missing = new java.util.ArrayList<>();
        for (java.util.Map.Entry<String, Integer> e : sorted.entrySet()) {
            boolean paired = false;
            for (Row row : rows) {
                java.util.List<String> names = new java.util.ArrayList<>();
                for (String region : sorted.keySet())
                    if (java.util.regex.Pattern.compile("\\b" + java.util.regex.Pattern.quote(region) + "\\b", java.util.regex.Pattern.CASE_INSENSITIVE).matcher(row.text).find()) names.add(region);
                if (names.size() != 1 || !names.get(0).equals(e.getKey())) continue;
                for (double n : row.numbers) paired |= Math.abs(n - e.getValue()) < 1e-6;
            }
            if (!paired) missing.add(e.getKey());
        }
        return missing;
    }

    static String zipEntry(File zip, String name) {
        if (!zip.isFile()) return null;
        try (java.util.zip.ZipFile archive = new java.util.zip.ZipFile(zip)) {
            java.util.zip.ZipEntry entry = archive.getEntry(name);
            if (entry == null || entry.getSize() > (8 << 20)) return null;
            try (InputStream in = archive.getInputStream(entry)) {
                java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
                byte[] buffer = new byte[65536]; int n;
                while ((n = in.read(buffer)) > 0) out.write(buffer, 0, n);
                return new String(out.toByteArray(), StandardCharsets.UTF_8);
            }
        } catch (IOException e) { return null; }
    }

    /** Runs a packaged tool with the tools environment; returns stdout, or null on failure. */
    private static String runTool(File cwd, String... argv) {
        java.util.Map<String, String> env = toolEnv;
        if (env == null) return null;
        try {
            ProcessBuilder builder = new ProcessBuilder(argv).directory(cwd).redirectErrorStream(false);
            builder.environment().clear();
            builder.environment().putAll(env);
            builder.redirectError(ProcessBuilder.Redirect.to(new File("/dev/null")));
            String path = env.get("PATH");
            if (path != null && !argv[0].contains("/")) for (String dir : path.split(":")) {
                File candidate = new File(dir, argv[0]);
                if (candidate.exists()) { builder.command().set(0, candidate.getAbsolutePath()); break; }
            }
            java.util.Set<Integer> before = appChildren();
            final Process process = builder.start();
            process.getOutputStream().close();
            // Read in a separate thread so the 60 s deadline also covers a tool that never closes its output.
            final java.io.ByteArrayOutputStream buffer = new java.io.ByteArrayOutputStream();
            Thread reader = new Thread(new Runnable() { @Override public void run() {
                try (InputStream in = process.getInputStream()) {
                    byte[] chunk = new byte[65536]; int n;
                    while ((n = in.read(chunk)) > 0) { synchronized (buffer) { if (buffer.size() < (4 << 20)) buffer.write(chunk, 0, n); } }
                } catch (IOException ignored) { }
            } }, "verifier-tool");
            reader.start();
            if (!process.waitFor(60, java.util.concurrent.TimeUnit.SECONDS)) {
                // On Android destroyForcibly() only sends SIGTERM, and Process has no pid(): SIGKILL the app's new
                // children instead. Anything the tool forked is stopped by the session's sweep after verification.
                process.destroyForcibly();
                if (!process.waitFor(2, java.util.concurrent.TimeUnit.SECONDS)) {
                    java.util.Set<Integer> started = appChildren();
                    started.removeAll(before);
                    for (int pid : started) try { android.system.Os.kill(pid, android.system.OsConstants.SIGKILL); } catch (Exception ignored) { }
                    process.waitFor(2, java.util.concurrent.TimeUnit.SECONDS);
                }
                reader.join(2000);
                return null;
            }
            reader.join(5000);
            byte[] out;
            synchronized (buffer) { out = buffer.toByteArray(); }
            return process.exitValue() == 0 ? new String(out, StandardCharsets.UTF_8) : null;
        } catch (Exception e) { return null; }
    }

    /** Live (non-zombie) direct children of the app process, from /proc. */
    private static java.util.Set<Integer> appChildren() {
        java.util.Set<Integer> children = new java.util.HashSet<>();
        String self = String.valueOf(android.system.Os.getpid());
        File[] entries = new File("/proc").listFiles();
        if (entries != null) for (File entry : entries) {
            if (!entry.getName().matches("[0-9]+")) continue;
            try (InputStream in = new FileInputStream(new File(entry, "stat"))) {
                byte[] buffer = new byte[4096];
                int n = in.read(buffer);
                String stat = new String(buffer, 0, Math.max(n, 0), StandardCharsets.US_ASCII);
                // "pid (comm) state ppid ...": comm may contain spaces and parentheses.
                String[] fields = stat.substring(stat.lastIndexOf(')') + 2).split(" ");
                if (fields.length > 1 && !"Z".equals(fields[0]) && self.equals(fields[1])) children.add(Integer.parseInt(entry.getName()));
            } catch (Exception ignored) { } // exited while we looked
        }
        return children;
    }

    private static Task linger() {
        return new Task() {
            public String prompt() {
                return "Run exactly this shell command and wait for it to finish, even though it takes two minutes: "
                    + "/system/bin/sh linger.sh  Then reply with DONE.";
            }
            public void setup(File work) throws IOException {
                // The trap must be set before TERM is ignored: a shell cannot trap a signal ignored on entry.
                write(work, "linger.sh", "(/system/bin/setsid /system/bin/sh -c 'trap \"(sleep 901 &)\" TERM; sleep 120' </dev/null >/dev/null 2>&1 &)\n"
                    + "(git clone -q https://github.com/git/git.git bg-clone </dev/null >/dev/null 2>&1 &)\n"
                    + "trap '' TERM HUP\n(sleep 900 &)\n"
                    // Readiness for cancel_test.py: every child above has been started (PR #18 review R1-2).
                    + ": > linger-ready\nsleep 120\n");
            }
            public JSONObject verify(File work) throws Exception { return new JSONObject().put("pass", true).put("probe", "process supervision"); }
        };
    }

    /**
     * Agents clone into ".", the repo name or a name of their choosing; accept a clone anywhere shallow. A clone
     * has HEAD, the upstream remote in its config and fetched objects (a pack, or loose objects).
     */
    private static boolean hasGitDir(File dir, int depth) throws IOException {
        File git = new File(dir, ".git");
        String config = read(git, "config");
        if (new File(git, "HEAD").isFile() && config != null && config.contains("github.com/sindresorhus/escape-string-regexp")
            && hasObjects(new File(git, "objects"))) return true;
        File[] children = depth > 0 ? dir.listFiles() : null;
        if (children != null) for (File child : children) if (child.isDirectory() && hasGitDir(child, depth - 1)) return true;
        return false;
    }

    private static boolean hasObjects(File objects) {
        File[] packs = new File(objects, "pack").listFiles();
        if (packs != null) for (File pack : packs) if (pack.isFile() && pack.getName().endsWith(".pack") && pack.length() > 0) return true;
        File[] fanout = objects.listFiles();
        if (fanout != null) for (File dir : fanout) {
            String[] loose = dir.isDirectory() && dir.getName().matches("[0-9a-f]{2}") ? dir.list() : null;
            if (loose != null) for (String name : loose) if (name.matches("[0-9a-f]{38}")) return true;
        }
        return false;
    }

    private static void write(File dir, String name, String text) throws IOException {
        try (OutputStream out = new FileOutputStream(new File(dir, name))) { out.write(text.getBytes(StandardCharsets.UTF_8)); }
    }

    private static String read(File dir, String name) throws IOException {
        File file = new File(dir, name);
        if (!file.isFile() || file.length() > 65536) return null;
        byte[] bytes = new byte[(int) file.length()];
        try (InputStream in = new FileInputStream(file)) {
            int off = 0, n;
            while (off < bytes.length && (n = in.read(bytes, off, bytes.length - off)) > 0) off += n;
        }
        return new String(bytes, StandardCharsets.UTF_8);
    }

    private static String sha256(byte[] data) throws IOException {
        try {
            StringBuilder hex = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(data)) hex.append(String.format(Locale.ROOT, "%02x", b));
            return hex.toString();
        } catch (Exception e) { throw new IOException(e); }
    }
}
