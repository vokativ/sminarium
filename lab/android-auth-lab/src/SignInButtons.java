package com.vokativ.phoneagent.authlab;

/**
 * Which of the sign-in screen's page and paste buttons show while a sign-in runs (owner, 12 November 2026, item 6c). For a flow that pastes (paste_code,
 * paste_url): before the page was opened, "I'm ready, open the page" is the one filled button and Paste is not shown; after it was opened,
 * Paste is the one filled button (with the line above it) and "Open the page again" is a text button. A device code (Codex) and a link only
 * (Mistral Vibe) keep "I'm ready" as before. At most one of the two filled buttons shows. Plain Java (tests/LoginRulesCheck.java).
 */
final class SignInButtons {
    /** The filled "I'm ready, open the page"; the text button "Open the page again"; the filled Paste and its line. */
    final boolean open, openAgain, paste;

    private SignInButtons(boolean open, boolean openAgain, boolean paste) { this.open = open; this.openAgain = openAgain; this.paste = paste; }

    static boolean pastes(String mode) { return "paste_code".equals(mode) || "paste_url".equals(mode); }

    /**
     * {@code pageReady}: the device has handed over the link (and, for a device code, the code); {@code needsInput}: the device waits for a
     * paste; {@code opened}: this screen has sent the user to the page (or the scripted link's stand-in for it).
     */
    static SignInButtons of(String mode, boolean running, boolean pageReady, boolean needsInput, boolean opened) {
        if (!running) return new SignInButtons(false, false, false);
        if (!pastes(mode)) return new SignInButtons(pageReady, false, false);
        if (!opened) return new SignInButtons(pageReady, false, false);
        return new SignInButtons(false, pageReady, needsInput);
    }
}
