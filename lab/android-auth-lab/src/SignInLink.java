package com.vokativ.phoneagent.authlab;

/**
 * The sign-in page of the account being signed in, as the sign-in screen holds it. The address is a one-time sign-in link (a Vibe link
 * carries a token that signs in whoever opens it), so it lives in memory only: what a restart of the screen keeps is whether the page was
 * already opened (so it is not opened a second time), never the address. After a restart the next answer of the device brings it back.
 * Plain Java: the screen keeps one and puts it into and out of its saved state through two small interfaces.
 */
final class SignInLink {
    /** Where the saved state is written (the screen's Bundle). */
    interface Sink {
        void putBoolean(String key, boolean value);
        void putString(String key, String value);
    }

    /** Where the saved state is read from (the screen's Bundle). */
    interface Source {
        boolean getBoolean(String key, boolean fallback);
    }

    private static final String OPENED = "link_opened";

    private String address;
    private boolean opened;

    /** The address of the page, or null if the device has not given one (or the screen was restarted since). */
    String address() { return address; }

    void hold(String address) { this.address = address; }

    boolean opened() { return opened; }

    void markOpened() { opened = true; }

    /** The sign-in is over, or the screen leaves it: the address is let go, and whether the page was opened is kept until the next start. */
    void forgetAddress() { address = null; }

    /** A new sign-in starts: no address, nothing opened. */
    void reset() { address = null; opened = false; }

    /** What a restart keeps: whether the page was opened. Never the address. */
    void save(Sink out) { out.putBoolean(OPENED, opened); }

    void restore(Source saved) {
        opened = saved.getBoolean(OPENED, false);
        address = null;
    }
}
