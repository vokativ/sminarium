package com.vokativ.phoneagent.authlab;

/**
 * The phone's live view of the agent's browser page and the user's turn at it (docs/BROWSER.md "Live view and taking the page over").
 * The broker answers the four {@code /v1/acp/sessions/<id>/browser/...} routes through this; {@link BrowserHost#live} is the real one, the
 * workstation fake host has its own. {@code sessionId} is the broker's 16-hex session id, which is also the browser's session marker.
 * Input text is not included in API answers, events, or app logs. The page can still show what the user entered.
 * Password entry is not supported.
 */
interface AcpBrowserLive {
    /** The longest a user may hold the page before it goes back to the agent. */
    long HOLD_MAX_MILLIS = 10 * 60_000L;
    /** A hold lapses when the holding phone has not asked for a frame, sent input or renewed it for this long (the phone went away). */
    long LEASE_MILLIS = 30_000L;
    /** The largest input text in one call, in UTF-16 units. */
    int MAX_TEXT = 1000;

    /** Where the session's browser stands, cheap enough for every snapshot; null when the session has no page open in the browser. */
    State state(String sessionId);

    /**
     * The page as it is now. When nothing changed since the phone's {@code since} version, an answer with {@code unchanged} true and no
     * picture. A frame request from the holder renews the lease.
     */
    Frame frame(String sessionId, long since, String client) throws Failed;

    /** The user takes the page. Waits (bounded by the call's deadline) for an agent call under way to finish; idempotent for the holder; renews its lease. */
    State hold(String sessionId, String client, String name, long deadlineNanos) throws Failed;

    /** The user gives the page back; idempotent (no hold, or another holder's, is not an error and changes nothing). */
    State release(String sessionId, String client) throws Failed;

    /** One tap, scroll, text or key from the holder. Returns the new version. A tap whose page no longer matches its {@link Input#version}'s picture under the tap point is a 409 stale_frame. */
    long input(String sessionId, String client, Input input, long deadlineNanos) throws Failed;

    /** Called by the session's end (stop, delete, crash): any hold goes, waiting agent calls are answered. */
    void ended(String sessionId);

    /** The broker's ear for every end of a hold (a release call included), so it can log {@code host browser_release}; set once at wiring. */
    void listen(Released released);

    interface Released {
        /**
         * Registers delivery before the cleared hold becomes visible. May run under the browser gate, so it must acquire neither the broker nor a session monitor.
         * Run the returned callback exactly once outside the browser's locks, or skip delivery when it returns null. {@code why}: {@code "user"} (the holder's release call, or the revocation
         * that comes with another phone's attach; never a release by a phone that does not hold the page), {@code "lease"}, {@code "limit"}, {@code "ended"} (the session's end) or
         * {@code "reset"} (the host reset the page after an input that did not finish in time).
         */
        Runnable prepareRelease(String sessionId, String holderClient, String why);

        /** Immediate delivery for callers that already run outside the browser's locks. */
        default void released(String sessionId, String holderClient, String why) {
            Runnable delivery = prepareRelease(sessionId, holderClient, why);
            if (delivery != null) delivery.run();
        }
    }

    final class State {
        /** {@code "idle"} (a page is open, no call running), {@code "agent"} (an agent call is running) or {@code "held"} (a phone holds the page). */
        String state = "idle";
        String holderClient;
        String holderName;
        /** Epoch seconds. */
        double holderSince;
        /** Epoch seconds. */
        double leaseExpires;
        long version;
        String url = "";
        String title = "";
    }

    final class Frame {
        long version;
        boolean unchanged;
        /** JPEG, null when {@code unchanged}. */
        byte[] jpeg;
        /** The picture's size in pixels. */
        int width;
        int height;
        /** The page's viewport in CSS px; a tap at picture (x, y) / (width, height) lands at the same fraction of this. */
        int cssWidth;
        int cssHeight;
        String url = "";
        String title = "";
        /** Whether the focused field accepts remote text; {@code password} identifies a password field, which never accepts it. */
        boolean editable;
        boolean password;
        State state;
    }

    final class Input {
        /** {@code "tap"}, {@code "scroll"}, {@code "text"} or {@code "key"}. */
        String type;
        /** Fractions 0..1 of the frame the user saw (tap, and where a scroll starts). */
        double x;
        double y;
        /** Scroll distance as a fraction of the frame's width and height (positive: the page moves up, content further down shows). */
        double dx;
        double dy;
        /** For {@code "text"}: inserted at the focused element's caret. Never logged. */
        String text;
        /** For {@code "key"}: one of {@code Enter}, {@code Backspace}, {@code Tab}, {@code Escape}, {@code Back}, {@code Reload}. */
        String key;
        /** The frame version the user saw: required and 1 or more for a tap. The tap is refused (409 stale_frame) when that picture is gone from the host's recent ones, or when the address, the scroll or the control under the tap point changed since (BrowserHost); a change in pixels alone does not count. The workstation fake is stricter and refuses any version but its current one. */
        long version;
    }

    /** A refusal the broker turns into an error answer with this status and code. */
    final class Failed extends Exception {
        private static final long serialVersionUID = 1L;
        final int status;
        final String code;

        Failed(int status, String code, String message) {
            super(message);
            this.status = status;
            this.code = code;
        }
    }
}
