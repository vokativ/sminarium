package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.Collections;

/**
 * src/HarnessModules.java on the workstation, with no Android classes, over temporary library folders: a harness that is not a module
 * never has a problem; a complete folder (the lab APK) has none; an absent or empty file, or one missing file of two, is reported with its
 * name; the sentence differs between "not installed" and "installed but not on disk"; require throws exactly then. Prints PASS or FAIL
 * per check (tests/test_harness_modules.py reads them) and ALL PASS at the end.
 */
public final class HarnessModulesCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static File folder(String... filled) throws IOException {
        File dir = Files.createTempDirectory("harness-modules").toFile();
        dir.deleteOnExit();
        for (String name : filled) {
            File file = new File(dir, name);
            Files.write(file.toPath(), new byte[] {1, 2, 3});
            file.deleteOnExit();
        }
        return dir;
    }

    public static void main(String[] args) throws Exception {
        // The compiled table, for tests/test_play_modules.py to compare with play_modules.MODULES.
        for (HarnessModules.Module module : HarnessModules.ALL)
            System.out.println("MODULE " + module.harness + " " + module.split + " " + module.title + " " + String.join(",", module.files));
        check("a harness that stays in the base has no problem", () -> {
            File empty = folder();
            for (String harness : new String[] {"codex", "pi", "claude", "agy", "test", null})
                expect(HarnessModules.problem(harness, empty, null) == null, "problem for " + harness);
        });
        check("omp is a declared module and lists both files", () -> {
            HarnessModules.Module module = HarnessModules.of("omp");
            expect(module != null && module.split.equals("harness_omp"), "split");
            expect(module.files.equals(Arrays.asList("libomp_exec.so", "libomp_natives.so")), "files " + module.files);
            expect(HarnessModules.ALL_DECLARED.size() == 2 && HarnessModules.of("vibe") != null, "omp and vibe are the declared modules");
        });
        check("omp is paused: not an offered module, and the switch names it", () -> {
            expect(HarnessModules.PAUSED.contains("omp") && HarnessModules.paused("omp") && !HarnessModules.paused("vibe"), "switch");
            expect(HarnessModules.ALL.size() == 1 && HarnessModules.ALL.get(0).harness.equals("vibe"), "offered modules " + HarnessModules.ALL.size());
            expect(HarnessModules.pausedMessage("omp").contains("paused"), "message");
            expect(Arrays.asList(HarnessModules.offered("codex", "omp", "vibe")).equals(Arrays.asList("codex", "vibe")), "offered ids");
        });
        check("vibe lists the five files the app starts or unpacks by name", () -> {
            HarnessModules.Module module = HarnessModules.of("vibe");
            expect(module.split.equals("harness_vibe") && module.title.equals("Mistral Vibe"), "split and title");
            expect(module.files.size() == 5 && module.files.contains("libvibe_runtime.so") && module.files.contains("libvibe_glibc_ld.so"), "files " + module.files);
            String problem = HarnessModules.problem("vibe", folder("libvibe_runtime.so"), null);
            expect(problem != null && problem.contains("libvibe_rs_exec.so") && !problem.contains("libvibe_runtime.so"), "names " + problem);
        });
        check("a complete folder, as in the lab APK, has no problem", () -> {
            File dir = folder("libomp_exec.so", "libomp_natives.so", "libunrelated.so");
            expect(HarnessModules.problem("omp", dir, null) == null, "problem");
            expect(HarnessModules.problem("omp", dir, Collections.<String>emptyList()) == null, "problem with no splits");
            HarnessModules.require("omp", dir, null);
        });
        check("an empty folder: not installed, both files named", () -> {
            String problem = HarnessModules.problem("omp", folder(), null);
            expect(problem != null && problem.contains("not installed"), "sentence " + problem);
            expect(problem.contains("libomp_exec.so") && problem.contains("libomp_natives.so"), "names " + problem);
            expect(problem.contains("OMP"), "title " + problem);
        });
        check("one file missing: only that one is named", () -> {
            String problem = HarnessModules.problem("omp", folder("libomp_exec.so"), Collections.<String>emptyList());
            expect(problem != null && problem.contains("libomp_natives.so") && !problem.contains("libomp_exec.so"), "names " + problem);
        });
        check("an empty file counts as missing", () -> {
            File dir = folder("libomp_exec.so");
            File empty = new File(dir, "libomp_natives.so");
            Files.write(empty.toPath(), new byte[0]);
            empty.deleteOnExit();
            expect(HarnessModules.missingFiles(HarnessModules.of("omp"), dir).equals(Arrays.asList("libomp_natives.so")), "missing");
        });
        check("a directory with the file's name counts as missing", () -> {
            File dir = folder("libomp_exec.so");
            File fake = new File(dir, "libomp_natives.so");
            expect(fake.mkdir(), "mkdir");
            fake.deleteOnExit();
            expect(HarnessModules.problem("omp", dir, null) != null, "no problem reported");
        });
        check("split installed but files absent: a different sentence", () -> {
            String problem = HarnessModules.problem("omp", folder(), Arrays.asList("config.arm64_v8a", "harness_omp"));
            expect(problem != null && problem.contains("is installed, but") && !problem.contains("not installed"), "sentence " + problem);
        });
        check("another module's split does not make omp installed", () -> {
            String problem = HarnessModules.problem("omp", folder(), Arrays.asList("harness_codex"));
            expect(problem != null && problem.contains("not installed"), "sentence " + problem);
        });
        check("require throws IOException with the sentence, only when there is a problem", () -> {
            try {
                HarnessModules.require("omp", folder(), null);
                throw new AssertionError("no exception");
            } catch (IOException expected) {
                expect(expected.getMessage().contains("Google Play"), "message " + expected.getMessage());
            }
            HarnessModules.require("codex", folder(), null);
        });
        System.out.println(failures == 0 ? "ALL PASS" : "FAILED " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
