package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * The cases and the fake device shared by two programs that must agree: tests/capture_launch_golden.py runs them through the
 * ORIGINAL launch code of SessionRunner.run (cut out of git history), tests/HarnessLaunchCheck.java through HarnessLaunch. Both
 * print one JSON line per case (RESULT below); the first run's lines are tests/fixtures/launch-golden.jsonl, so HarnessLaunch is
 * proved to build the same argv, the same environment and the same side effects in the same order for every harness and action.
 * This class has no dependency on either implementation. Not shipped.
 */
final class LaunchCases {
    private LaunchCases() { }

    static final String SESSION = "20261101T120000Z-test-run";
    static final String OMP_VERSION = "18.14.2";
    static final String DNS = "192.0.2.53,2001:db8::53";
    static final String[] HARNESSES = {"codex", "pi", "omp", "claude", "agy", "test-shell"};
    static final String[] ACTIONS = {"login", "status", "logout", "run"};

    static final class Case {
        final String harness, action, provider, model, prompt, mode;
        final boolean fullTools, job, noDns;
        final long timeoutMillis;

        Case(String harness, String action, String provider, String model, String mode, long timeoutMillis, boolean noDns) {
            this.harness = harness; this.action = action; this.provider = provider; this.model = model; this.mode = mode;
            this.timeoutMillis = timeoutMillis; this.noDns = noDns;
            job = mode.equals("job");
            fullTools = mode.equals("task-full") || job; // a job is not the smoke task: SessionRunner's fullTools is taskName != "smoke"
            prompt = job ? "do the job; keep it short" : "TASK PROMPT";
        }

        String name() {
            return harness + " " + action + " provider=" + provider + " model=" + model + " " + mode + " timeout=" + timeoutMillis + (noDns ? " no-dns" : "");
        }
    }

    /** Every harness and action, with and without a provider and a model, as a job, a smoke task and a full task. */
    static List<Case> cases() {
        List<Case> out = new ArrayList<>();
        for (String harness : HARNESSES) for (String action : ACTIONS) for (String provider : new String[] {null, "openai"})
            for (String model : new String[] {null, "m-1"}) for (String mode : new String[] {"job", "task-smoke", "task-full"})
                for (long timeout : new long[] {600_000, 45_000}) out.add(new Case(harness, action, provider, model, mode, timeout, false));
        // The musl loader refuses to start without a DNS server (omp and claude only).
        out.add(new Case("omp", "status", null, null, "job", 600_000, true));
        out.add(new Case("claude", "run", null, "m-1", "job", 600_000, true));
        // Mistral Vibe's cases come last, after the 578 of the other harnesses: they run through the recipe as the Vibe branch wrote it
        // in SessionRunner.run (capture_launch_golden.py VIBE_ORIGINAL). Its sign-in, status and logout run the same Python loader.
        for (String action : ACTIONS) for (String provider : new String[] {null, "openai"})
            for (String model : new String[] {null, "m-1"}) for (String mode : new String[] {"job", "task-smoke", "task-full"})
                for (long timeout : new long[] {600_000, 45_000}) out.add(new Case("vibe", action, provider, model, mode, timeout, false));
        // Vibe refuses to start without a DNS server too (its shim resolves names itself).
        out.add(new Case("vibe", "status", null, null, "job", 600_000, true));
        out.add(new Case("vibe", "run", null, "m-1", "job", 600_000, true));
        return out;
    }

    /** What the launch code may ask of the device, recorded in call order. Paths under the files directory print as <FILES>. */
    static final class Fake {
        final File root;
        final List<String> log = new ArrayList<>();
        /** Every file written, by shown path: the bytes of the last write (the log holds only their count). */
        final Map<String, byte[]> written = new LinkedHashMap<>();
        final Case current;

        Fake(File root, Case current) { this.root = root; this.current = current; }

        File filesDir() { return new File(root, "files"); }
        File nativeDir() { return new File("/fake/native"); }
        File nativeFile(String name) { return new File(nativeDir(), name); }

        File directory(File dir) throws IOException { log.add("directory " + show(dir)); return dir; }
        void symlink(File target, File link) { log.add("symlink " + show(link) + " -> " + show(target)); }
        void deleteTree(File file) { log.add("deleteTree " + show(file)); }
        void write(File file, byte[] bytes) { written.put(show(file), bytes.clone()); log.add("write " + show(file) + " " + bytes.length + " bytes"); }
        void prepareLdPath(String harness) { log.add("prepareLdPath " + harness); }
        File preparePiRuntime() { log.add("preparePiRuntime"); return new File(filesDir(), "pi-runtime/" + "0".repeat(64)); }
        File prepareAcpRuntime() { log.add("prepareAcpRuntime"); return new File(filesDir(), "acp-runtime/" + "1".repeat(64)); }
        File prepareVibeRuntime() { log.add("prepareVibeRuntime"); return new File(filesDir(), "vibe-runtime/" + "2".repeat(64)); }
        byte[] readAsset(String name) { log.add("readAsset " + name); return ("asset " + name).getBytes(java.nio.charset.StandardCharsets.UTF_8); }
        /** A launcher script: the whole text goes into the log, so the golden holds it byte for byte. */
        void writeScript(File file, byte[] bytes) { log.add("script " + show(file) + " (mode 0700)\n" + show(new String(bytes, java.nio.charset.StandardCharsets.UTF_8))); }
        String ompVersion() { log.add("ompVersion"); return OMP_VERSION; }
        String dns() { log.add("dns"); return current.noDns ? "" : DNS; }
        File toolsBin() { return new File(filesDir(), "usr/bin"); }

        /** The tool environment the packaged toolset gives (HarnessEnv.toolEnv), reduced to a few variables of the same kind. */
        Map<String, String> toolEnv(File home, File tmp) {
            log.add("toolEnv " + show(home) + " " + show(tmp));
            Map<String, String> env = new LinkedHashMap<>();
            env.put("PATH", toolsBin().getAbsolutePath() + ":/system/bin"); env.put("HOME", home.getAbsolutePath());
            env.put("TMPDIR", tmp.getAbsolutePath()); env.put("LANG", "C.UTF-8");
            env.put("LD_LIBRARY_PATH", new File(filesDir(), "ldpath").getAbsolutePath() + ":" + nativeDir().getAbsolutePath());
            env.put("LD_PRELOAD", nativeFile("libexec_compat.so").getAbsolutePath());
            env.put("EXEC_COMPAT_PREFIX", new File(filesDir(), "usr").getAbsolutePath());
            return env;
        }

        String show(File file) { return show(file.getPath()); }
        String show(String text) { return text.replace(filesDir().getPath(), "<FILES>"); }
    }

    /** The state a case starts from: one stale OMP native directory, which the recipe must delete. */
    static Fake fake(File root, Case current) throws IOException {
        Files.createDirectories(new File(root, "files/omp-natives/17.0.0").toPath());
        return new Fake(root, current);
    }

    /** The result line of one case. error is "ExceptionClass: message" or null. */
    static String result(Case c, Fake fake, List<String> argv, Map<String, String> env, File cwd, boolean pty, Map<String, String> toolsEnv, String error) {
        StringBuilder out = new StringBuilder("{\"case\":").append(quote(c.name()));
        out.append(",\"error\":").append(error == null ? "null" : quote(fake.show(error)));
        out.append(",\"argv\":").append(list(argv, fake));
        out.append(",\"env\":").append(map(env, fake, false));
        out.append(",\"cwd\":").append(cwd == null ? "null" : quote(fake.show(cwd)));
        out.append(",\"pty\":").append(pty);
        out.append(",\"tools_env\":").append(toolsEnv == null ? "null" : map(toolsEnv, fake, true));
        out.append(",\"log\":").append(list(fake.log, fake));
        return out.append('}').toString();
    }

    private static String list(List<String> items, Fake fake) {
        StringBuilder out = new StringBuilder("[");
        for (int i = 0; items != null && i < items.size(); i++) out.append(i > 0 ? "," : "").append(items.get(i) == null ? "null" : quote(fake.show(items.get(i))));
        return out.append(']').toString();
    }

    private static String map(Map<String, String> items, Fake fake, boolean sorted) {
        if (items == null) return "null";
        Map<String, String> ordered = sorted ? new TreeMap<>(items) : items;
        StringBuilder out = new StringBuilder("{");
        boolean first = true;
        for (Map.Entry<String, String> entry : ordered.entrySet()) {
            if (!first) out.append(',');
            first = false;
            out.append(quote(entry.getKey())).append(':').append(entry.getValue() == null ? "null" : quote(fake.show(entry.getValue())));
        }
        return out.append('}').toString();
    }

    static String quote(String text) {
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c < 0x20) out.append(String.format("\\u%04x", (int) c));
            else out.append(c);
        }
        return out.append('"').toString();
    }

    /** The error of a case in the golden's wording. */
    static String error(Throwable error) { return error.getClass().getSimpleName() + ": " + error.getMessage(); }
}
