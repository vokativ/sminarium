package com.vokativ.phoneagent.authlab;

/**
 * The numbers the phone and the device must agree on, kept apart from both so the phone-only build (client/, build_client.py) needs
 * neither the device's listener nor its sign-in code to read them.
 */
final class Wire {
    private Wire() {}

    /** The ports the device listens on, tried in this order after the one bound last time (PHONE_CLIENT.md 2.1). Not 8765 (Terminal app) or 8766 (job server). */
    static final int[] PORTS = {8771, 8772, 8773, 8774};
    /** The pairing port's routes (PHONE_CLIENT.md sections 3 and 3.1): the QR's, and the two requests of the short code. */
    static final String PAIR_PATH = "/gw/v1/pair", BEGIN_PATH = "/gw/v1/pair/code/begin", FINISH_PATH = "/gw/v1/pair/code/finish";
    /** The lab's limit for a sign-in (SessionRunner: 20 minutes), shown to the user as the time left. */
    static final int LOGIN_SECONDS = 1200;
    /** The longest code the device takes for a sign-in input (the paste_code flows). */
    static final int INPUT_LIMIT = 2048;
    /**
     * The longest address it takes (the paste_url flows: Pi and Oh My Pi, where the user pastes the whole callback address). Only a safety
     * limit: OpenAI's callback was over 2048 characters on 12 November 2026, and the owner dropped the 2048 cap for addresses.
     */
    static final int ADDRESS_LIMIT = 64 * 1024;
}
