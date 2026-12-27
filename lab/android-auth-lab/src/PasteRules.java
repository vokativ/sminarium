package com.vokativ.phoneagent.authlab;

/**
 * What the phone checks before it sends a pasted sign-in text, per flow (owner, 12 November 2026, items 1 and 2). A code
 * (paste_code) keeps the old rules: not empty, at most {@link Wire#INPUT_LIMIT}. An address (paste_url: Pi, Oh My Pi, the whole callback the
 * browser ends on) is only checked for being there and under the safety limit {@link Wire#ADDRESS_LIMIT}: OpenAI's callback was over 2048
 * characters on the Pi retest of that day, and the old code cap refused it on the phone. Nothing here looks at what the text says. The
 * sentences never say "code" for an address. Plain Java (tests/LoginRulesCheck.java).
 */
final class PasteRules {
    private PasteRules() { }

    static boolean address(String mode) { return "paste_url".equals(mode); }

    /** The sentence that refuses {@code text} (already trimmed) on the phone, or null when it may be sent. */
    static String refusal(String mode, String text) {
        boolean address = address(mode);
        if (text == null || text.isEmpty()) return address ? Wording.CLIPBOARD_EMPTY_ADDRESS : Wording.CLIPBOARD_EMPTY;
        if (text.length() > (address ? Wire.ADDRESS_LIMIT : Wire.INPUT_LIMIT)) return address ? Wording.ADDRESS_TOO_LONG : Wording.CLIPBOARD_TOO_LONG;
        return null;
    }

    /** The sentence when the device refused the text (400: it holds a line break or another control character, or it is too long). */
    static String deviceRefused(String mode) { return address(mode) ? Wording.ADDRESS_REFUSED : Wording.CODE_REFUSED; }
}
