package com.vokativ.phoneagent.authlab;

/**
 * How Antigravity's sign-in ends (issue #118, R3-03). The sign-in is `agy acp --login` (agy 1.5.x: it prints a link, takes the pasted code and
 * leaves by itself; agy 1.4.12's TUI did not exit after a sign-in, which kept the whole device "busy" until the time limit). This class stays as the
 * backstop for an agy that does not leave. The sign-in is over when agy has written its sign-in file (existence and time only; the file is never
 * read): SessionRunner asks this class every turn of its loop, with the file's modification time, and does what it answers: Ctrl-C twice, one
 * and a half seconds apart (the way a person leaves agy), then, if agy is still there after eight seconds, stop the session's processes.
 * The sign-in counts as done in all three cases (SessionRunner stores {@code login_done}; LoginFlows.settle lets it override a non-zero exit).
 *
 * The state machine is plain Java that takes the clock and the file time as arguments, so the workstation runs it with invented times
 * (tests/AgyLoginCheck.java) and tests/StubLogins.java drives the same class with a fake harness that also stays open.
 */
final class AgyLogin {
    /** The sign-in file's place under the harness's home (agy 1.4.12; checked on the tablet on 12 November 2026: it is written when the code is accepted). */
    static final String TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token";
    /** Ctrl-C as the terminal sends it. */
    static final String INTERRUPT = "\u0003";
    /** The file must stand this long unchanged before agy is told to leave: a file still being written is not done. */
    static final long SETTLE_MILLIS = 1500;
    /** The second Ctrl-C, after the first (agy asks for a second one before it quits). */
    static final long AGAIN_MILLIS = 1500;
    /** After this long agy is stopped by the session instead (its processes are swept). */
    static final long STOP_MILLIS = 8000;

    enum Step { WAIT, INTERRUPT, STOP }

    private final long since, baseline, settle, again, stop;
    private volatile long doneAt = -1, settledAt = -1;
    private int interrupts;
    private boolean stopped;

    /**
     * since: wall-clock milliseconds before which a file belongs to an earlier sign-in (the session's start, less a little for the file system's
     * clock). baseline: the file's time just before agy starts (0 when there is none), taken after the vault has put back an earlier sign-in, so a
     * file the vault restored a moment ago (a fresh time, PR #123 fix-check review P1) is not mistaken for agy's own.
     */
    AgyLogin(long since, long baseline) { this(since, baseline, SETTLE_MILLIS, AGAIN_MILLIS, STOP_MILLIS); }

    AgyLogin(long since, long baseline, long settle, long again, long stop) {
        this.since = since; this.baseline = baseline; this.settle = settle; this.again = again; this.stop = stop;
    }

    /**
     * True when agy wrote the sign-in file in this session: {@code modified} (its time in milliseconds, 0 when it does not exist) is not older than
     * {@code since} and differs from {@code baseline}, the time it had when agy started.
     */
    static boolean written(long modified, long since, long baseline) { return modified > 0 && modified >= since && modified != baseline; }

    /** The sign-in is over: agy has accepted the code and written its file (what follows is agy leaving, or being sent away). */
    boolean done() { return settledAt >= 0; }

    /**
     * What to do now. {@code now} and {@code modified} are wall-clock milliseconds; each INTERRUPT and the one STOP are answered once.
     */
    Step next(long now, long modified) {
        if (doneAt < 0) {
            if (!written(modified, since, baseline) || now - modified < settle) return Step.WAIT;
            if (settledAt < 0) settledAt = now;
            doneAt = now;
            interrupts = 1;
            return Step.INTERRUPT;
        }
        if (interrupts < 2 && now - doneAt >= again) {
            interrupts = 2;
            return Step.INTERRUPT;
        }
        if (!stopped && now - doneAt >= stop) {
            stopped = true;
            return Step.STOP;
        }
        return Step.WAIT;
    }
}
