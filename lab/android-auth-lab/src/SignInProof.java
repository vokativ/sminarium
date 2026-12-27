package com.vokativ.phoneagent.authlab;

/**
 * "A sign-in has worked": the one test that decides what the phone's home screen leads with (issue #118, R2-07; docs/PHONE_CLIENT.md
 * section 5). Until it holds, home shows the sign-in setup card and no New task; after it, home is task first.
 *
 * It is its own test on purpose (owner's consult, 11 November 2026, flow-research/32): today's summary count leaves out the More cards (Pi and
 * Oh My Pi), and "checked" alone is no proof, because the device stamps a check time on a failed status check too. It is read from the device's
 * account list (GET /v1/accounts), one entry per supported account, and counts a sign-in only where the device reports it as worked:
 *
 *   - state {@code signed_in}: a status check confirmed it, a sign-in finished and was confirmed, or a task ran with it (any harness);
 *   - Antigravity with state {@code unknown} and a check time: it has no status command, so its sign-in cannot be confirmed; the device
 *     stamps the time only when a sign-in finished successfully (LoginFlows: the "no status" end of a login) or a task ran. The card keeps its
 *     "not confirmed yet" label; this test only lets home move on, because the sign-in itself went through.
 *
 * Nothing else counts: {@code signed_out}, {@code unknown} on any other harness (with or without a check time), a harness this phone has no
 * card for, no answer at all. Pure Java, so the workstation can run it (tests/SignInProofCheck.java).
 */
final class SignInProof {
    private SignInProof() { }

    /** The harness that has no status command. */
    static final String NO_STATUS_HARNESS = "agy";

    /** True if the device's entry for this account says a sign-in worked. {@code hasChecked}: the entry's check time is not null. */
    static boolean worked(String harness, String state, boolean hasChecked) {
        if ("signed_in".equals(state)) return true;
        return NO_STATUS_HARNESS.equals(harness) && "unknown".equals(state) && hasChecked;
    }
}
