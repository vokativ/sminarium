package com.vokativ.phoneagent.authlab;

import android.graphics.Color;

/**
 * Teal colour ramp (light = little thinking, deep = a lot) shared by the inline effort pills in bottom sheets.
 */
final class ThinkingViews {
    private ThinkingViews() { }

    // --- the colour ramp: light teal to deep teal, as the palette's own teal family (amber stays "needs you") ----------------------------------

    private static final int[] RAMP = { Color.rgb(0xb7, 0xdb, 0xd5), Color.rgb(0x4c, 0xa8, 0x9f), Color.rgb(0x00, 0x6b, 0x63), Color.rgb(0x0b, 0x3f, 0x3b) };

    static int ramp(double fraction) {
        double at = Math.max(0, Math.min(1, fraction)) * (RAMP.length - 1);
        int low = (int) Math.floor(at), high = Math.min(RAMP.length - 1, low + 1);
        double mix = at - low;
        return Color.rgb((int) (Color.red(RAMP[low]) * (1 - mix) + Color.red(RAMP[high]) * mix),
            (int) (Color.green(RAMP[low]) * (1 - mix) + Color.green(RAMP[high]) * mix),
            (int) (Color.blue(RAMP[low]) * (1 - mix) + Color.blue(RAMP[high]) * mix));
    }
}
