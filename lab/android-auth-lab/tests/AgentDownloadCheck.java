package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import com.vokativ.phoneagent.authlab.AgentDownload.Phase;
import com.vokativ.phoneagent.authlab.AgentDownload.State;

/** src/AgentDownload.java with a made-up Play and clock: when the device is held, when it is free again. Prints PASS or FAIL per check (test_agent_parts.py). */
public final class AgentDownloadCheck implements AgentDownload.Host, AgentDownload.Screen {
    static int failures;
    static final List<String> SPLITS = Arrays.asList("host_core", "harness_pi");

    final List<Object[]> timers = new ArrayList<>();
    final List<Phase> shown = new ArrayList<>();
    final AgentDownload download = new AgentDownload(this);
    long now;
    boolean held, here;
    int cancels, asks;

    AgentDownloadCheck() { download.show(this); }

    @Override public void hold() { held = true; }
    @Override public void free() { held = false; }
    @Override public boolean here(List<String> splits) { return here && splits.equals(SPLITS); }
    @Override public void later(Runnable task, long millis) { timers.add(new Object[] {now + millis, task}); }
    @Override public void cancelInstall() { cancels++; }
    @Override public void ask() { asks++; }
    @Override public void changed(State state) { shown.add(state.phase); }

    void play(Phase phase) { download.changed(new State(phase, 0, 0, 0, SPLITS)); }
    Phase last() { return shown.isEmpty() ? null : shown.get(shown.size() - 1); }

    void pass(long millis) {
        long end = now + millis;
        while (true) {
            Object[] next = null;
            for (Object[] timer : timers) if ((Long) timer[0] <= end && (next == null || (Long) timer[0] < (Long) next[0])) next = timer;
            if (next == null) break;
            timers.remove(next);
            now = (Long) next[0];
            ((Runnable) next[1]).run();
        }
        now = end;
    }

    static void check(String name, boolean holds) {
        if (!holds) failures++;
        System.out.println((holds ? "PASS " : "FAIL ") + name);
    }

    public static void main(String[] args) {
        AgentDownloadCheck it = new AgentDownloadCheck();
        boolean always = true;
        for (Phase phase : new Phase[] {Phase.WAITING, Phase.DOWNLOADING, Phase.DOWNLOADING, Phase.INSTALLING, Phase.INSTALLED}) { it.play(phase); always &= it.held; }
        it.pass(10_000);
        check("held from the request until the programs are in place", always && it.held && it.last() == Phase.INSTALLED);
        it.here = true;
        it.pass(AgentDownload.LOOK_MILLIS);
        check("then done and free", !it.held && it.last() == Phase.DONE && it.download.state() == null);

        it = new AgentDownloadCheck();
        it.download.hide(it);
        it.play(Phase.DOWNLOADING);
        it.play(Phase.INSTALLED);
        check("held with the screen closed", it.held);
        it.here = true;
        it.pass(AgentDownload.LOOK_MILLIS);
        check("freed with the screen closed", !it.held && it.shown.isEmpty());

        it = new AgentDownloadCheck();
        it.here = true;
        it.play(Phase.WAITING);
        it.play(Phase.INSTALLED);
        check("in place at once: done is told once, after nothing else", it.shown.equals(Arrays.asList(Phase.WAITING, Phase.DONE)) && !it.held);

        it = new AgentDownloadCheck();
        it.play(Phase.INSTALLED);
        it.pass(AgentDownload.PLACE_MILLIS + 2 * AgentDownload.LOOK_MILLIS);
        check("programs that never come end the wait", !it.held && it.last() == Phase.NOT_PLACED && it.download.state() == null);

        for (Phase end : new Phase[] {Phase.FAILED, Phase.CANCELED}) {
            it = new AgentDownloadCheck();
            it.play(Phase.DOWNLOADING);
            it.play(end);
            check(end + " frees the device", !it.held && it.last() == end);
        }

        it = new AgentDownloadCheck();
        it.play(Phase.DOWNLOADING);
        it.download.cancel();
        it.download.cancel();
        check("a cancel is pending until Play confirms it", it.held && it.last() == Phase.CANCELING && it.cancels == 1 && it.download.state() != null);
        it.pass(AgentDownload.ANSWER_MILLIS);
        check("a cancel without an answer asks Play", it.asks == 1 && it.held);
        it.download.none();
        check("Play knows no download any more: cancelled", !it.held && it.last() == Phase.CANCELED);
        it.pass(10 * AgentDownload.ANSWER_MILLIS);
        check("and nothing is asked after that", it.asks == 1);

        it = new AgentDownloadCheck();
        it.play(Phase.DOWNLOADING);
        it.download.cancel();
        it.play(Phase.INSTALLING);
        check("a cancel that came too late shows the install and stays held", it.held && it.last() == Phase.INSTALLING);
        it.download.cancel();
        check("an install is not cancelled", it.cancels == 1 && it.last() == Phase.INSTALLING);

        it = new AgentDownloadCheck();
        it.play(Phase.CONFIRM);
        it.pass(AgentDownload.CONFIRM_MILLIS - 1000);
        it.play(Phase.CONFIRM);
        check("Play's question holds the device", it.held && it.cancels == 0);
        it.pass(2000);
        check("a question nobody answers is cancelled", it.cancels == 1 && it.last() == Phase.CANCELING);

        it = new AgentDownloadCheck();
        it.play(Phase.CONFIRM);
        it.play(Phase.DOWNLOADING);
        it.pass(2 * AgentDownload.CONFIRM_MILLIS);
        check("an answered one is not", it.cancels == 0 && it.held);

        it = new AgentDownloadCheck();
        it.download.starting();
        check("the app's start holds and asks", it.held && it.asks == 1);
        it.download.none();
        check("no download: free", !it.held);

        it = new AgentDownloadCheck();
        it.download.starting();
        it.play(Phase.DOWNLOADING);
        it.pass(2 * AgentDownload.ANSWER_MILLIS);
        check("a download found at the start stays held", it.held);

        it = new AgentDownloadCheck();
        it.download.starting();
        it.download.unknown();
        it.pass(AgentDownload.ANSWER_MILLIS);
        check("Play could not be asked: still held, asked again", it.held && it.asks == 2);
        it.pass(AgentDownload.SILENT_MILLIS - 2 * AgentDownload.ANSWER_MILLIS);
        check("held while Play stays silent", it.held);
        it.pass(2 * AgentDownload.ANSWER_MILLIS);
        check("given back after a long silence", !it.held);
        int asked = it.asks;
        it.pass(10 * AgentDownload.ANSWER_MILLIS);
        check("and not asked again", it.asks == asked);

        it = new AgentDownloadCheck();
        it.held = true; // ModuleStore.reserve(), its request not sent yet
        it.download.none();
        check("'none' does not take the device from a request on its way", it.held);

        it = new AgentDownloadCheck();
        it.play(Phase.DOWNLOADING);
        it.download.changed(new State(Phase.INSTALLED, 0, 0, 0, new ArrayList<String>()));
        check("an answer without names keeps the request's", it.held && it.download.state().splits.equals(SPLITS));
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
