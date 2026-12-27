package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.function.LongSupplier;

/**
 * Plain-JVM checks of LinuxModeWatch (no Android needed): its state machine on a fake clock, and its probe against stub
 * servers on loopback: agentd's 401, a 200, a 503, an answer that is not HTTP, a refused connection, a connection that is
 * reset, one that is closed without an answer, one that never answers and one that trickles. Prints one line per failed
 * check and "linux-mode-watch-check: N/M passed"; the exit code is 1 if any failed. Run by tests/test_linux_mode_watch.py.
 */
public final class LinuxModeWatchCheck {
    private static int passed, total;
    private static final long[] NOW = {1_000_000L};
    private static final LongSupplier CLOCK = new LongSupplier() { @Override public long getAsLong() { return NOW[0]; } };

    public static void main(String[] args) throws Exception {
        statusLines();
        machine();
        persisted();
        failedPost();
        probes();
        outageOnTheSchedule();
        System.out.println("linux-mode-watch-check: " + passed + "/" + total + " passed");
        System.exit(passed == total ? 0 : 1);
    }

    private static void check(String name, boolean ok) {
        total++;
        if (ok) passed++;
        else System.out.println("FAIL " + name);
    }

    // --- Status lines ---

    private static void statusLines() {
        check("401 is reachable", LinuxModeWatch.statusIsReachable("HTTP/1.0 401 Unauthorized"));
        check("401 with HTTP/1.1 and a CR", LinuxModeWatch.statusIsReachable("HTTP/1.1 401\r"));
        check("200 is reachable", LinuxModeWatch.statusIsReachable("HTTP/1.0 200 OK"));
        check("503 is not", !LinuxModeWatch.statusIsReachable("HTTP/1.0 503 Service Unavailable"));
        check("404 is not", !LinuxModeWatch.statusIsReachable("HTTP/1.0 404 Not Found"));
        check("4010 is not", !LinuxModeWatch.statusIsReachable("HTTP/1.0 4010 x"));
        check("not HTTP is not", !LinuxModeWatch.statusIsReachable("SSH-2.0-OpenSSH_9.2"));
        check("empty is not", !LinuxModeWatch.statusIsReachable(""));
        check("truncated is not", !LinuxModeWatch.statusIsReachable("HTTP/1.0 40"));
    }

    // --- The state machine ---

    private static LinuxModeWatch fresh(boolean on, long lastBoot, long boot) { return fresh(on, lastBoot, boot, LinuxModeWatch.Notice.NONE); }

    private static LinuxModeWatch fresh(boolean on, long lastBoot, long boot, LinuxModeWatch.Notice announced) {
        NOW[0] = 1_000_000L;
        LinuxModeWatch watch = new LinuxModeWatch(CLOCK, on, lastBoot, announced);
        watch.boot(boot);
        return watch;
    }

    private static void machine() {
        // Off: nothing is recorded, nothing is posted.
        LinuxModeWatch watch = fresh(false, -1, 5);
        check("off: state", watch.state() == LinuxModeWatch.State.OFF);
        check("off: a failure does nothing", watch.record(false) == LinuxModeWatch.Act.NONE && watch.failures() == 0);
        check("off: a success does nothing", watch.record(true) == LinuxModeWatch.Act.NONE && watch.state() == LinuxModeWatch.State.OFF);
        watch.reset();
        check("off: reset leaves it off", watch.state() == LinuxModeWatch.State.OFF);

        // Turned on, never reachable: the second failure posts the "never" notice, once.
        watch.enable();
        check("on: unknown", watch.state() == LinuxModeWatch.State.UNKNOWN && watch.failures() == 0);
        check("on: first probe is steady", watch.nextDelayMs() == LinuxModeWatch.INTERVAL_MS);
        check("one failure: no notice", watch.record(false) == LinuxModeWatch.Act.NONE);
        check("one failure: state still unknown", watch.state() == LinuxModeWatch.State.UNKNOWN && watch.failures() == 1);
        check("one failure: retry soon", watch.nextDelayMs() == LinuxModeWatch.RETRY_MS);
        check("two failures: post", watch.record(false) == LinuxModeWatch.Act.POST);
        check("two failures: unreachable", watch.state() == LinuxModeWatch.State.UNREACHABLE && watch.failures() == 2);
        check("never reachable wording", watch.notice() == LinuxModeWatch.Notice.NEVER_REACHABLE);
        check("unreachable: keeps retrying soon", watch.nextDelayMs() == LinuxModeWatch.RETRY_MS);
        for (int i = 0; i < 20; i++) {
            if (watch.record(false) != LinuxModeWatch.Act.NONE) { check("no storm: the same outage posts once", false); break; }
        }
        check("no storm: failures keep counting", watch.failures() == 22);

        // Recovery clears; a later outage in the same boot says "stopped".
        NOW[0] += 40_000;
        check("recovery clears", watch.record(true) == LinuxModeWatch.Act.CLEAR);
        check("recovery: reachable, since now", watch.state() == LinuxModeWatch.State.REACHABLE && watch.since() == NOW[0] && watch.failures() == 0);
        check("recovery: steady again", watch.nextDelayMs() == LinuxModeWatch.INTERVAL_MS);
        check("recovery remembers this boot", watch.lastReachableBoot() == 5);
        check("answering again does nothing", watch.record(true) == LinuxModeWatch.Act.NONE);
        long reachableSince = watch.since();
        NOW[0] += 300_000;
        check("one blip: no notice", watch.record(false) == LinuxModeWatch.Act.NONE);
        check("one blip: still reachable, since unchanged", watch.state() == LinuxModeWatch.State.REACHABLE && watch.since() == reachableSince);
        check("one blip: the next probe comes soon", watch.nextDelayMs() == LinuxModeWatch.RETRY_MS);
        check("blip over: nothing to clear", watch.record(true) == LinuxModeWatch.Act.NONE && watch.failures() == 0);
        watch.record(false);
        check("two failures after reachable: post", watch.record(false) == LinuxModeWatch.Act.POST);
        check("stopped wording", watch.notice() == LinuxModeWatch.Notice.STOPPED);
        check("swiped away: not posted again", watch.record(false) == LinuxModeWatch.Act.NONE);
        check("second outage clears too", watch.record(true) == LinuxModeWatch.Act.CLEAR);
        watch.record(false);
        check("second outage posts again", watch.record(false) == LinuxModeWatch.Act.POST);

        // The service goes down and comes up again during an outage: no second notice; an answer clears it.
        watch.reset();
        check("reset: unknown", watch.state() == LinuxModeWatch.State.UNKNOWN && watch.failures() == 0);
        watch.record(false);
        check("reset during an outage: no repost", watch.record(false) == LinuxModeWatch.Act.NONE && watch.state() == LinuxModeWatch.State.UNREACHABLE);
        check("reset keeps what was last reached", watch.notice() == LinuxModeWatch.Notice.STOPPED);

        // After a restart of the phone: reachable before, not since.
        watch = fresh(true, 7, 8);
        watch.record(false);
        check("restarted: post", watch.record(false) == LinuxModeWatch.Act.POST);
        check("restarted wording", watch.notice() == LinuxModeWatch.Notice.NOT_RUNNING);
        check("restarted: the VM starts, cleared", watch.record(true) == LinuxModeWatch.Act.CLEAR && watch.lastReachableBoot() == 8);

        // A new process of the app after an outage: the first answer clears a notice the old process posted.
        watch = fresh(true, 8, 8);
        check("new process: first answer clears", watch.record(true) == LinuxModeWatch.Act.CLEAR);

        // Boot count unreadable: an answer still counts as "was reachable" (never -1), and the wording is "stopped".
        watch = fresh(true, -1, -1);
        watch.record(true);
        watch.record(false);
        watch.record(false);
        check("unreadable boot count: stopped, not never", watch.notice() == LinuxModeWatch.Notice.STOPPED && watch.lastReachableBoot() == 0);

        // Turning the switch on again starts "since you turned it on" over; turning it off forgets everything.
        watch.enable();
        watch.record(false);
        check("enable again: never reachable, posted again", watch.record(false) == LinuxModeWatch.Act.POST && watch.notice() == LinuxModeWatch.Notice.NEVER_REACHABLE);
        watch.disable();
        check("disable: off, nothing remembered", watch.state() == LinuxModeWatch.State.OFF && watch.failures() == 0 && watch.lastReachableBoot() == -1
            && watch.notice() == LinuxModeWatch.Notice.NONE);
        check("disable: results ignored", watch.record(false) == LinuxModeWatch.Act.NONE && watch.record(true) == LinuxModeWatch.Act.NONE);
        check("state text", LinuxModeWatch.State.UNREACHABLE.text().equals("unreachable") && LinuxModeWatch.State.OFF.text().equals("off"));
    }

    /** LinuxMode stores lastReachableBoot() and announced(); a new object built over them carries on where the old one was. */
    private static void persisted() {
        LinuxModeWatch first = fresh(true, -1, 5, LinuxModeWatch.Notice.NONE);
        first.record(true);
        first.record(false);
        check("persisted: the outage is announced", first.record(false) == LinuxModeWatch.Act.POST);
        long storedBoot = first.lastReachableBoot();
        LinuxModeWatch.Notice stored = first.announced();
        check("persisted: what is stored", storedBoot == 5 && stored == LinuxModeWatch.Notice.STOPPED);

        // The process died during the outage (the owner may have dismissed the notice): the new one must not announce it again.
        LinuxModeWatch second = fresh(true, storedBoot, 5, stored);
        second.record(false);
        check("persisted: a new process does not announce the same outage again", second.record(false) == LinuxModeWatch.Act.NONE && second.state() == LinuxModeWatch.State.UNREACHABLE);
        check("persisted: the wording is still stopped", second.notice() == LinuxModeWatch.Notice.STOPPED);
        check("persisted: an answer clears it", second.record(true) == LinuxModeWatch.Act.CLEAR && second.announced() == LinuxModeWatch.Notice.NONE);

        // Stored after the recovery, the next outage is announced again.
        LinuxModeWatch third = fresh(true, second.lastReachableBoot(), 5, second.announced());
        third.record(false);
        check("persisted: a later outage is announced", third.record(false) == LinuxModeWatch.Act.POST);

        // A new process whose first answer comes after the outage ended removes the old notice.
        check("persisted: the first answer clears a stored announcement", fresh(true, 5, 5, LinuxModeWatch.Notice.STOPPED).record(true) == LinuxModeWatch.Act.CLEAR);

        // The same outage continuing over a restart of the phone is not announced again with the other wording.
        LinuxModeWatch rebooted = fresh(true, 5, 6, LinuxModeWatch.Notice.STOPPED);
        rebooted.record(false);
        check("persisted: an outage announced before a restart stays announced", rebooted.record(false) == LinuxModeWatch.Act.NONE && rebooted.notice() == LinuxModeWatch.Notice.NOT_RUNNING);

        // A stored announcement does not outlive the switch.
        check("persisted: nothing is announced while the switch is off", fresh(false, -1, 5, LinuxModeWatch.Notice.STOPPED).announced() == LinuxModeWatch.Notice.NONE);
        LinuxModeWatch again = fresh(true, 5, 5, LinuxModeWatch.Notice.STOPPED);
        again.enable();
        check("persisted: turning the switch on again forgets it", again.announced() == LinuxModeWatch.Notice.NONE);
        again.disable();
        check("persisted: turning the switch off forgets it", again.announced() == LinuxModeWatch.Notice.NONE);
    }

    /** The notice could not be shown (notifications off, channel blocked, notify() threw): LinuxMode retracts, so the outage is not announced or stored, and each later failed probe asks again. */
    private static void failedPost() {
        LinuxModeWatch watch = fresh(true, -1, 5, LinuxModeWatch.Notice.NONE);
        watch.record(true);
        watch.record(false);
        check("failed post: asked to post", watch.record(false) == LinuxModeWatch.Act.POST);
        watch.retract();
        check("failed post: not announced, so nothing is stored", watch.announced() == LinuxModeWatch.Notice.NONE);
        check("failed post: the outage stays pending and is asked again", watch.record(false) == LinuxModeWatch.Act.POST && watch.state() == LinuxModeWatch.State.UNREACHABLE);
        watch.retract();
        check("failed post: asked again at every probe", watch.record(false) == LinuxModeWatch.Act.POST);
        // Notifications work now: the post succeeds (no retract), the outage is announced and stored.
        check("later post works: announced", watch.announced() == LinuxModeWatch.Notice.STOPPED);
        check("later post works: not asked again", watch.record(false) == LinuxModeWatch.Act.NONE);

        // The owner dismissed that notice: a new process over the stored announcement does not post it again.
        LinuxModeWatch dismissed = fresh(true, 5, 5, watch.announced());
        dismissed.record(false);
        check("dismissed notice: not posted again after a restart", dismissed.record(false) == LinuxModeWatch.Act.NONE);

        // A new process after failed posts has nothing stored, so it asks again.
        LinuxModeWatch restarted = fresh(true, 5, 5, LinuxModeWatch.Notice.NONE);
        restarted.record(false);
        check("restart after a failed post: asked to post", restarted.record(false) == LinuxModeWatch.Act.POST);
        restarted.retract();

        // The outage ends while posts keep failing: the answer clears, and the next outage is asked about.
        check("failed post, then recovery: cleared", restarted.record(true) == LinuxModeWatch.Act.CLEAR);
        restarted.record(false);
        check("failed post, then recovery: a later outage is asked about", restarted.record(false) == LinuxModeWatch.Act.POST);
    }

    // --- The probe against stub servers ---

    /** A loopback server: what it does with each connection is `mode`. Counts connections and keeps the last request. */
    private static final class Stub {
        final ServerSocket server;
        final String mode;
        volatile String lastRequest = "";
        volatile int connections;
        final List<Socket> held = new ArrayList<>();

        Stub(String mode) throws IOException {
            this.mode = mode;
            server = new ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"));
            Thread thread = new Thread(new Runnable() { @Override public void run() { serve(); } }, "stub-" + mode);
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return server.getLocalPort(); }

        private void serve() {
            try {
                while (true) {
                    final Socket socket = server.accept();
                    connections++;
                    Thread handler = new Thread(new Runnable() { @Override public void run() { handle(socket); } }, "stub-conn");
                    handler.setDaemon(true);
                    handler.start();
                }
            } catch (IOException closed) { }
        }

        private void handle(Socket socket) {
            try {
                if (mode.equals("reset")) {
                    socket.setSoLinger(true, 0);
                    socket.close();
                    return;
                }
                StringBuilder request = new StringBuilder();
                InputStream in = socket.getInputStream();
                while (!request.toString().endsWith("\r\n\r\n")) {
                    int next = in.read();
                    if (next < 0) break;
                    request.append((char) next);
                }
                lastRequest = request.toString();
                OutputStream out = socket.getOutputStream();
                if (mode.startsWith("answer ")) {
                    out.write((mode.substring(7) + "\r\nContent-Length: 0\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                    out.flush();
                } else if (mode.equals("close")) {
                    // Closes with no answer: the forwarder is up and the VM or agentd is not.
                } else if (mode.equals("hang")) {
                    synchronized (held) { held.add(socket); }
                    return;
                } else if (mode.equals("trickle")) {
                    byte[] bytes = "HTTP/1.0 401 Unauthorized\r\n".getBytes(StandardCharsets.US_ASCII);
                    for (byte b : bytes) { out.write(b); out.flush(); Thread.sleep(300); }
                }
                socket.close();
            } catch (IOException | InterruptedException ignored) { }
        }

        void close() throws IOException {
            server.close();
            synchronized (held) { for (Socket socket : held) socket.close(); }
        }
    }

    private static boolean probe(int port, int timeoutMs) { return LinuxModeWatch.answers("127.0.0.1", port, timeoutMs); }

    private static void probes() throws Exception {
        Stub unauthorized = new Stub("answer HTTP/1.0 401 Unauthorized");
        check("probe: agentd's 401 is reachable", probe(unauthorized.port(), 2000));
        check("probe: sends GET /v1/health", unauthorized.lastRequest.startsWith("GET /v1/health HTTP/1.0\r\n"));
        check("probe: sends no credentials", !unauthorized.lastRequest.toLowerCase().contains("authorization"));
        unauthorized.close();

        Stub ok = new Stub("answer HTTP/1.1 200 OK");
        check("probe: 200 is reachable", probe(ok.port(), 2000));
        ok.close();
        Stub unavailable = new Stub("answer HTTP/1.0 503 Service Unavailable");
        check("probe: 503 is not reachable", !probe(unavailable.port(), 2000));
        unavailable.close();
        Stub other = new Stub("answer SSH-2.0-OpenSSH_9.2");
        check("probe: not HTTP is not reachable", !probe(other.port(), 2000));
        other.close();

        Socket refused = refusingPort();
        int gone = refused.getLocalPort();
        long start = System.nanoTime();
        check("probe: refused is not reachable", !probe(gone, 2000));
        check("probe: refused is quick", (System.nanoTime() - start) / 1_000_000 < 1500);
        refused.close();

        Stub reset = new Stub("reset");
        check("probe: reset is not reachable", !probe(reset.port(), 2000));
        reset.close();
        Stub closed = new Stub("close");
        check("probe: closed with no answer is not reachable", !probe(closed.port(), 2000));
        closed.close();

        Stub hang = new Stub("hang");
        start = System.nanoTime();
        boolean answered = probe(hang.port(), 800);
        long took = (System.nanoTime() - start) / 1_000_000;
        check("probe: a hang is not reachable", !answered);
        check("probe: a hang ends at the deadline", took >= 700 && took < 3000);
        hang.close();

        Stub trickle = new Stub("trickle");
        start = System.nanoTime();
        answered = probe(trickle.port(), 1000);
        took = (System.nanoTime() - start) / 1_000_000;
        check("probe: a trickle is cut off at the deadline", !answered && took < 3000);
        trickle.close();

        // stop() cancels the probe in flight: it ends at once, and a probe cancelled before it starts never connects.
        final Stub quiet = new Stub("hang");
        final LinuxModeWatch.Cancel cancel = new LinuxModeWatch.Cancel();
        final boolean[] result = {true};
        Thread prober = new Thread(new Runnable() { @Override public void run() {
            result[0] = LinuxModeWatch.answers("127.0.0.1", quiet.port(), 10_000, cancel);
        } }, "prober");
        prober.start();
        Thread.sleep(300);
        start = System.nanoTime();
        cancel.cancel();
        prober.join(3000);
        took = (System.nanoTime() - start) / 1_000_000;
        check("cancel: a probe in flight ends at once", !prober.isAlive() && !result[0] && took < 1500);
        int connected = quiet.connections;
        check("cancel: a cancelled probe never connects", !LinuxModeWatch.answers("127.0.0.1", quiet.port(), 2000, cancel));
        Thread.sleep(200);
        check("cancel: no connection was made", quiet.connections == connected);
        quiet.close();
    }

    // --- Outage and recovery on the schedule, with the real probe ---

    /** The loop LinuxMode runs, on a fake clock: probe, record, wait nextDelayMs. The outage starts right after a good probe (the worst case). */
    private static void outageOnTheSchedule() throws Exception {
        Stub up = new Stub("answer HTTP/1.0 401 Unauthorized");
        LinuxModeWatch watch = fresh(true, -1, 3);
        LinuxModeWatch.Act act = watch.record(probe(up.port(), 1000));
        check("schedule: first probe reaches it", act == LinuxModeWatch.Act.CLEAR && watch.state() == LinuxModeWatch.State.REACHABLE);
        // The outage: nothing listens on the port the probes now go to. It is a port held by a socket that never listens, not the port
        // `up` just freed, which another process could take and answer on (the probe only needs a host and a port; the watch never sees it).
        up.close();
        Socket outage = refusingPort();
        int port = outage.getLocalPort();
        long outageStart = NOW[0];
        long noticeAfter = -1;
        for (int i = 0; i < 6 && noticeAfter < 0; i++) {
            NOW[0] += watch.nextDelayMs();
            if (watch.record(probe(port, 1000)) == LinuxModeWatch.Act.POST) noticeAfter = NOW[0] - outageStart;
        }
        check("schedule: notice within one interval plus one retry", noticeAfter > 0 && noticeAfter <= LinuxModeWatch.INTERVAL_MS + LinuxModeWatch.RETRY_MS);
        check("schedule: the wording is stopped", watch.notice() == LinuxModeWatch.Notice.STOPPED);
        outage.close();

        // Linux mode comes back (the forwarder and agentd restarted): cleared within one retry.
        final ServerSocket again = new ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"));
        Thread thread = new Thread(new Runnable() { @Override public void run() {
            try {
                while (true) {
                    Socket socket = again.accept();
                    InputStream in = socket.getInputStream();
                    StringBuilder request = new StringBuilder();
                    while (!request.toString().endsWith("\r\n\r\n")) { int next = in.read(); if (next < 0) break; request.append((char) next); }
                    socket.getOutputStream().write("HTTP/1.0 401 Unauthorized\r\nContent-Length: 0\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
                    socket.close();
                }
            } catch (IOException closed) { }
        } }, "stub-again");
        thread.setDaemon(true);
        thread.start();
        long recoveryStart = NOW[0];
        NOW[0] += watch.nextDelayMs();
        check("schedule: recovery clears", watch.record(probe(again.getLocalPort(), 1000)) == LinuxModeWatch.Act.CLEAR);
        check("schedule: recovery within one retry", NOW[0] - recoveryStart <= LinuxModeWatch.RETRY_MS);
        again.close();
    }

    /** A loopback port held by a socket that is bound and never listens: a connect is refused, and nobody else can bind it while it is held. */
    private static Socket refusingPort() throws IOException {
        Socket socket = new Socket();
        socket.setReuseAddress(false);
        socket.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0));
        return socket;
    }
}
