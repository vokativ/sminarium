package com.vokativ.phoneagent.authlab;

import java.util.Collections;
import java.util.List;

/**
 * The one download of agents this process knows of, whether or not its screen is open. Installing a part moves the folder every agent's programs run from,
 * so the device is held ({@link Host#hold}) from the request until those programs are in the new folder: tasks and jobs wait, a sign-in is told "busy".
 * The device is given back only on a clear answer: the download ended, or Play knows of none. A download the app started is remembered on disk until
 * then, so after a restart it is held again. Play's question and the placing of the files have a time limit; a download can be cancelled; when Play does
 * not answer at all the app keeps asking for {@link #SILENT_MILLIS}. One thread (the app's main thread). No Android classes: tests/AgentDownloadCheck.java runs it.
 */
final class AgentDownload {
    /** The last four end a download: DONE (the programs are in place), CANCELED, FAILED (Play's error) and NOT_PLACED (Play says installed, the programs never came). */
    enum Phase { WAITING, CONFIRM, DOWNLOADING, INSTALLING, INSTALLED, CANCELING, DONE, CANCELED, FAILED, NOT_PLACED }

    static final class State {
        final Phase phase;
        final long done, total;
        /** Play's SplitInstallErrorCode when the phase is FAILED. */
        final int error;
        final List<String> splits;

        State(Phase phase, long done, long total, int error, List<String> splits) {
            this.phase = phase; this.done = done; this.total = total; this.error = error; this.splits = Collections.unmodifiableList(splits);
        }
    }

    interface Screen { void changed(State state); }

    interface Host {
        /** Nothing that needs the device starts until {@link #free}. Both may be called again without effect. */
        void hold();
        void free();
        /** Whether the programs of all these parts are in the library folder. */
        boolean here(List<String> splits);
        void later(Runnable task, long millis);
        void cancelInstall();
        /** Asks Play what runs: {@link #changed}, {@link #none} or {@link #unknown} follows. */
        void ask();
    }

    static final long LOOK_MILLIS = 1500, PLACE_MILLIS = 60_000, CONFIRM_MILLIS = 5 * 60_000, ANSWER_MILLIS = 15_000, SILENT_MILLIS = 30 * 60_000;

    private final Host host;
    private Screen screen;
    private State state; // null: no download
    private boolean unanswered; // since starting(): a download from before the app's start may still run
    private long silent; // how long Play has not answered since starting()
    private int turn; // counts the phases: a timer of an earlier one does nothing

    AgentDownload(Host host) { this.host = host; }

    /** The download that runs now, or null. */
    State state() { return state; }

    void show(Screen now) { screen = now; }
    void hide(Screen gone) { if (screen == gone) screen = null; }

    /** The app started while a download it had asked for was not over: held until Play says what became of it. */
    void starting() {
        unanswered = true;
        silent = 0;
        host.hold();
        host.ask();
        waitForAnswer();
    }

    private void waitForAnswer() {
        host.later(new Runnable() { @Override public void run() {
            if (!unanswered || state != null) return;
            silent += ANSWER_MILLIS;
            if (silent >= SILENT_MILLIS) { unanswered = false; host.free(); return; } // Play is gone: the device cannot stay held for ever
            host.ask();
            waitForAnswer();
        } }, ANSWER_MILLIS);
    }

    /** Play could not be asked (the answer was an error): nothing is known, so nothing changes; the next question is on its way. */
    void unknown() { }

    /** Play knows of no running download. */
    void none() {
        boolean release = unanswered && state == null; // otherwise the device is not held, or a request on its way holds it
        unanswered = false;
        if (release) host.free();
        else if (state == null) return;
        else if (state.phase == Phase.CANCELING) changed(new State(Phase.CANCELED, 0, 0, 0, state.splits));
    }

    void cancel() {
        if (state == null || state.phase == Phase.INSTALLING || state.phase == Phase.INSTALLED || state.phase == Phase.CANCELING) return;
        changed(new State(Phase.CANCELING, 0, 0, 0, state.splits)); // still Play's until it says CANCELED
        host.cancelInstall();
        askAgain(turn);
    }

    /** A cancel Play never answers: ask what it does. */
    private void askAgain(final int mine) {
        host.later(new Runnable() { @Override public void run() {
            if (turn != mine) return;
            host.ask();
            if (turn == mine) askAgain(mine);
        } }, ANSWER_MILLIS);
    }

    void changed(State told) {
        State now = told.splits.isEmpty() && state != null ? new State(told.phase, told.done, told.total, told.error, state.splits) : told;
        unanswered = false;
        boolean next = state == null || state.phase != now.phase;
        if (next) turn++;
        switch (now.phase) {
            case DONE: case CANCELED: case FAILED: case NOT_PLACED:
                state = null;
                host.free();
                break;
            case INSTALLED:
                host.hold();
                state = now;
                if (next) look(turn, 0);
                if (state != now) return; // in place at once: look() has told the screen
                break;
            case CONFIRM:
                host.hold();
                state = now;
                if (next) giveUpAsking(turn);
                break;
            default:
                host.hold();
                state = now;
        }
        if (screen != null) screen.changed(now);
    }

    /** Play said "installed": wait until the programs are where Android runs them from. */
    private void look(final int mine, final long waited) {
        if (turn != mine) return;
        if (host.here(state.splits)) { changed(new State(Phase.DONE, 0, 0, 0, state.splits)); return; }
        if (waited >= PLACE_MILLIS) { changed(new State(Phase.NOT_PLACED, 0, 0, 0, state.splits)); return; }
        host.later(new Runnable() { @Override public void run() { look(mine, waited + LOOK_MILLIS); } }, LOOK_MILLIS);
    }

    /** Nobody answers Play's question: the device must not stay held for it. */
    private void giveUpAsking(final int mine) {
        host.later(new Runnable() { @Override public void run() { if (turn == mine) cancel(); } }, CONFIRM_MILLIS);
    }
}
