package com.vokativ.phoneagent.authlab;

/**
 * "A sign-in has worked" (src/SignInProof.java; issue #118, R2-07), run on the workstation: what makes the phone's home leave its setup form.
 * Every harness the phone has a card for, every account state the device reports, with and without a check time.
 * Prints PASS or FAIL per check (tests/test_sign_in_proof.py reads them) and ALL PASS at the end.
 */
public final class SignInProofCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static final String[] HARNESSES = {"codex", "claude", "agy", "pi", "omp", "vibe"};

    public static void main(String[] args) {
        check("signed in counts for every harness, the More ones (Pi, Oh My Pi) included", new Body() { @Override public void run() {
            for (String harness : HARNESSES) {
                expect(SignInProof.worked(harness, "signed_in", true), harness + " signed in, checked");
                expect(SignInProof.worked(harness, "signed_in", false), harness + " signed in with no check time");
            }
        } });

        check("signed out never counts, checked or not", new Body() { @Override public void run() {
            for (String harness : HARNESSES) {
                expect(!SignInProof.worked(harness, "signed_out", true), harness + " signed out, checked");
                expect(!SignInProof.worked(harness, "signed_out", false), harness + " signed out");
            }
        } });

        check("a check time alone is no proof: unknown with a check time counts only for Antigravity", new Body() { @Override public void run() {
            for (String harness : HARNESSES) {
                boolean expected = "agy".equals(harness);
                expect(SignInProof.worked(harness, "unknown", true) == expected, harness + " unknown, checked");
            }
        } });

        check("unknown with no check time never counts (Antigravity before any sign-in finished)", new Body() { @Override public void run() {
            for (String harness : HARNESSES) expect(!SignInProof.worked(harness, "unknown", false), harness + " unknown");
        } });

        check("a missing or strange state never counts", new Body() { @Override public void run() {
            for (String harness : HARNESSES) {
                expect(!SignInProof.worked(harness, null, true), harness + " no state");
                expect(!SignInProof.worked(harness, "", true), harness + " empty state");
                expect(!SignInProof.worked(harness, "signing_in", true), harness + " unknown word");
            }
            expect(!SignInProof.worked(null, "unknown", true), "no harness");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
