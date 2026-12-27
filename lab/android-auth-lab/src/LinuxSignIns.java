package com.vokativ.phoneagent.authlab;

/**
 * Plain Java for the Linux-mode sign-in check (no Android in it, so a workstation check can run it): which answers of the device are states, and the
 * words under an agent's name. The state is never guessed: an answer that is not one of the three is "unknown".
 */
final class LinuxSignIns {
    private LinuxSignIns() { }

    static boolean known(String state) { return "signed_in".equals(state) || "signed_out".equals(state) || "unknown".equals(state); }

    /** true, false, or null (unknown or nothing) for a device state word. */
    static Boolean signedIn(String state) { return "signed_in".equals(state) ? Boolean.TRUE : "signed_out".equals(state) ? Boolean.FALSE : null; }

    /**
     * The words that replace "Not confirmed yet" under an agent's name in Linux mode, or null to keep the state's own word. {@code agoSeconds}: how long
     * ago the device checked (null: never). {@code failed}: the last check could not tell.
     */
    static String note(Boolean signedIn, Long agoSeconds, boolean failed, String device) {
        if (signedIn == null) return failed ? Wording.CHECK_FAILED : null;
        if (!signedIn) return Wording.signedOutOnDevice(device);
        return agoSeconds == null ? null : Wording.signedIn(agoSeconds);
    }
}
