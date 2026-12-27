package com.vokativ.phoneagent.lab;

import android.os.SystemClock;
import android.system.Os;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Deque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Stops processes of this app's UID (backlog §9, lab fix; docs/ACP.md §9.6). Two kinds of stop.
 *
 * <p>The exact one, {@link #stopTask}: one task's processes and no other's. It is what an ACP adapter's stop uses, so a task can end
 * while another one runs. A task is the processes that carry its marker plus everything below them (parent links in /proc), and below
 * its keeper (ptyrun -setsid -keep, a child subreaper: an orphan of the task is re-parented to the keeper, not to init, so even a
 * process that cleared its environment and left its session stays in the task's tree). The stop freezes the task (SIGSTOP, until a scan
 * finds every member stopped, so nothing forks), then SIGKILLs it, and waits for the keeper to exit by itself (it never kills it). A process is signalled only after its start
 * time was read again, so a pid that was reused is never hit.
 *
 * <p>The UID-wide kinds, {@link #stopSession} (every marked process; marker null: every marker) and {@link #stopAppProcesses} (every
 * process of the UID), are exact only while nothing else runs: the startup sweep, the end of a job, a sign-in or a lab run, and the
 * start of those under the device reservation. Processes from `adb shell run-as` share the UID but not the SELinux domain, so they are
 * invisible here (/proc is hidepid=invisible) and left alone.
 */
public final class ProcessSupervisor {
    /**
     * Environment variable that marks every process of one session (backlog §9.1): the session sets it for the harness,
     * and every process the harness starts inherits it, including one that calls setsid() itself. A process that replaces
     * its whole environment drops it; the task stop finds it by its parent instead, and the UID-wide stops need no marker.
     */
    public static final String MARKER = "PHONEAGENT_SESSION";

    // The same numbers on every architecture Android and the workstation test run on (arm, arm64, x86, x86_64).
    private static final int SIGKILL = 9, SIGTERM = 15, SIGSTOP = 19;

    /** The calls the supervisor makes into the operating system: Android's by default, a Linux one in the workstation test. */
    public interface Kernel {
        int self();
        int uid();
        /** The owner of /proc/pid; throws if the process is gone. */
        int ownerOf(int pid) throws Exception;
        void kill(int pid, int signal) throws Exception;
        /** Milliseconds on a monotonic clock. */
        long now();
        void sleep(long millis);
    }

    private static final class AndroidKernel implements Kernel {
        @Override public int self() { return Os.getpid(); }
        @Override public int uid() { return Os.getuid(); }
        @Override public int ownerOf(int pid) throws Exception { return Os.stat("/proc/" + pid).st_uid; }
        @Override public void kill(int pid, int signal) throws Exception { Os.kill(pid, signal); }
        @Override public long now() { return SystemClock.elapsedRealtime(); }
        @Override public void sleep(long millis) { SystemClock.sleep(millis); }
    }

    private static volatile Kernel kernel;

    /** For the workstation test only: the app never calls this. */
    public static void useKernel(Kernel replacement) { kernel = replacement; }

    private static Kernel kernel() {
        Kernel current = kernel;
        if (current == null) kernel = current = new AndroidKernel();
        return current;
    }

    private ProcessSupervisor() { }

    // --- the exact stop of one task ------------------------------------------------------------------------------------------------

    /** Rounds of freeze-and-kill before what is left is reported as survivors. */
    private static final int TASK_ROUNDS = 10;
    /** Scans that look for the task to be fully stopped before it is killed anyway (a process in uninterruptible sleep stops late). */
    private static final int FREEZE_SCANS = 30;
    /** How long the stop waits for the keeper to exit by itself once no other member is visible (it exits as soon as the kernel says it has no child). */
    private static final long KEEPER_EXIT_MILLIS = 3000;

    /**
     * Ends one task: every process that carries MARKER=marker and everything below it, and what is below its keeper. Never a process of
     * another task, never the app. In four steps:
     * <ol>
     * <li>SIGTERM to each member except the keeper, then up to graceMillis (none if 0) for them to leave;</li>
     * <li>up to ten rounds of: SIGSTOP to every member, repeated by new scans until one scan finds every member stopped (a stopped
     * process cannot fork, so the set is then complete), then SIGKILL to every member;</li>
     * <li>a wait for the keeper to exit by itself: it does when the kernel says it has no child left, hidden ones included. It is never killed (that would re-parent a hidden child out of the task); one that stays has a child we cannot see, and is reported as a survivor;</li>
     * <li>a last scan: what is still alive is added to survivors.</li>
     * </ol>
     * The keeper is a marked process whose parent is the app (ptyrun -setsid -keep). Returns how many processes of the task were seen
     * and stopped.
     */
    public static int stopTask(String marker, long graceMillis, List<Integer> survivors) { return stopTask(marker, graceMillis, survivors, null); }

    /**
     * As above, and with keeperDone (the file `ptyrun -keep -status` writes when the keeper leaves by its own rule, after wait4 said it had no child) the stop
     * confirms the task gone only if that file exists: an empty scan cannot tell a keeper that saw no child from one that was killed or crashed with a tool the
     * scan cannot see. Without the file the stop reports -1 as a survivor, so the lifecycle quarantines; the startup sweep is what then settles it.
     */
    public static int stopTask(String marker, long graceMillis, List<Integer> survivors, File keeperDone) {
        int stopped = stopTree(marker, graceMillis, survivors, keeperDone);
        if (keeperDone != null && survivors.isEmpty() && !keeperLeftByItsOwnRule(keeperDone)) survivors.add(-1);
        return stopped;
    }

    /** The status file of ptyrun -keep exists and says "done": the keeper left because wait4 reported no child, or because it had started nothing. */
    private static boolean keeperLeftByItsOwnRule(File file) {
        try {
            return new String(LabFiles.readLimited(file, 64), StandardCharsets.US_ASCII).startsWith("done ");
        } catch (Exception missing) {
            return false;
        }
    }

    private static int stopTree(String marker, long graceMillis, List<Integer> survivors, File keeperDone) {
        if (marker == null) throw new IllegalArgumentException("a task has a marker");
        Kernel kernel = kernel();
        Tree tree = Tree.of(marker);
        if (tree.isEmpty()) return 0;
        Set<Long> seen = new HashSet<>();
        tree.remember(seen);
        if (graceMillis > 0 && !tree.others.isEmpty()) {
            for (Proc process : tree.others) signal(process, SIGTERM);
            long until = kernel.now() + graceMillis;
            while (kernel.now() < until) {
                tree = Tree.of(marker);
                tree.remember(seen);
                if (tree.others.isEmpty()) break;
                kernel.sleep(100);
            }
        }
        for (int round = 0; round < TASK_ROUNDS; round++) {
            tree = freeze(marker);
            tree.remember(seen);
            if (tree.others.isEmpty()) break;
            for (Proc process : tree.others) signal(process, SIGKILL);
            kernel.sleep(200);
        }
        // The keeper is the task's anchor and the kernel's witness: it exits by itself, with the adapter's status, when wait4 says it has no child left, and that
        // counts a child that /proc hides from this scan too (hidepid hides a process that turned dumpability off). So it is never killed: killing it would
        // re-parent such a child out of the task and the next scan would call the task gone. Once no other member is visible the stop waits for the keeper to
        // leave; one that does not leave in time has a child we cannot see or reach, is reported as a survivor, and the quarantine retries.
        tree = Tree.of(marker);
        tree.remember(seen);
        if (tree.others.isEmpty()) {
            long until = kernel.now() + KEEPER_EXIT_MILLIS;
            do {
                kernel.sleep(50);
                tree = Tree.of(marker);
            } while (!tree.keepers.isEmpty() && tree.others.isEmpty() && !(keeperDone != null && keeperLeftByItsOwnRule(keeperDone)) && kernel.now() < until);
            tree.remember(seen);
        }
        int stopped = seen.size();
        boolean proven = keeperDone != null && keeperLeftByItsOwnRule(keeperDone); // the keeper said wait4 found no child: it may still be draining a stream, which is not the task
        for (Proc left : tree.all()) {
            if (proven && tree.keepers.contains(left)) continue;
            survivors.add(left.pid);
            if (seen.contains(left.key())) stopped--;
        }
        return stopped;
    }

    /** The pids of the live processes of this task (its marked processes, what is below them and its keeper). */
    public static List<Integer> taskProcesses(String marker) {
        List<Integer> pids = new ArrayList<>();
        for (Proc process : Tree.of(marker).all()) pids.add(process.pid);
        return pids;
    }

    /**
     * SIGSTOPs every member of the task except the keeper, and scans again until a scan finds all of them stopped (or the scans run
     * out): the tree of that last scan. A stopped process forks nothing, so a tree seen fully stopped has no member that is missing from it.
     */
    private static Tree freeze(String marker) {
        Tree tree = Tree.of(marker);
        for (int scan = 0; scan < FREEZE_SCANS && !tree.others.isEmpty(); scan++) {
            boolean running = false;
            for (Proc process : tree.others) if (!process.stopped()) { running = true; signal(process, SIGSTOP); }
            if (!running) break;
            kernel().sleep(10);
            tree = Tree.of(marker);
        }
        return tree;
    }

    /** One live process of this UID at the time of a scan. */
    private static final class Proc {
        final int pid, ppid;
        /** Field 22 of /proc/pid/stat: with the pid, the process's identity (a pid is reused, the pair is not, within one boot). */
        final long start;
        final char state;
        final boolean marked;

        Proc(int pid, int ppid, long start, char state, boolean marked) {
            this.pid = pid; this.ppid = ppid; this.start = start; this.state = state; this.marked = marked;
        }

        boolean stopped() { return state == 'T' || state == 't'; }

        long key() { return (start << 22) ^ pid; }
    }

    /** What a scan says about one task: its keepers (marked, child of the app) and the rest of its members. */
    private static final class Tree {
        final List<Proc> keepers = new ArrayList<>(), others = new ArrayList<>();

        boolean isEmpty() { return keepers.isEmpty() && others.isEmpty(); }

        List<Proc> all() {
            List<Proc> all = new ArrayList<>(keepers);
            all.addAll(others);
            return all;
        }

        void remember(Set<Long> seen) { for (Proc process : all()) seen.add(process.key()); }

        static Tree of(String marker) {
            int self = kernel().self();
            List<Proc> processes = scan(marker);
            Map<Integer, List<Proc>> children = new HashMap<>();
            for (Proc process : processes) {
                List<Proc> list = children.get(process.ppid);
                if (list == null) children.put(process.ppid, list = new ArrayList<>());
                list.add(process);
            }
            Set<Integer> members = new HashSet<>();
            Deque<Proc> queue = new ArrayDeque<>();
            for (Proc process : processes) if (process.marked && members.add(process.pid)) queue.add(process);
            while (!queue.isEmpty()) {
                List<Proc> below = children.get(queue.poll().pid);
                if (below != null) for (Proc child : below) if (members.add(child.pid)) queue.add(child);
            }
            Tree tree = new Tree();
            for (Proc process : processes) {
                if (!members.contains(process.pid)) continue;
                (process.marked && process.ppid == self ? tree.keepers : tree.others).add(process);
            }
            return tree;
        }
    }

    /** Every live (non-zombie) process of this UID except this one, with its parent, start time and whether its environment holds MARKER=marker. */
    private static List<Proc> scan(String marker) {
        byte[] entry = (MARKER + "=" + marker + "\0").getBytes(StandardCharsets.UTF_8);
        List<Proc> processes = new ArrayList<>();
        for (int pid : appProcesses()) {
            try {
                String[] stat = statFields(pid);
                if (stat == null) continue;
                boolean marked;
                try {
                    // environ is readable for the same UID; a process that exited meanwhile throws and is skipped.
                    marked = contains(LabFiles.readLimited(new File("/proc/" + pid + "/environ"), 1 << 20), entry);
                } catch (Exception unreadable) { // a process that is exiting; one that cannot be read may still be below a marked one
                    marked = false;
                }
                processes.add(new Proc(pid, Integer.parseInt(stat[1]), Long.parseLong(stat[19]), stat[0].charAt(0), marked));
            } catch (Exception gone) { }
        }
        return processes;
    }

    /** The fields of /proc/pid/stat from the state (field 3) on, or null if the process is gone. The parenthesised name may hold spaces. */
    private static String[] statFields(int pid) {
        try {
            String stat = new String(LabFiles.readLimited(new File("/proc/" + pid + "/stat"), 4096), StandardCharsets.US_ASCII);
            String[] fields = stat.substring(stat.lastIndexOf(')') + 2).trim().split(" ");
            return fields.length > 19 ? fields : null;
        } catch (Exception gone) {
            return null;
        }
    }

    /** True if the process's real uid (the Uid line of /proc/pid/status) is uid: a process that turned dumpability off has a root-owned /proc directory but is still ours. */
    private static boolean realUid(File proc, int uid) {
        try {
            for (String line : new String(LabFiles.readLimited(new File(proc, "status"), 8192), StandardCharsets.US_ASCII).split("\n")) {
                if (line.startsWith("Uid:")) return Integer.parseInt(line.substring(4).trim().split("\\s+")[0]) == uid;
            }
        } catch (Exception unreadable) { }
        return false;
    }

    /**
     * Signals the process, but only if its start time is still the scanned one: a pid that was reused is left alone. The check and the signal are two calls, so a
     * process that exits and whose pid is reused in the microseconds between them could still be hit; Android 11 refuses pidfd_send_signal to apps (seccomp), so the
     * exact stop narrows this race and does not close it (docs/ACP.md 9.6).
     */
    private static boolean signal(Proc process, int signal) {
        try {
            String[] stat = statFields(process.pid);
            if (stat == null || Long.parseLong(stat[19]) != process.start) return false;
            kernel().kill(process.pid, signal);
            return true;
        } catch (Exception gone) {
            return false;
        }
    }

    // --- the UID-wide stops: only where nothing else runs ------------------------------------------------------------------------

    /**
     * Stops one session in four steps (backlog §9.2): SIGTERM to every process carrying MARKER=session and to its process
     * group; after graceMillis (none if 0), SIGSTOP then SIGKILL to the same, so nothing forks while its group is killed;
     * then sweep /proc for the marker again and repeat, up to ten rounds. session null matches any marker (the startup
     * sweep, §9.3). Returns how many marked processes were stopped; those still alive at the end are added to survivors.
     * The app's own process group is never signalled. Jobs, sign-ins and lab runs end this way (they run alone); an ACP task ends
     * with stopTask.
     */
    public static int stopSession(String session, long graceMillis, List<Integer> survivors) {
        List<int[]> found = markedProcesses(session);
        if (found.isEmpty()) return 0;
        Set<Integer> seen = new LinkedHashSet<>();
        for (int[] process : found) seen.add(process[0]);
        if (graceMillis > 0) {
            signalTree(found, SIGTERM);
            long until = kernel().now() + graceMillis;
            while (kernel().now() < until && !markedProcesses(session).isEmpty()) kernel().sleep(100);
        }
        for (int round = 0; round < 10; round++) {
            List<int[]> left = markedProcesses(session);
            if (left.isEmpty()) break;
            for (int[] process : left) seen.add(process[0]);
            signalTree(left, SIGSTOP);
            signalTree(left, SIGKILL);
            kernel().sleep(200);
        }
        int stopped = seen.size();
        for (int[] process : markedProcesses(session)) {
            survivors.add(process[0]);
            if (seen.contains(process[0])) stopped--;
        }
        return stopped;
    }

    /** {pid, process group} of every live app-UID process whose environment holds MARKER=session (any value if null). */
    public static List<int[]> markedProcesses(String session) {
        byte[] entry = (MARKER + "=" + (session == null ? "" : session + "\0")).getBytes(StandardCharsets.UTF_8);
        List<int[]> marked = new ArrayList<>();
        for (int pid : appProcesses()) {
            try {
                // environ is readable for the same UID; a process that exited meanwhile throws and is skipped.
                byte[] environ = LabFiles.readLimited(new File("/proc/" + pid + "/environ"), 1 << 20);
                if (contains(environ, entry)) marked.add(new int[] {pid, processGroup(pid)});
            } catch (Exception ignored) { }
        }
        return marked;
    }

    /**
     * SIGTERM, then SIGKILL after 3 s (up to ten rounds, then one last one). Returns how many of the processes found
     * were stopped. Survivors are processes still alive after the last SIGKILL, including any forked during the sweep.
     * This stops every process of the UID: call it only where no task, job or sign-in can be running or start (the startup sweep, the
     * start of a job, sign-in or lab run under the device reservation, the end of one of those).
     */
    public static int stopAppProcesses(List<Integer> survivors) {
        List<Integer> found = appProcesses();
        if (found.isEmpty()) return 0;
        signal(found, SIGTERM);
        long until = kernel().now() + 3000;
        while (kernel().now() < until && !appProcesses().isEmpty()) kernel().sleep(100);
        for (int round = 0; round < 10; round++) {
            List<Integer> left = appProcesses();
            if (left.isEmpty()) break;
            signal(left, SIGKILL);
            kernel().sleep(200);
        }
        // Anything here was forked after the last round or outlived ten SIGKILLs: one more SIGKILL. Whatever is alive
        // after it is a survivor, including a process forked between this scan and that signal (PR #6 review round 1).
        List<Integer> left = appProcesses();
        if (!left.isEmpty()) {
            signal(left, SIGKILL);
            kernel().sleep(200);
            survivors.addAll(appProcesses());
        }
        int stopped = 0;
        for (int pid : found) if (!survivors.contains(pid)) stopped++;
        return stopped;
    }

    /** Live (non-zombie) processes owned by this UID, excluding this app process. */
    public static List<Integer> appProcesses() {
        List<Integer> pids = new ArrayList<>();
        int self = kernel().self(), uid = kernel().uid();
        File[] entries = new File("/proc").listFiles();
        if (entries != null) for (File entry : entries) {
            String name = entry.getName();
            if (!name.matches("[0-9]+") || Integer.parseInt(name) == self) continue;
            try {
                if (kernel().ownerOf(Integer.parseInt(name)) != uid && !realUid(entry, uid)) continue; // a non-dumpable process of ours has a root-owned /proc directory
                String stat = new String(LabFiles.readLimited(new File(entry, "stat"), 4096), StandardCharsets.US_ASCII);
                int close = stat.lastIndexOf(')');
                if (close > 0 && close + 2 < stat.length() && stat.charAt(close + 2) == 'Z') continue;
                pids.add(Integer.parseInt(name));
            } catch (Exception ignored) { } // exited while we looked
        }
        return pids;
    }

    private static void signal(List<Integer> pids, int signal) {
        for (int pid : pids) try { kernel().kill(pid, signal); } catch (Exception ignored) { }
    }

    /** Signals each process and each distinct process group among them, except the app's own group. */
    private static void signalTree(List<int[]> processes, int signal) {
        // Processes the app starts without the launcher (verifier tools) share the app's group; if that group cannot be
        // read, signal processes only.
        int own = processGroup(kernel().self());
        Set<Integer> groups = new LinkedHashSet<>();
        for (int[] process : processes) {
            if (own > 0 && process[1] > 1 && process[1] != own) groups.add(process[1]);
            try { kernel().kill(process[0], signal); } catch (Exception ignored) { }
        }
        for (int group : groups) try { kernel().kill(-group, signal); } catch (Exception ignored) { }
    }

    /** Field 5 of /proc/<pid>/stat, after the parenthesised command name; -1 if unknown. */
    private static int processGroup(int pid) {
        try {
            String stat = new String(LabFiles.readLimited(new File("/proc/" + pid + "/stat"), 4096), StandardCharsets.US_ASCII);
            String[] fields = stat.substring(stat.lastIndexOf(')') + 2).split(" ");
            return Integer.parseInt(fields[2]);
        } catch (Exception error) {
            return -1;
        }
    }

    /** True if entry occurs in environ at the start of a NUL-separated variable. */
    private static boolean contains(byte[] environ, byte[] entry) {
        // The last variable may lack its terminating NUL.
        if (environ.length > 0 && environ[environ.length - 1] != 0) environ = Arrays.copyOf(environ, environ.length + 1);
        outer:
        for (int i = 0; i + entry.length <= environ.length; i++) {
            if (i > 0 && environ[i - 1] != 0) continue;
            for (int j = 0; j < entry.length; j++) if (environ[i + j] != entry[j]) continue outer;
            return true;
        }
        return false;
    }
}
