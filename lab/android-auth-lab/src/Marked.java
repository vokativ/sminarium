package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;

/**
 * The one mark-up of the sign-in words in Wording.java (issue #125, R4-04: "somewhere we should make a new line, somewhere we should do a bold
 * part"): {@code **bold**} for the key action of a line, and line breaks as they are. Nothing else is read. The screen shows {@link #plain}
 * with the bold ranges of {@link #bold} (Ui.marked); a test reads the plain words. Plain Java (tests/LoginRulesCheck.java).
 */
final class Marked {
    private Marked() { }

    static final String MARK = "**";

    /** The words without the marks. An odd mark left over is dropped too. */
    static String plain(String text) { return text == null ? "" : text.replace(MARK, ""); }

    /** The bold ranges, [start, end) in {@link #plain}'s positions, in order. An unclosed mark makes no range. */
    static List<int[]> bold(String text) {
        List<int[]> out = new ArrayList<>();
        if (text == null) return out;
        int plainAt = 0, from = 0, open = -1;
        while (true) {
            int at = text.indexOf(MARK, from);
            if (at < 0) break;
            plainAt += at - from;
            if (open < 0) open = plainAt;
            else { if (plainAt > open) out.add(new int[] {open, plainAt}); open = -1; }
            from = at + MARK.length();
        }
        return out;
    }
}
