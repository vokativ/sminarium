package com.vokativ.phoneagent.authlab;

/**
 * The steps of an agent's sign-in guide with the real screenshots that go with them (#140 R6-14, owner, 20 November 2026). The words are {@link Wording#signInSteps}; this class says which approved screenshots (private-artifacts, owner
 * review of 20 November 2026; blurred, then cropped by lab/android-auth-lab/signin_shots.py) belong to each step. Plain Java
 * (tests/HomeRowsCheck.java): every flow has one list of shots per step.
 */
final class SignInGuide {
    private SignInGuide() { }

    /** One step: its words (Marked mark-up) and the names of its screenshots in assets/signin (none, one or two). */
    static final class Step {
        final String text;
        final String[] shots;

        Step(String text, String... shots) { this.text = text; this.shots = shots; }
    }

    /** The steps of the flow {@code mode} of {@code harness}, in order. */
    static Step[] steps(String mode, String harness) {
        String[] words = Wording.signInSteps(mode, harness);
        String[][] shots = shots(mode, harness);
        Step[] out = new Step[words.length];
        for (int i = 0; i < words.length; i++) out[i] = new Step(words[i], i < shots.length ? shots[i] : new String[0]);
        return out;
    }

    private static String[][] shots(String mode, String harness) {
        if ("device_code".equals(mode)) return new String[][] {{}, {"codex-code"}, {"codex-done"}, {}};
        if ("paste_code".equals(mode)) {
            if ("agy".equals(harness)) return new String[][] {{"agy-account"}, {"agy-download"}, {"agy-copied"}, {}};
            return new String[][] {{"claude-login"}, {"claude-authorize"}, {"claude-code"}, {}};
        }
        if ("paste_url".equals(mode)) return new String[][] {{}, {"pi-account", "pi-connect"}, {"pi-error"}, {"howto-address"}, {}};
        return new String[][] {{"vibe-login"}, {"vibe-authorize"}, {}}; // open_link
    }

    /** Every screenshot name this class can give, for the asset check. */
    static String[] all() {
        return new String[] {"codex-code", "codex-done", "claude-login", "claude-authorize", "claude-code", "agy-account", "agy-download", "agy-copied",
            "pi-account", "pi-connect", "pi-error", "howto-address", "vibe-login", "vibe-authorize"};
    }
}
