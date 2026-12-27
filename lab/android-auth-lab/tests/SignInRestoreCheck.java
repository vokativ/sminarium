package com.vokativ.phoneagent.authlab;

/** SignInRestore on the workstation: a saved sign-in whose agent is paused (omp) or unknown restores as the list, never with a missing card. */
public final class SignInRestoreCheck {
    static final int HOME = 0, SIGN_IN = 1, LIST = 2;
    static int failures;

    static void check(String name, boolean ok) {
        if (!ok) failures++;
        System.out.println((ok ? "PASS " : "FAIL ") + name);
    }

    public static void main(String[] args) {
        check("sign-in of the paused omp restores as the list", SignInRestore.mode(SIGN_IN, SIGN_IN, LIST, false) == LIST);
        check("omp is paused, so it is not offered", HarnessModules.paused("omp"));
        check("sign-in of an unknown agent restores as the list", SignInRestore.mode(SIGN_IN, SIGN_IN, LIST, false) == LIST);
        check("sign-in of an offered agent stays a sign-in", SignInRestore.mode(SIGN_IN, SIGN_IN, LIST, true) == SIGN_IN);
        check("home stays home", SignInRestore.mode(HOME, SIGN_IN, LIST, false) == HOME);
        check("the list stays the list", SignInRestore.mode(LIST, SIGN_IN, LIST, false) == LIST);
        System.out.println(failures == 0 ? "ALL PASS" : "FAILED " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
