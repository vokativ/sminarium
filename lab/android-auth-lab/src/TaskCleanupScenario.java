package com.vokativ.phoneagent.authlab;

import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Ends one task while another runs, and says what happened (docs/ACP.md 9.6: a stop ends its own task and no other). Two tasks, A and B, each
 * run the same shell script behind their own keeper and marker, and leave the awkward processes a harness's tools leave: a child that ignores
 * SIGTERM in a session of its own, a daemon that cleared its environment (no marker), a double-forked orphan whose parent is gone, a process that
 * forks a new one when it is told to stop. A bystander with no marker runs beside them. Then A is stopped through the same call the broker's
 * adapter stop makes. Passes only if every process of A is gone, including the keeper, and every process of B and the bystander is exactly as
 * it was. Plain Java: the app's live test (TaskCleanupTest) runs it with the real launcher and Android's kernel, the workstation test
 * (tests/test_task_cleanup.py) with a Linux one.
 */
final class TaskCleanupScenario {
    private TaskCleanupScenario() { }

    /** The programs the script runs, by absolute path: Android's and Linux's differ. */
    static final class Tools {
        final String sh, sleep, setsid, env;
        Tools(String sh, String sleep, String setsid, String env) { this.sh = sh; this.sleep = sleep; this.setsid = setsid; this.env = env; }
    }

    /** One task as the scenario starts and stops it: the real adapter launch's stop on Android. */
    interface Task {
        boolean alive();
        List<Integer> stop(long graceMillis);
    }

    interface Spawner {
        /** Starts `sh script work` behind a keeper with marker in its environment; the task's stop is ProcessSupervisor.stopTask(marker, ...). */
        Task spawn(String marker, File script, File work) throws IOException;
    }

    static final class Check {
        final String name;
        final boolean pass;
        final String detail;
        Check(String name, boolean pass, String detail) { this.name = name; this.pass = pass; this.detail = detail; }
    }

    /** The sleeps of a task have the durations base .. base + 6, so a process of A can be told from one of B and from anything else. */
    static String script(Tools t, int base) {
        String quiet = " </dev/null >/dev/null 2>&1";
        return "cd \"$1\"\n"
            + t.sleep + " " + (base + 1) + " &\n"                                                                 // a plain child
            + "(" + t.setsid + " " + t.sh + " -c 'trap \"\" TERM HUP; " + t.sleep + " " + (base + 2) + "'" + quiet + " &)\n" // ignores SIGTERM, own session
            + "(" + t.setsid + " " + t.env + " -i " + t.sleep + " " + (base + 3) + quiet + " &)\n"                         // no environment, so no marker
            + "((" + t.sleep + " " + (base + 4) + quiet + " &) &)\n"                                                       // double fork, parent gone
            + "(" + t.setsid + " " + t.sh + " -c 'trap \"(" + t.sleep + " " + (base + 5) + " &)\" TERM; " + t.sleep + " " + (base + 6) + "'" + quiet + " &)\n" // forks when told to stop
            + ": > ready\n"
            + "exec " + t.sleep + " " + base + "\n";
    }

    /** Runs the scenario in dir (a fresh directory the caller deletes); bases are two distinct numbers at least 10 apart, bystander one more. */
    static List<Check> run(Spawner spawner, Tools tools, File dir, String markerA, String markerB, int baseA, int baseB, int bystanderSleep, long graceMillis) throws Exception {
        List<Check> checks = new ArrayList<Check>();
        File workA = new File(dir, "a"), workB = new File(dir, "b");
        if (!workA.mkdirs() || !workB.mkdirs()) throw new IOException("cannot make " + dir);
        File scriptA = new File(dir, "a.sh"), scriptB = new File(dir, "b.sh");
        write(scriptA, script(tools, baseA));
        write(scriptB, script(tools, baseB));
        Process bystander = new ProcessBuilder(tools.sleep, String.valueOf(bystanderSleep)).start();
        Task a = null, b = null;
        try {
            a = spawner.spawn(markerA, scriptA, workA);
            b = spawner.spawn(markerB, scriptB, workB);
            boolean ready = waitFor(new File(workA, "ready"), 30000) && waitFor(new File(workB, "ready"), 30000);
            Thread.sleep(500); // the last backgrounded sleeps are being exec'd
            List<Integer> aBefore = pids(baseA, 0, 1, 2, 3, 4, 6), bBefore = pids(baseB, 0, 1, 2, 3, 4, 6);
            checks.add(new Check("both tasks started with six processes each", ready && aBefore.size() == 6 && bBefore.size() == 6, "a " + aBefore + ", b " + bBefore));
            List<Integer> aOwned = ProcessSupervisor.taskProcesses(markerA), bOwned = ProcessSupervisor.taskProcesses(markerB);
            checks.add(new Check("the supervisor sees each task's six sleeps, the environment-less daemon and the orphan included, and more (their shells, the keeper)",
                aOwned.containsAll(aBefore) && bOwned.containsAll(bBefore) && aOwned.size() > aBefore.size() && bOwned.size() > bBefore.size(),
                "a " + aOwned + ", b " + bOwned));
            final java.util.Map<Integer, String> bIdentities = identities(bOwned); // pid and start time, captured before anything is stopped
            Set<Integer> shared = new HashSet<Integer>(aOwned);
            shared.retainAll(bOwned);
            checks.add(new Check("no process belongs to both tasks", shared.isEmpty(), String.valueOf(shared)));
            checks.add(new Check("the bystander belongs to neither", !aOwned.contains(pid(bystander)) && !bOwned.contains(pid(bystander)) && bystander.isAlive(), "bystander " + pid(bystander)));

            long start = System.nanoTime();
            List<Integer> survivors = a.stop(graceMillis);
            long took = (System.nanoTime() - start) / 1_000_000L;
            checks.add(new Check("stopping A reports no survivor", survivors.isEmpty(), String.valueOf(survivors)));
            for (long until = System.nanoTime() + 5_000_000_000L; a.alive() && System.nanoTime() < until; ) Thread.sleep(20); // the keeper may still be draining its pipes when the stop is confirmed: its exit is verified, not assumed
            List<Integer> aAfter = pids(baseA, 0, 1, 2, 3, 4, 5, 6);
            checks.add(new Check("every process of A is gone, the one that forks when told to stop included", aAfter.isEmpty() && ProcessSupervisor.taskProcesses(markerA).isEmpty() && !a.alive(), "left " + aAfter + " " + ProcessSupervisor.taskProcesses(markerA)));
            checks.add(new Check("A's stop took a bounded time", took < graceMillis + 20000L, took + " ms"));
            List<Integer> bAfter = pids(baseB, 0, 1, 2, 3, 4, 6);
            checks.add(new Check("B left after A's stop (count of its six, read at once)", true, pids(baseB, 0, 1, 2, 3, 4, 6).size() + "/" + ProcessSupervisor.taskProcesses(markerB).size() + "/" + alive(bIdentities))); // its six sleeps / the marked tree now / the processes captured before the stop that still live
            checks.add(new Check("B's processes are exactly as they were", bAfter.equals(bBefore) && new HashSet<Integer>(ProcessSupervisor.taskProcesses(markerB)).equals(new HashSet<Integer>(bOwned)) && b.alive(),
                "before " + bBefore + ", after " + bAfter));
            checks.add(new Check("the bystander without a marker is untouched", bystander.isAlive(), "alive " + bystander.isAlive()));
            List<Integer> again = a.stop(graceMillis);
            checks.add(new Check("a second stop of A is harmless", again.isEmpty() && b.alive() && pids(baseB, 0, 1, 2, 3, 4, 6).equals(bBefore), String.valueOf(again)));

            survivors = b.stop(graceMillis);
            List<Integer> bEnd = pids(baseB, 0, 1, 2, 3, 4, 5, 6);
            for (long until = System.nanoTime() + 5_000_000_000L; b.alive() && System.nanoTime() < until; ) Thread.sleep(20);
            checks.add(new Check("stopping B then leaves nothing of B", survivors.isEmpty() && bEnd.isEmpty() && ProcessSupervisor.taskProcesses(markerB).isEmpty() && !b.alive(), "left " + bEnd));
        } finally {
            // Whatever happened, nothing of the scenario may outlive it.
            if (a != null) a.stop(1000);
            if (b != null) b.stop(1000);
            bystander.destroy();
            bystander.waitFor();
        }
        return checks;
    }

    static void write(File file, String text) throws IOException {
        try (OutputStream out = new java.io.FileOutputStream(file)) { out.write(text.getBytes(StandardCharsets.UTF_8)); }
    }

    static boolean waitFor(File file, long millis) throws InterruptedException {
        long until = System.nanoTime() + millis * 1_000_000L;
        while (!file.exists() && System.nanoTime() < until) Thread.sleep(100);
        return file.exists();
    }

    /** The pid of a Process: Android's and the JDK's toString both start "Process[pid=N". */
    static int pid(Process process) {
        String text = process.toString();
        int from = text.indexOf("pid=") + 4;
        int to = from;
        while (to < text.length() && Character.isDigit(text.charAt(to))) to++;
        return Integer.parseInt(text.substring(from, to));
    }

    /** Live processes that run `sleep <base + offset>` for any of the offsets, by their command line in /proc (any user's that is readable), sorted. */
    static List<Integer> pids(int base, int... offsets) {
        Set<String> wanted = new HashSet<String>();
        for (int offset : offsets) wanted.add(String.valueOf(base + offset));
        List<Integer> found = new ArrayList<Integer>();
        File[] entries = new File("/proc").listFiles();
        if (entries != null) for (File entry : entries) {
            if (!entry.getName().matches("[0-9]+")) continue;
            try {
                byte[] raw = com.vokativ.phoneagent.lab.LabFiles.readLimited(new File(entry, "cmdline"), 8192);
                String[] words = new String(raw, StandardCharsets.UTF_8).split("\0");
                if (words.length >= 2 && new File(words[0]).getName().equals("sleep") && wanted.contains(words[1]) && !zombie(entry)) found.add(Integer.parseInt(entry.getName()));
            } catch (Exception gone) { }
        }
        java.util.Collections.sort(found);
        return found;
    }

    private static boolean zombie(File proc) {
        try {
            String stat = new String(com.vokativ.phoneagent.lab.LabFiles.readLimited(new File(proc, "stat"), 4096), StandardCharsets.US_ASCII);
            return stat.charAt(stat.lastIndexOf(')') + 2) == 'Z';
        } catch (Exception gone) {
            return true;
        }
    }

    /** How many of the captured pids still run (a zombie does not): the identities seen before the stop, not what a later scan happens to match. */
    static int alive(java.util.Map<Integer, String> identities) {
        int n = 0;
        for (java.util.Map.Entry<Integer, String> one : identities.entrySet()) {
            String now = startOf(one.getKey());
            // Gone only when /proc says so by an absent entry or a different start time; a process that cannot be read counts as still there.
            if (now == null ? new File("/proc/" + one.getKey()).exists() : now.equals(one.getValue())) n++;
        }
        return n;
    }

    /** Field 22 of /proc/pid/stat (the start time), or null if the entry is gone or unreadable; the zombie state counts as gone. */
    static String startOf(int pid) {
        try {
            String stat = new String(com.vokativ.phoneagent.lab.LabFiles.readLimited(new File("/proc/" + pid + "/stat"), 4096), StandardCharsets.US_ASCII);
            int close = stat.lastIndexOf(')');
            String[] fields = stat.substring(close + 2).trim().split(" ");
            return fields[0].equals("Z") ? "zombie" : fields[19];
        } catch (Exception gone) {
            return null;
        }
    }

    static java.util.Map<Integer, String> identities(java.util.Collection<Integer> pids) {
        java.util.Map<Integer, String> map = new java.util.LinkedHashMap<Integer, String>();
        for (int pid : pids) { String start = startOf(pid); if (start != null) map.put(pid, start); }
        return map;
    }

    static String describe(List<Check> checks) {
        StringBuilder out = new StringBuilder();
        for (Check check : checks) out.append(check.pass ? "PASS " : "FAIL ").append(check.name).append("\t").append(check.detail).append('\n');
        return out.toString();
    }

    static boolean passed(List<Check> checks) {
        for (Check check : checks) if (!check.pass) return false;
        return !checks.isEmpty();
    }
}
