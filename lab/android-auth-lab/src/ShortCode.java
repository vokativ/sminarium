package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;

/**
 * The short pairing code a person types (docs/PHONE_CLIENT.md section 3.1): 6 digits, shown as {@code 482 913} (owner, 24 November 2026,
 * D75). The code is the password of the SPAKE2 exchange ({@link Spake2}); this class only makes, shows and reads it.
 */
final class ShortCode {
    private ShortCode() {}

    static final String DIGITS = "0123456789";
    static final int LENGTH = 6;
    /** The example in the sentences of {@link #normalise}: never a live code's own digits. */
    private static final String EXAMPLE = "482913";
    /** The identities A (the phone, who goes first) and B (the device) of the SPAKE2 run: fixed, never empty (RFC 9382 section 3.3). */
    static final byte[] IDENTITY_PHONE = "pba-phone".getBytes(StandardCharsets.US_ASCII), IDENTITY_DEVICE = "pba-device".getBytes(StandardCharsets.US_ASCII);

    /**
     * The additional data of the key schedule: a label, the device pin and the phone pin as each side saw them in its own TLS handshake,
     * each in its own field (a pin is 43 characters of the base64url alphabet, so the zero bytes between the fields cannot occur inside
     * one). Both sides must build the same bytes; a person in the middle who ends TLS on both sides makes them differ.
     */
    static byte[] aad(String devicePin, String phonePin) {
        if (!Tls.validPin(devicePin) || !Tls.validPin(phonePin)) throw new IllegalArgumentException("not a pin");
        return ("pba-pair/1\0" + devicePin + "\0" + phonePin).getBytes(StandardCharsets.US_ASCII);
    }

    /** A new code: {@link #LENGTH} digits, each uniform by rejection sampling (no modulo bias); a leading zero is a digit like any other. */
    static String generate(SecureRandom random) {
        int limit = 256 - (256 % DIGITS.length()); // 250: values at or above it are drawn again
        StringBuilder code = new StringBuilder(LENGTH);
        while (code.length() < LENGTH) {
            int value = random.nextInt(256);
            if (value < limit) code.append(DIGITS.charAt(value % DIGITS.length()));
        }
        return code.toString();
    }

    /** {@code 482 913}: for the screen. */
    static String display(String code) { return code.substring(0, LENGTH / 2) + " " + code.substring(LENGTH / 2); }

    /**
     * What a person typed, as the code: spaces and hyphens are ignored. IOException with a plain sentence if it is not a code. Nothing is
     * guessed: anything but the ASCII digits 0 to 9 is refused (other scripts' digits too: the screen never shows them).
     */
    static String normalise(String typed) throws IOException {
        if (typed == null) throw new IOException("type the code from your spare phone or tablet");
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < typed.length(); i++) {
            char c = typed.charAt(i);
            if (c == '-' || c == '\u2010' || c == '\u2011' || c == '\u2012' || c == '\u2013' || Character.isWhitespace(c)) continue;
            if (c < '0' || c > '9') throw new IOException("the code has only digits, like " + display(EXAMPLE));
            out.append(c);
        }
        if (out.length() != LENGTH) throw new IOException("the code has " + LENGTH + " digits, like " + display(EXAMPLE));
        return out.toString();
    }
}
