package com.vokativ.phoneagent.authlab;

import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * The rules of the phone's live view of the agent's browser page (docs/BROWSER.md "Live view and taking the page over", 7 December 2026), with no Android
 * classes so the workstation checks run them: how often a picture is asked for, where a touch on the picture lands on the page, what a drag scrolls, how
 * often a drag may send, and which line says who has the page. {@link AcpBrowserView} draws and sends; this decides.
 */
final class AcpBrowserPace {
    /** A picture is asked for at most this often, and never sooner than the last request took. */
    static final long REFRESH_MIN_MILLIS = 1000;
    /** After an input the page has probably changed: the next picture is asked for this soon instead. */
    static final long AFTER_INPUT_MILLIS = 500;
    /** Failed requests wait 1, 2, 4 then 8 seconds, as the session's event stream does ({@link AcpFollower}). */
    static final long[] BACKOFF_MILLIS = {1000, 2000, 4000, 8000};
    /** After a 501 browser_unavailable (the host's browser was reset and the next agent call repairs it) a picture is asked for again after 5, 10 and then every 30 seconds, while the panel is open. */
    static final long[] RESET_BACKOFF_MILLIS = {5000, 10000, 30000};
    /** A drag sends at most one scroll in this time (5 a second). */
    static final long SCROLL_MIN_MILLIS = 200;
    /** One text input holds at most this many characters: the host takes 1,000 and a body of 4 KiB, which control characters (six bytes each) could exceed at 1,000. */
    static final int TEXT_CHUNK = 600;
    private static final Pattern VIRTUAL_ORIGIN = Pattern.compile("(?i)(?:https?://)?[a-z0-9.-]*pba\\.invalid(?:/[^\\s]*)?");

    private AcpBrowserPace() { }

    /** When the next picture is asked for: a second after the last, or when the last request ended if it took longer than that. */
    static long nextFrameDelay(long lastDurationMillis) { return Math.max(REFRESH_MIN_MILLIS, lastDurationMillis); }

    /** How long to wait after the {@code failures}-th failure in a row (1 is the first). */
    static long backoff(int failures) { return BACKOFF_MILLIS[Math.max(0, Math.min(failures - 1, BACKOFF_MILLIS.length - 1))]; }

    /** How long to wait after the {@code resets}-th 501 browser_unavailable in a row (1 is the first). */
    static long resetBackoff(int resets) { return RESET_BACKOFF_MILLIS[Math.max(0, Math.min(resets - 1, RESET_BACKOFF_MILLIS.length - 1))]; }

    /** The line under the picture: who has the page, from the {@code browser} object of the snapshot or of a frame. {@code myClient} is this phone's id. */
    static String stateLine(Map<String, Object> state, String myClient) {
        String which = AcpValues.str(state, "state");
        if ("held".equals(which)) {
            Map<String, Object> holder = AcpValues.map(state, "holder");
            if (myClient != null && myClient.equals(AcpValues.str(holder, "client"))) return AcpWording.BROWSER_MINE;
            return AcpWording.browserOther(AcpValues.str(holder, "name"));
        }
        return "agent".equals(which) ? AcpWording.BROWSER_AGENT : AcpWording.BROWSER_OPEN;
    }

    /** True when {@code state} says this phone holds the page. */
    static boolean heldBy(Map<String, Object> state, String myClient) {
        return "held".equals(AcpValues.str(state, "state")) && myClient != null && myClient.equals(AcpValues.str(AcpValues.map(state, "holder"), "client"));
    }

    /** True when {@code state} says another phone holds the page. */
    static boolean heldByOther(Map<String, Object> state, String myClient) {
        return "held".equals(AcpValues.str(state, "state")) && !heldBy(state, myClient);
    }

    /** Clean host name for a real web page URL, or {@code ""} for empty/invalid/virtual local origins. */
    static String displayHost(String url) {
        if (url == null) return "";
        String trimmed = url.trim();
        if (trimmed.isEmpty()) return "";
        try {
            String host = new URI(trimmed).getHost();
            if (host == null || host.isEmpty()) return "";
            host = host.toLowerCase(Locale.ROOT);
            if ("pba.invalid".equals(host) || host.endsWith(".pba.invalid")) return "";
            if (host.startsWith("www.") && host.indexOf('.', 4) > 0) host = host.substring(4);
            return host;
        } catch (Exception ignored) {
            return "";
        }
    }

    /** Strips any internal {@code .pba.invalid} virtual origin and dangling separator characters from a page title. */
    static String cleanTitle(String title) {
        if (title == null) return "";
        String clean = title.trim();
        if (clean.isEmpty()) return "";
        if (!clean.toLowerCase(Locale.ROOT).contains("pba.invalid")) return clean;
        clean = VIRTUAL_ORIGIN.matcher(clean).replaceAll("").trim();
        int start = 0, end = clean.length();
        while (start < end && "-\u2014\u2013\u00b7:| ".indexOf(clean.charAt(start)) >= 0) start++;
        while (end > start && "-\u2014\u2013\u00b7:| ".indexOf(clean.charAt(end - 1)) >= 0) end--;
        return clean.substring(start, end).trim();
    }

    /** Primary title shown on the quiet live browser card and overlay header. */
    static String cardTitle(String url, String title) {
        String host = displayHost(url);
        if (!host.isEmpty()) return host;
        String clean = cleanTitle(title);
        return clean.isEmpty() ? AcpWording.TILE_BROWSER : clean;
    }

    /** Secondary preview line shown on the quiet live browser card. */
    static String cardDetail(String url, String title) {
        String host = displayHost(url);
        String clean = cleanTitle(title);
        if (!host.isEmpty() && !clean.isEmpty() && !clean.equalsIgnoreCase(host)) return clean;
        return AcpWording.BROWSER_CARD_SUBTITLE;
    }

    /**
     * Text cut into pieces of at most {@link #TEXT_CHUNK} characters, never between the two halves of a character outside the basic plane. Empty text gives no
     * piece.
     */
    static List<String> chunks(String text) {
        List<String> out = new ArrayList<>();
        int at = 0;
        while (at < text.length()) {
            int end = Math.min(text.length(), at + TEXT_CHUNK);
            if (end < text.length() && Character.isHighSurrogate(text.charAt(end - 1))) end--;
            out.add(text.substring(at, end));
            at = end;
        }
        return out;
    }

    /** Where the picture lies inside its view: it is scaled down (or up) to fit whole and centred, so a view of another shape leaves bands, and a touch in a band is no touch on the page. */
    static final class Fit {
        final float left, top, width, height;

        Fit(float viewWidth, float viewHeight, int pictureWidth, int pictureHeight) {
            if (pictureWidth <= 0 || pictureHeight <= 0 || viewWidth <= 0 || viewHeight <= 0) { left = top = width = height = 0; return; }
            float scale = Math.min(viewWidth / pictureWidth, viewHeight / pictureHeight);
            width = pictureWidth * scale;
            height = pictureHeight * scale;
            left = (viewWidth - width) / 2f;
            top = (viewHeight - height) / 2f;
        }

        boolean contains(float x, float y) { return width > 0 && x >= left && x <= left + width && y >= top && y <= top + height; }

        /** The share (0..1) of the picture's width at view position {@code x}, clamped. */
        double fractionX(float x) { return width <= 0 ? 0 : Math.max(0, Math.min(1, (x - left) / width)); }

        double fractionY(float y) { return height <= 0 ? 0 : Math.max(0, Math.min(1, (y - top) / height)); }
    }

    /** What a touch gesture asks of the page: a tap at (x, y), or a scroll of (dx, dy) starting at (x, y), all as fractions of the picture. */
    static final class Action {
        final String type;
        final double x, y, dx, dy;

        private Action(String type, double x, double y, double dx, double dy) { this.type = type; this.x = x; this.y = y; this.dx = dx; this.dy = dy; }

        boolean isTap() { return "tap".equals(type); }
    }

    /**
     * One touch from down to up. A touch that stays within {@code slop} view pixels is a tap, at the place it began; one that goes further is a drag, which
     * scrolls: the page moves with the finger (a finger moving up shows content further down, so {@code dy} is positive), as the fraction of the picture the
     * finger moved. A long drag sends a scroll for what moved so far at most every {@link #SCROLL_MIN_MILLIS}, and the rest when the finger lifts.
     * A touch that begins on a band beside the picture is ignored.
     */
    static final class Gesture {
        private final Fit fit;
        private final float slop;
        private final long minGap;
        private boolean valid, dragging;
        private float startX, startY, anchorX, anchorY;
        private long lastSent;

        Gesture(Fit fit, float slop, long minGapMillis) { this.fit = fit; this.slop = slop; this.minGap = minGapMillis; }

        /** False when the touch began outside the picture (the gesture is then ignored). */
        boolean down(float x, float y, long now) {
            valid = fit.contains(x, y);
            dragging = false;
            startX = anchorX = x;
            startY = anchorY = y;
            lastSent = now - minGap; // the first scroll may go at once
            return valid;
        }

        Action move(float x, float y, long now) {
            if (!valid) return null;
            if (!dragging) {
                float dx = x - startX, dy = y - startY;
                if (dx * dx + dy * dy <= slop * slop) return null;
                dragging = true;
            }
            if (now - lastSent < minGap) return null;
            Action scroll = scrollTo(x, y);
            if (scroll != null) lastSent = now;
            return scroll;
        }

        /** The tap, or the rest of the drag; null when there is nothing to send. */
        Action up(float x, float y, long now) {
            if (!valid) return null;
            valid = false;
            if (!dragging) return new Action("tap", fit.fractionX(startX), fit.fractionY(startY), 0, 0);
            return scrollTo(x, y);
        }

        private Action scrollTo(float x, float y) {
            if (fit.width <= 0 || fit.height <= 0) return null;
            double dx = (anchorX - x) / fit.width, dy = (anchorY - y) / fit.height;
            if (dx == 0 && dy == 0) return null;
            Action scroll = new Action("scroll", fit.fractionX(anchorX), fit.fractionY(anchorY), dx, dy);
            anchorX = x;
            anchorY = y;
            return scroll;
        }
    }
}
