package com.vokativ.phoneagent.authlab;

/** What a restored saved state does with a sign-in screen whose agent is no longer offered (paused or unknown). No Android classes: tests/SignInRestoreCheck.java. */
final class SignInRestore {
    private SignInRestore() { }

    /** The mode to restore: a sign-in whose card is gone (the saved state is from a version that offered it) falls back to the list of sign-ins. */
    static int mode(int saved, int signInMode, int listMode, boolean cardOffered) {
        return saved == signInMode && !cardOffered ? listMode : saved;
    }
}
