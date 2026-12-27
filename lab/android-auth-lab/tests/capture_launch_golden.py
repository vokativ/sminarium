#!/usr/bin/env python3
"""Reproduces tests/fixtures/launch-golden.jsonl from the ORIGINAL launch code.

The original is the recipe in SessionRunner.run (environment, argv, ptyrun wrapping, the musl loader command) as it was in git
revision ORIGINAL below, before it moved into HarnessLaunch. This script cuts those lines out of that revision's source
mechanically, wraps them in a class (OriginalRecipe) and runs them against the fake device of tests/LaunchCases.java. The only
edits to the cut text are the substitutions listed in SUBSTITUTIONS: every one replaces a read of an Android object (the
packaged OMP version, the DNS servers, the toolset, the task fixture) with a call to the fake. Everything else (every string,
every branch, the order of the calls) runs as it was written.

    python3 lab/android-auth-lab/tests/capture_launch_golden.py            # prints the lines
    python3 lab/android-auth-lab/tests/capture_launch_golden.py --write    # rewrites the golden file

tests/test_launch_recipe.py compares HarnessLaunch with the golden file, and also re-runs this capture and compares again, so
the golden cannot drift from the original. Needs JDK 17 and git.

Mistral Vibe's lines come from a second original, the recipe as the feat/mistral-vibe branch wrote it inside SessionRunner.run
(VIBE_ORIGINAL: its Vibe branch, glibcCommand, writeVibeConfig and the DNS read, cut out the same way; its prepareVibeRuntime, which
unpacks a ZIP and makes links, is the fake device's). The cases of the other harnesses run only through ORIGINAL and Vibe's only
through VIBE_ORIGINAL, so the first 578 lines are exactly what they were before Vibe was merged.
"""
import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
ORIGINAL = "71545f3"  # docs: ACP sessions contract; SessionRunner.java is unchanged since the PR #84 merge
SOURCE_PATH = "lab/android-auth-lab/src/SessionRunner.java"
GOLDEN = HERE / "fixtures" / "launch-golden.jsonl"

START = "            // Harness libraries' soname links first; the toolset's links (newer OpenSSL, sqlite, libc++) then win."
END = '            if (preload != null) env.put("PHONEAGENT_LD_PRELOAD", preload);'
MUSL_START = "    private List<String> muslCommand(String executable, Map<String, String> env) throws Exception {"
MUSL_END = "    private File preparePiRuntime() throws Exception {"
VIBE_ORIGINAL = "bb02334"  # the tip of feat/mistral-vibe before it was merged: SessionRunner.run with the Vibe recipe inside
VIBE_GLIBC_START = "    /** Where prepareVibeRuntime() unpacked Vibe's runtime for this session. */"
VIBE_GLIBC_END = "    /**\n     * Unpacks libvibe_runtime.so"
VIBE_CONFIG_START = "    /** The harness's own config: no telemetry, no update check (updates come with the app), and the model of this run. */"
# What the Vibe revision's cut text calls and the fake device answers: the assets, the (never taken) read of an existing config, and
# prepareVibeRuntime (the unpack and the links), which sets the field the cut glibcCommand reads.
VIBE_EXTRA = """
    byte[] readAsset(String name) throws IOException { return fake.readAsset(name); }
    byte[] readLimited(File file, int limit) throws IOException { throw new IOException("the fake device holds no file: " + file); }
    File prepareVibeRuntime() throws Exception { vibeRoot = fake.prepareVibeRuntime(); return vibeRoot; }
"""

# (original text, replacement): each must occur exactly once in the cut text.
SUBSTITUTIONS = [
    ('''            if ("run".equals(action) && jobPrompt != null) prompt = jobPrompt;
            else if ("run".equals(action)) {
                work = directory(new File(home, "work-" + id));
                task = Tasks.create(taskName);
                task.setup(work);
                prompt = task.prompt();
            }
''', '''            if ("run".equals(action) && jobPrompt != null) prompt = jobPrompt;
            else if ("run".equals(action)) {
                work = directory(new File(home, "work-" + id));
                prompt = "TASK PROMPT"; // Tasks.create(taskName).setup(work) and task.prompt(): a task fixture, not launch code
            }
'''),
    ("            Tasks.toolEnv = new HashMap<>(env);\n", "            toolEnvSnapshot = new HashMap<>(env);\n"),
    ('''                String ompVersion = new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8))
                    .getJSONObject("harnesses").getJSONObject("omp").getString("version");
''', '''                String ompVersion = fake.ompVersion(); // the packaged OMP version, from build-provenance.json
'''),
]
MUSL_SUBSTITUTIONS = [
    ('''        android.net.ConnectivityManager cm = (android.net.ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        android.net.LinkProperties link = cm.getLinkProperties(cm.getActiveNetwork());
        StringBuilder dns = new StringBuilder();
        if (link != null) for (java.net.InetAddress server : link.getDnsServers()) {
            if (dns.length() > 0) dns.append(',');
            dns.append(server.getHostAddress().replaceAll("%.*$", ""));
        }
''', '''        StringBuilder dns = new StringBuilder(fake.dns()); // the active network's DNS servers, comma separated
'''),
]

TEMPLATE = '''package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** GENERATED by capture_launch_golden.py from %(revision)s:%(path)s. Not shipped. */
final class OriginalRecipe {
    static final class ProcessSupervisor { static final String MARKER = "PHONEAGENT_SESSION"; }
    static final class JobServer { static final String TEST_HARNESS = "test-shell"; } // the constant the cut text names

    static final class Store {
        final List<String> puts = new ArrayList<>();
        Store put(String key, Object value) { puts.add(key + "=" + value); return this; }
    }

    final LaunchCases.Fake fake;
    final String id = LaunchCases.SESSION, action, harness, provider, model, taskName, jobPrompt;
    final long timeoutMillis;
    final Store store = new Store();
    File work;
    HashMap<String, String> toolEnvSnapshot;
    List<String> resultArgv;
    Map<String, String> resultEnv;
    File resultCwd;
    boolean resultPty;

    OriginalRecipe(LaunchCases.Fake fake, LaunchCases.Case c) {
        this.fake = fake; this.action = c.action; this.harness = c.harness; this.provider = c.provider; this.model = c.model;
        this.taskName = c.job ? "job" : c.mode.equals("task-full") ? "files" : "smoke"; // any name but smoke is a full tool set
        this.jobPrompt = c.job ? c.prompt : null; this.timeoutMillis = c.timeoutMillis;
    }

    File getFilesDir() { return fake.filesDir(); }
    File directory(File dir) throws IOException { return fake.directory(dir); }
    void symlink(File target, File link) throws Exception { fake.symlink(target, link); }
    void deleteTree(File file) { fake.deleteTree(file); }
    void write(File file, byte[] bytes) throws IOException { fake.write(file, bytes); }
    File nativeFile(String name) { return fake.nativeFile(name); }
    void prepareLdPath() throws Exception { fake.prepareLdPath(harness); }
    File preparePiRuntime() throws Exception { return fake.preparePiRuntime(); }

    static final class HarnessEnv {
        final File bin;
        final LaunchCases.Fake fake;
        HarnessEnv(LaunchCases.Fake fake) { this.fake = fake; this.bin = fake.toolsBin(); }
        static HarnessEnv prepare(OriginalRecipe self, String map, String tree) { return new HarnessEnv(self.fake); }
        Map<String, String> toolEnv(File home, File tmp) { return fake.toolEnv(home, tmp); }
    }

    void recipe() throws Exception {
        String terminal = "failed";
        {
%(recipe)s
        resultArgv = argv; resultEnv = env; resultCwd = cwd; resultPty = pty;
        }
    }

%(musl)s
%(extra)s
}
'''

DRIVER = '''package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.file.Files;
import java.util.List;

/** GENERATED by capture_launch_golden.py: prints RESULT lines for LaunchCases through OriginalRecipe. Not shipped. */
public final class LaunchCapture {
    public static void main(String[] args) throws Exception {
        File root = Files.createTempDirectory("launch-capture").toFile();
        for (LaunchCases.Case c : LaunchCases.cases()) {
            if (c.harness.equals("vibe") != args[0].equals("vibe")) continue; // each case runs through the original that has its harness
            LaunchCases.Fake fake = LaunchCases.fake(root, c);
            OriginalRecipe recipe = new OriginalRecipe(fake, c);
            String error = null;
            try { recipe.recipe(); } catch (Exception thrown) { error = LaunchCases.error(thrown); }
            System.out.println(LaunchCases.result(c, fake, recipe.resultArgv, recipe.resultEnv, recipe.resultCwd, recipe.resultPty,
                recipe.toolEnvSnapshot, error));
        }
    }
}
'''


def cut(text, start, end, inclusive_end):
    first = text.index(start)
    last = text.index(end, first)
    return text[first:last + (len(end) if inclusive_end else 0)]


def substitute(text, pairs):
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit(f"substitution matched {text.count(old)} times, not once:\n{old}")
        text = text.replace(old, new)
    return text


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    if not javac:
        sys.exit("needs JDK 17")
    return pathlib.Path(javac).parent


def capture_one(revision, only_vibe):
    """The lines of the cases of one group from the original code at revision: Vibe's cases, or every other harness's."""
    source = subprocess.run(["git", "-C", str(LAB), "show", f"{revision}:{SOURCE_PATH}"], check=True, capture_output=True, text=True).stdout
    recipe = substitute(cut(source, START, END, True), SUBSTITUTIONS)
    if only_vibe:
        musl = substitute(cut(source, MUSL_START, VIBE_GLIBC_START, False).rstrip() + "\n", MUSL_SUBSTITUTIONS)
        extra = cut(source, VIBE_GLIBC_START, VIBE_GLIBC_END, False).rstrip() + "\n" + cut(source, VIBE_CONFIG_START, MUSL_END, False).rstrip() + "\n" + VIBE_EXTRA
    else:
        musl = substitute(cut(source, MUSL_START, MUSL_END, False).rstrip() + "\n", MUSL_SUBSTITUTIONS)
        extra = ""
    bin_dir = java_bin()
    build = pathlib.Path(tempfile.mkdtemp(prefix="launch-capture-"))
    try:
        (build / "OriginalRecipe.java").write_text(TEMPLATE % {"revision": revision, "path": SOURCE_PATH, "recipe": recipe, "musl": musl, "extra": extra})
        (build / "LaunchCapture.java").write_text(DRIVER)
        subprocess.run([bin_dir / "javac", "-encoding", "UTF-8", "--release", "17", "-Xlint:-options", "-nowarn", "-d", build,
                        HERE / "LaunchCases.java", build / "OriginalRecipe.java", build / "LaunchCapture.java"], check=True)
        done = subprocess.run([bin_dir / "java", "-cp", build, "com.vokativ.phoneagent.authlab.LaunchCapture", "vibe" if only_vibe else "rest"],
                              capture_output=True, text=True)
        if done.returncode:
            sys.exit(f"the capture failed:\n{done.stderr}")
        return done.stdout
    finally:
        shutil.rmtree(build, ignore_errors=True)


def capture(revision=ORIGINAL, vibe_revision=VIBE_ORIGINAL):
    """The golden lines (one string, newline-terminated): every harness but Vibe from revision, then Vibe from vibe_revision."""
    return capture_one(revision, False) + capture_one(vibe_revision, True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--revision", default=ORIGINAL)
    parser.add_argument("--vibe-revision", default=VIBE_ORIGINAL)
    args = parser.parse_args()
    lines = capture(args.revision, args.vibe_revision)
    if args.write:
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(lines)
        print(f"wrote {GOLDEN} ({len(lines.splitlines())} cases)")
    else:
        sys.stdout.write(lines)
