package com.vokativ.phoneagent.authlab;

import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * The per-task clean-up on a real Linux kernel (docs/ACP.md 9.6): the real ProcessSupervisor with a Linux shim for its few operating-system calls, the real
 * ptyrun keeper (built by the Python test, path in args[0]) and the same scenario the app runs on the tablet (TaskCleanupScenario). Needs /proc, setsid, env, sleep
 * and kill. Prints PASS/FAIL lines; exit 1 on any failure.
 */
public final class TaskCleanupCheck {
    private static int failures;

    /** The supervisor's kernel calls on Linux: the JDK for pid and clock, /proc for owners, the kill program for signals. */
    private static final class LinuxKernel implements ProcessSupervisor.Kernel {
        @Override public int self() { return (int) ProcessHandle.current().pid(); }
        @Override public int uid() { return owner(Paths.get("/proc/self")); }
        /** Pids that /proc hides from this process's scans, as hidepid=2 hides a process that turned dumpability off. */
        static final Set<Integer> HIDDEN = ConcurrentHashMap.newKeySet();

        @Override public int ownerOf(int pid) throws Exception {
            if (HIDDEN.contains(pid)) throw new IllegalStateException("hidden");
            return owner(Paths.get("/proc/" + pid));
        }
        /** Pids whose signals the shim drops, as a process that no signal reaches (uninterruptible sleep) would. */
        static final Set<Integer> SHIELDED = ConcurrentHashMap.newKeySet();

        @Override public void kill(int pid, int signal) throws Exception {
            if (SHIELDED.contains(pid)) return;
            Process process = new ProcessBuilder("kill", "-" + signal, "--", String.valueOf(pid)).redirectErrorStream(true).start();
            process.getInputStream().readAllBytes();
            process.waitFor();
        }
        @Override public long now() { return System.nanoTime() / 1_000_000L; }
        @Override public void sleep(long millis) { try { Thread.sleep(millis); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); } }

        private static int owner(Path path) {
            try { return (Integer) Files.getAttribute(path, "unix:uid"); } catch (IOException error) { throw new IllegalStateException(error); }
        }
    }

    private static void check(String name, boolean ok, String detail) {
        System.out.println((ok ? "PASS " : "FAIL ") + name + (detail == null || detail.isEmpty() ? "" : "\t" + detail));
        if (!ok) failures++;
    }

    /** A task as the broker's adapter is: the keeper process, the marker, ProcessSupervisor.stopTask. */
    private static final class KeptTask implements TaskCleanupScenario.Task {
        final Process process;
        final String marker;

        final File done;

        KeptTask(String keeper, String marker, TaskCleanupScenario.Tools tools, File script, File work) throws IOException {
            this.marker = marker;
            done = new File(work.getParentFile(), marker + ".keeper-done");
            ProcessBuilder builder = new ProcessBuilder(keeper, "-setsid", "-keep", "-status", done.getPath(), "--", tools.sh, script.getPath(), work.getPath()).directory(work);
            Map<String, String> env = new HashMap<String, String>();
            env.put("PATH", "/usr/bin:/bin");
            env.put("HOME", work.getPath());
            env.put(ProcessSupervisor.MARKER, marker);
            builder.environment().clear();
            builder.environment().putAll(env);
            process = builder.start();
        }

        @Override public boolean alive() { return process.isAlive(); }

        @Override public List<Integer> stop(long graceMillis) {
            List<Integer> survivors = new ArrayList<Integer>();
            ProcessSupervisor.stopTask(marker, graceMillis, survivors, done);
            // The keeper proves the task gone before it has finished relaying its streams; wait for it to leave when the task is confirmed.
            if (survivors.isEmpty()) try { process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            return survivors;
        }
    }

    public static void main(String[] args) throws Exception {
        String keeper = args[0];
        ProcessSupervisor.useKernel(new LinuxKernel());
        TaskCleanupScenario.Tools tools = new TaskCleanupScenario.Tools("/usr/bin/sh", "/usr/bin/sleep", "/usr/bin/setsid", "/usr/bin/env");
        int run = (int) (ProcessHandle.current().pid() % 1000);
        File dir = Files.createTempDirectory("task-cleanup-").toFile();
        try {
            List<TaskCleanupScenario.Check> checks = TaskCleanupScenario.run(new TaskCleanupScenario.Spawner() {
                @Override public TaskCleanupScenario.Task spawn(String marker, File script, File work) throws IOException { return new KeptTask(keeper, marker, tools, script, work); }
            }, tools, dir, "task-a-" + ProcessHandle.current().pid() + "-" + System.nanoTime(), "task-b-" + ProcessHandle.current().pid() + "-" + System.nanoTime(), 41000 + run * 10, 42000 + run * 10, 43000 + run, 2000);
            for (TaskCleanupScenario.Check c : checks) check(c.name, c.pass, c.detail);
            check("the scenario ran all its checks", checks.size() == 12, String.valueOf(checks.size()));
            adapterDiesFirst(keeper, tools, dir, run);
            survivorKeepsTheKeeper(keeper, tools, dir, run);
            keeperLostIsNotContainment(keeper, tools, dir, run);
            relayEdges(keeper, tools, dir, run);
        } finally {
            deleteTree(dir);
        }
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    /**
     * The adapter exits (or is killed) on its own while its tools run on: the keeper closes its streams, so the reader of the adapter's stdout sees the
     * end at once; the keeper and the orphans stay, so the broker's stop (which follows an adapter exit) still finds and ends all of it.
     */
    private static void adapterDiesFirst(String keeper, TaskCleanupScenario.Tools tools, File dir, int run) throws Exception {
        int base = 44000 + run * 10;
        String marker = "task-c-" + ProcessHandle.current().pid() + "-" + System.nanoTime();
        File work = new File(dir, "c");
        work.mkdirs();
        File script = new File(dir, "c.sh");
        TaskCleanupScenario.write(script, TaskCleanupScenario.script(tools, base));
        KeptTask task = new KeptTask(keeper, marker, tools, script, work);
        try {
            check("task C started", TaskCleanupScenario.waitFor(new File(work, "ready"), 30000), "");
            Thread.sleep(500);
            List<Integer> adapter = TaskCleanupScenario.pids(base, 0);
            adapter.retainAll(ProcessSupervisor.taskProcesses(marker)); // only a process of this task, never one found by its arguments alone
            check("the adapter to kill is this task's", adapter.size() == 1, String.valueOf(adapter));
            new ProcessBuilder("kill", "-9", String.valueOf(adapter.get(0))).start().waitFor();
            long start = System.nanoTime();
            InputStream out = task.process.getInputStream();
            int end = out.read(); // blocks until every holder of the pipe's write end has closed it
            long took = (System.nanoTime() - start) / 1_000_000L;
            check("the reader of the adapter's stdout sees the end when the adapter is gone, though its tools run on", end == -1 && took < 5000, took + " ms");
            List<Integer> orphans = TaskCleanupScenario.pids(base, 1, 2, 3, 4, 6);
            check("the tools of the dead adapter run on", orphans.size() == 5, String.valueOf(orphans));
            check("the keeper stays while any of them runs", task.alive(), "");
            List<Integer> owned = ProcessSupervisor.taskProcesses(marker);
            check("the supervisor still owns them all, the environment-less daemon included", owned.containsAll(orphans) && owned.size() > orphans.size(), String.valueOf(owned));
            List<Integer> survivors = task.stop(2000);
            check("the stop that follows ends all of it", survivors.isEmpty() && TaskCleanupScenario.pids(base, 0, 1, 2, 3, 4, 5, 6).isEmpty() && !task.alive(), String.valueOf(survivors));
        } finally {
            task.stop(500);
        }
    }

    /**
     * A process that no signal reaches must keep the task unconfirmed: the stop reports it, and the keeper stays alive so the survivor stays below it (a killed
     * keeper would re-parent it out of the task and the next scan would call the task gone). With the shield lifted the retry ends all of it.
     */
    private static void survivorKeepsTheKeeper(String keeper, TaskCleanupScenario.Tools tools, File dir, int run) throws Exception {
        int base = 45000 + run * 10;
        String marker = "task-d-" + ProcessHandle.current().pid() + "-" + System.nanoTime();
        File work = new File(dir, "d");
        work.mkdirs();
        File script = new File(dir, "d.sh");
        TaskCleanupScenario.write(script, TaskCleanupScenario.script(tools, base));
        KeptTask task = new KeptTask(keeper, marker, tools, script, work);
        try {
            check("task D started", TaskCleanupScenario.waitFor(new File(work, "ready"), 30000), "");
            Thread.sleep(500);
            List<Integer> stubborn = TaskCleanupScenario.pids(base, 1);
            LinuxKernel.SHIELDED.addAll(stubborn);
            List<Integer> survivors = task.stop(300);
            check("a process no signal reaches is reported as a survivor", survivors.containsAll(stubborn) && !stubborn.isEmpty(), String.valueOf(survivors));
            check("the keeper stays, so the survivor stays below the task's anchor", task.alive() && ProcessSupervisor.taskProcesses(marker).containsAll(stubborn), String.valueOf(ProcessSupervisor.taskProcesses(marker)));
            LinuxKernel.HIDDEN.addAll(stubborn);
            survivors = task.stop(300);
            check("a child that /proc hides is never mistaken for a task that is gone: the keeper is not killed and is reported", task.alive() && !survivors.isEmpty(), String.valueOf(survivors));
            LinuxKernel.HIDDEN.clear();
            LinuxKernel.SHIELDED.clear();
            survivors = task.stop(300);
            check("the retry with the shield lifted ends all of it", survivors.isEmpty() && TaskCleanupScenario.pids(base, 0, 1, 2, 3, 4, 5, 6).isEmpty() && !task.alive(), String.valueOf(survivors));
        } finally {
            LinuxKernel.SHIELDED.clear();
            LinuxKernel.HIDDEN.clear();
            task.stop(500);
        }
    }

    /** A keeper that was killed leaves its tools running and no done file: the stop ends what it can see and still does not confirm the task. */
    private static void keeperLostIsNotContainment(String keeper, TaskCleanupScenario.Tools tools, File dir, int run) throws Exception {
        int base = 46000 + run * 10;
        String marker = "task-e-" + ProcessHandle.current().pid() + "-" + System.nanoTime();
        File work = new File(dir, "e");
        work.mkdirs();
        File script = new File(dir, "e.sh");
        TaskCleanupScenario.write(script, TaskCleanupScenario.script(tools, base));
        java.util.Map<Integer, String> captured = new java.util.LinkedHashMap<Integer, String>();
        KeptTask task = new KeptTask(keeper, marker, tools, script, work);
        try {
            check("task E started", TaskCleanupScenario.waitFor(new File(work, "ready"), 30000), "");
            Thread.sleep(500);
            captured.putAll(TaskCleanupScenario.identities(ProcessSupervisor.taskProcesses(marker))); // every member, the environment-less daemon included, while the keeper still anchors them
            task.process.destroyForcibly().waitFor(); // the keeper only, as a crash or an OOM kill would
            Thread.sleep(300);
            List<Integer> survivors = task.stop(300);
            check("with the keeper lost the tools are still ended but the task is not confirmed", survivors.contains(-1) && TaskCleanupScenario.pids(base, 0, 1, 2, 3, 4, 5, 6).size() <= 1,
                survivors + " left " + TaskCleanupScenario.pids(base, 0, 1, 2, 3, 4, 5, 6));
        } finally {
            task.stop(500);
            // The environment-less daemon of the scenario has no marker and, its keeper being dead, no anchor: end what this run started, by its run-specific duration.
            for (java.util.Map.Entry<Integer, String> one : captured.entrySet()) // only what this run captured, and only while it is still the same process (pid and start time)
                if (one.getValue().equals(TaskCleanupScenario.startOf(one.getKey()))) new ProcessBuilder("kill", "-9", String.valueOf(one.getKey())).start().waitFor();
        }
    }

    /** A consumer that is slow or gone, and a tool that keeps the command's stdout open. */
    private static void relayEdges(String keeper, TaskCleanupScenario.Tools tools, File dir, int run) throws Exception {
        int base = 47000 + run * 10;
        File work = new File(dir, "f");
        work.mkdirs();
        File late = new File(dir, "f1.sh");
        // The command prints its last frame and leaves; a tool it started still holds stdout. The reader comes 1.5 s late.
        TaskCleanupScenario.write(late, tools.sleep + " " + base + " &\necho FINAL-FRAME\nexit 0\n");
        KeptTask a = new KeptTask(keeper, "task-f-" + ProcessHandle.current().pid() + "-" + System.nanoTime(), tools, late, work);
        try {
            Thread.sleep(1500);
            java.io.BufferedReader reader = new java.io.BufferedReader(new java.io.InputStreamReader(a.process.getInputStream()));
            String line = reader.readLine();
            String after = reader.readLine();
            check("a late reader still gets the last frame, then the end although a tool holds the pipe", "FINAL-FRAME".equals(line) && after == null, line + " / " + after);
        } finally {
            a.stop(500);
        }
        File gone = new File(dir, "f2.sh");
        TaskCleanupScenario.write(gone, tools.sleep + " " + (base + 1) + " </dev/null >/dev/null 2>&1 &\n: > ready\nsleep 1\necho one >&2\nsleep 1\necho two >&2\nsleep 1\nexit 5\n");
        File work2 = new File(dir, "f2");
        work2.mkdirs();
        KeptTask b = new KeptTask(keeper, "task-g-" + ProcessHandle.current().pid() + "-" + System.nanoTime(), tools, gone, work2);
        try {
            check("task G started", TaskCleanupScenario.waitFor(new File(work2, "ready"), 30000), "");
            b.process.getErrorStream().close(); // the consumer of stderr is gone before the command writes to it
            Thread.sleep(3500);
            check("a keeper whose consumer is gone does not die of it and keeps its orphan", b.alive() && !TaskCleanupScenario.pids(base, 1).isEmpty(), "alive " + b.alive());
        } finally {
            b.stop(500);
        }
    }

    private static void deleteTree(File file) {
        File[] children = file.listFiles();
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }
}
