package com.vokativ.phoneagent.authlab;

/**
 * What a tap on a button of the away cards and the checklist does, as plain Java so the workstation runs it (tests/AwaySetupCheck.java):
 * the answer is written through {@link AwaySetup}; only if it was saved does the screen move on, and if the phone's storage refused the write
 * the user gets {@link Wording#AWAY_NOT_SAVED} in the note beside the button and nothing changes (Greptile review of PR #73: a failed save
 * must not look like a choice that silently reverted). The views ({@link AwayViews}, {@link AwayActivity}) only pass their note and callbacks.
 */
final class AwayAnswers {
    private AwayAnswers() { }

    /** Where the sentence about a failed save goes: a line under the button that was tapped. */
    interface Note {
        void show(String sentence);

        void clear();
    }

    private static boolean settled(boolean saved, Note note, Runnable next) {
        if (!saved) {
            note.show(Wording.AWAY_NOT_SAVED);
            return false;
        }
        note.clear();
        next.run();
        return true;
    }

    /** "Show me": the setup is started, then the screens open ({@code open}), then {@code changed}. */
    static boolean showMe(final AwaySetup setup, String pin, Note note, final Runnable open, final Runnable changed) {
        return settled(setup.start(pin), note, new Runnable() { @Override public void run() { open.run(); changed.run(); } });
    }

    /** "Only at home". */
    static boolean onlyAtHome(AwaySetup setup, String pin, Note note, Runnable changed) {
        return settled(setup.chooseOnlyAtHome(pin), note, changed);
    }

    /** "I turned key expiry off" (also the checklist's "I've done this" for that row). */
    static boolean expiryOff(AwaySetup setup, String pin, long nowMillis, Note note, Runnable changed) {
        return settled(setup.confirm(pin, AwaySetup.Row.EXPIRY, nowMillis), note, changed);
    }

    /** "I signed in again". */
    static boolean signedInAgain(AwaySetup setup, String pin, long nowMillis, Note note, Runnable changed) {
        return settled(setup.signedInAgain(pin, nowMillis), note, changed);
    }

    /** "Remind me tomorrow". */
    static boolean remindLater(AwaySetup setup, String pin, long nowMillis, Note note, Runnable changed) {
        return settled(setup.snoozeReminder(pin, nowMillis), note, changed);
    }

    /** The checklist's button for a row the user confirms: "I've done this" while it is to do, "Not done yet" once confirmed. */
    static boolean toggleRow(AwaySetup setup, String pin, AwaySetup.Row row, long nowMillis, Note note, Runnable changed) {
        boolean confirmed = (row == AwaySetup.Row.BATTERY ? setup.battery(pin) : setup.expiry(pin)) == AwaySetup.Mark.CONFIRMED_BY_USER;
        return settled(confirmed ? setup.unconfirm(pin, row) : setup.confirm(pin, row, nowMillis), note, changed);
    }
}
