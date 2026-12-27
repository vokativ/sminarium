package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.List;

/**
 * Which harnesses the Play build delivers as Play feature modules, and the check that a module's programs are really on disk before a
 * session starts them (docs/PLAY_MODULES.md; issue #44). No Android classes: the workstation runs it (tests/HarnessModulesCheck.java).
 *
 * The lab build keeps every harness inside the one APK, so every file is in the app's native library folder and {@link #problem}
 * answers null. In the Play build a module's files arrive as a split APK when the user picks the harness. The app's code that starts
 * a harness looks for the program in that same folder ({@code getApplicationInfo().nativeLibraryDir}), because Android only runs
 * programs that were put there at install time (docs/TESTING.md, Runbook: the tablet); this class only says, in plain words, why a
 * module is not usable yet. Whether Android puts a split APK's libraries into that folder after a Play on-demand install, with
 * {@code extractNativeLibs=true}, has not been tested on a device: it needs a real install through Play.
 *
 * The file lists must equal {@code MODULES} in play_modules.py; tests/test_play_modules.py compares the two as text.
 */
final class HarnessModules {
    /** One harness shipped as one feature module: the split name Play knows it by, and the files that must be in the library folder. */
    static final class Module {
        final String harness, split, title;
        final List<String> files;

        Module(String harness, String split, String title, String... files) {
            this.harness = harness;
            this.split = split;
            this.title = title;
            this.files = Collections.unmodifiableList(Arrays.asList(files));
        }
    }

    /**
     * THE switch (owner decision D65, 16 November 2026): harnesses that are paused, not deleted. A paused harness is in no list the user or a client sees,
     * is not started, and its module is neither offered nor downloaded. Its code, probes and vault paths stay; remove the id from this set to bring it back.
     */
    static final java.util.Set<String> PAUSED = Collections.unmodifiableSet(new java.util.HashSet<String>(Arrays.asList("omp")));

    /**
     * OMP first: MIT licence, official musl release, two files, nothing shared with another harness except the musl loader in the base.
     * Mistral Vibe second: Apache-2.0, a glibc runtime (docs/MISTRAL_VIBE.md) that shares nothing with another harness. Its module holds
     * every libvibe_*.so of the APK (play_modules.py "prefix": the wheels' extension modules are named by their hash, so the list changes
     * with each Vibe release); the five files below are the ones the app starts or unpacks by name, which is what is checked here, and
     * links.json inside libvibe_runtime.so names every other file the runtime needs.
     */
    static final List<Module> ALL_DECLARED = Collections.unmodifiableList(Arrays.asList(
        new Module("omp", "harness_omp", "OMP", "libomp_exec.so", "libomp_natives.so"),
        new Module("vibe", "harness_vibe", "Mistral Vibe", "libvibe_compat.so", "libvibe_glibc_ld.so", "libvibe_python_exec.so",
            "libvibe_rs_exec.so", "libvibe_runtime.so")));

    /** The modules the app offers and checks: ALL_DECLARED without the paused harnesses. */
    static final List<Module> ALL = offered(ALL_DECLARED);

    private HarnessModules() { }

    static boolean paused(String harness) { return harness != null && PAUSED.contains(harness); }

    /** The sentence a request that names a paused harness is answered with. */
    static String pausedMessage(String harness) { return ("omp".equals(harness) ? "OMP" : harness) + " is paused for now"; }

    private static List<Module> offered(List<Module> declared) {
        List<Module> out = new ArrayList<>();
        for (Module module : declared) if (!paused(module.harness)) out.add(module);
        return Collections.unmodifiableList(out);
    }

    /** The harness ids of {@code all} that are not paused, in order. */
    static String[] offered(String... all) {
        List<String> out = new ArrayList<>();
        for (String harness : all) if (!paused(harness)) out.add(harness);
        return out.toArray(new String[0]);
    }

    /** The module that carries this harness (paused or not: the lookup is generic), or null when it stays in the base app. */
    static Module of(String harness) {
        for (Module module : ALL_DECLARED) if (module.harness.equals(harness)) return module;
        return null;
    }

    /** The module's files that are missing from the folder or empty. */
    static List<String> missingFiles(Module module, File nativeDir) {
        List<String> missing = new ArrayList<>();
        for (String name : module.files) {
            File file = new File(nativeDir, name);
            if (!file.isFile() || file.length() == 0) missing.add(name);
        }
        return missing;
    }

    /**
     * Null when the harness can start. Otherwise one plain sentence for the user: the module is not installed, or it is installed but
     * its programs are not in the library folder. {@code installedSplits} is the package's installed split names (null or empty when
     * the app has none); it only picks the sentence, the files decide.
     */
    static String problem(String harness, File nativeDir, Collection<String> installedSplits) {
        Module module = of(harness);
        if (module == null) return null;
        List<String> missing = missingFiles(module, nativeDir);
        if (missing.isEmpty()) return null;
        String names = " (missing: " + join(missing) + ")";
        if (installedSplits != null && installedSplits.contains(module.split))
            return "The " + module.title + " module is installed, but its programs are not where the app can start them" + names + ".";
        return "The " + module.title + " module is not installed. Install it from Google Play first" + names + ".";
    }

    /** {@link #problem} as an exception, for the session start. */
    static void require(String harness, File nativeDir, Collection<String> installedSplits) throws IOException {
        String problem = problem(harness, nativeDir, installedSplits);
        if (problem != null) throw new IOException(problem);
    }

    private static String join(List<String> names) {
        StringBuilder joined = new StringBuilder();
        for (String name : names) {
            if (joined.length() > 0) joined.append(", ");
            joined.append(name);
        }
        return joined.toString();
    }
}
