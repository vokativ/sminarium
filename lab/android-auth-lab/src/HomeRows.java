package com.vokativ.phoneagent.authlab;

/**
 * The rules of the phone's Set-up area (docs/PHONE_CLIENT.md section 3A.7; docs/flow-research/34-home-and-host-dashboard.md section 5.1, owner's
 * decisions of 13 November 2026), with no Android classes so the workstation runs them (tests/HomeRowsCheck.java):
 *
 *   - which one pending offer is open under its row (only one at a time), and how every other pending offer shows (a dot and one line);
 *   - which shield tiles the Sign-ins row draws (Pi only when signed in or not confirmed);
 *   - what an agent's mark says: signed in, not confirmed (only after a sign-in was started, #140 R6-56) or not signed in.
 *
 * Three rows of one shape: Sign-ins, Preferences, Away from home. The Away row carries two offers that cannot hold together (the key-expiry
 * reminder needs a passed test; the away offer needs none): the reminder when it is due, else the offer. The Preferences row carries the
 * preferences offer.
 */
final class HomeRows {
    private HomeRows() { }

    /** The rows of the Set-up area, in the order they are drawn. */
    enum Row { SIGN_INS, PREFERENCES, AWAY }

    /** A pending thing that needs an answer. KEY_EXPIRY needs the user soonest, so it is amber and always first. */
    enum Offer { NONE, KEY_EXPIRY, PREFERENCES, AWAY }

    /** How a row shows what it carries: nothing, a dot and one line (another offer is open), or opened in full. */
    enum Show { PLAIN, DOT, OPEN }

    /** What a row carries now. The Away row's key-expiry reminder wins over its own offer. */
    static Offer carried(Row row, boolean keyExpiryDue, boolean awayOffer, boolean preferencesOffer) {
        switch (row) {
            case AWAY: return keyExpiryDue ? Offer.KEY_EXPIRY : awayOffer ? Offer.AWAY : Offer.NONE;
            case PREFERENCES: return preferencesOffer ? Offer.PREFERENCES : Offer.NONE;
            default: return Offer.NONE;
        }
    }

    /** The one offer that is open: key expiry first, then the rows top to bottom. */
    static Offer open(boolean keyExpiryDue, boolean awayOffer, boolean preferencesOffer) {
        if (keyExpiryDue) return Offer.KEY_EXPIRY;
        if (preferencesOffer) return Offer.PREFERENCES;
        if (awayOffer) return Offer.AWAY;
        return Offer.NONE;
    }

    /** How one row shows what it carries, given which offer is open. */
    static Show show(Row row, boolean keyExpiryDue, boolean awayOffer, boolean preferencesOffer) {
        Offer mine = carried(row, keyExpiryDue, awayOffer, preferencesOffer);
        if (mine == Offer.NONE) return Show.PLAIN;
        return mine == open(keyExpiryDue, awayOffer, preferencesOffer) ? Show.OPEN : Show.DOT;
    }

    /**
     * True if the device line may say "<device> did not answer yet": no service state was read, and nothing else from the device has been
     * either (this pairing). An answer of any kind (the account list, a health reply without a service state, the board's session list or a
     * refusal from it) means it did answer, so the line then says nothing rather than "did not answer" next to rows read from that device.
     */
    static boolean saysNotAnswered(boolean serviceRead, boolean healthAnswered, boolean accountsAnswered, boolean boardAnswered) {
        return !serviceRead && !healthAnswered && !accountsAnswered && !boardAnswered;
    }

    /**
     * A device line that says "Ready" or "Working" is the present state only while the device answered within this long. The home screen asks again about every 30 seconds while
     * it is in front, so a healthy device is always inside it; an app that was in the background longer than this has not heard from the device since and says "Checking" until
     * the first answer or failure (owner review, 27 November 2026: home said "Ready" with the tablet's Tailscale off).
     */
    static final long FRESH_MILLIS = 45_000;

    /** What the device line of home may say about the connection: the device's state as read, a check in progress, or that it cannot be reached. */
    enum Reach { LIVE, CHECKING, UNREACHED }

    /**
     * {@code connected}: the link's state is CONNECTED; {@code failures}: how many attempts failed in a row ({@link PhoneLink.Connection#attempt}; a pairing read from disk starts at 0 and
     * is RECONNECTING before anything was tried, which is Checking and not "cannot be reached"); {@code answeredAt}: when the device last answered (epoch millis, 0 never); {@code now}: the phone's clock.
     */
    static Reach reach(boolean connected, int failures, long answeredAt, long now) {
        if (!connected) return failures > 0 ? Reach.UNREACHED : Reach.CHECKING;
        long age = now - answeredAt;
        return answeredAt > 0 && age > -FRESH_MILLIS && age < FRESH_MILLIS ? Reach.LIVE : Reach.CHECKING; // a clock set back by more than that is no proof of anything either
    }

    /** What an agent's mark and words say about its sign-in. */
    enum Sign { SIGNED_IN, NOT_CONFIRMED, NOT_SIGNED_IN }

    /**
     * The agent's state from what the device reports. {@code state}: signed_in, signed_out or unknown; {@code hasChecked}: the device has a check time;
     * {@code started}: this phone started a sign-in for it ({@link SignInStarted}). "Not confirmed" is only an agent that was tried and the device
     * cannot say yes to: unknown after a started sign-in, or Antigravity (no status command) after a sign-in finished or a task ran without being
     * recorded. An agent never tried is "not signed in", so a person with one subscription is not nagged about the others (R6-56).
     */
    static Sign sign(String harness, String state, boolean hasChecked, boolean started) {
        if ("signed_in".equals(state)) return Sign.SIGNED_IN;
        if ("signed_out".equals(state)) return Sign.NOT_SIGNED_IN;
        if (SignInProof.NO_STATUS_HARNESS.equals(harness) && hasChecked) return Sign.NOT_CONFIRMED;
        return started ? Sign.NOT_CONFIRMED : Sign.NOT_SIGNED_IN;
    }

    /** True if the Sign-ins row draws this agent's tile: the main agents always, Pi ({@code more}) only when signed in or not confirmed. */
    static boolean shield(boolean more, boolean signedIn, boolean notConfirmed) { return !more || signedIn || notConfirmed; }
}
