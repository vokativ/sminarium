package com.vokativ.phoneagent.authlab;

/**
 * The arithmetic of sending a picture (docs/ACP.md section 6.2: an image block carries base64 data, inside one request of at most the host's body
 * limit): how big it may be, and how far to shrink it. Plain Java; the decoding and the JPEG are the screen's, with Android's classes.
 */
final class AcpImages {
    static final int MAX_EDGE = 1568, MAX_COUNT = 4, THUMB_EDGE = 240;
    /** Room left in a request for the JSON around the data and the message text. */
    static final long OVERHEAD = 64 * 1024;

    private AcpImages() { }

    /** The size to scale a width by height picture to so that its long edge is at most {@code max} (unchanged if it is already). */
    static int[] fit(int width, int height, int max) {
        int longEdge = Math.max(width, height);
        if (longEdge <= max || longEdge <= 0) return new int[] {width, height};
        double scale = (double) max / longEdge;
        return new int[] {Math.max(1, (int) Math.round(width * scale)), Math.max(1, (int) Math.round(height * scale))};
    }

    /** The largest power of two to subsample by while the picture stays at least {@code max} on its long edge (decoding a 48-megapixel photo whole would not fit). */
    static int sampleSize(int width, int height, int max) {
        int longEdge = Math.max(width, height), sample = 1;
        while (longEdge / (sample * 2) >= max) sample *= 2;
        return sample;
    }

    static long base64Length(long rawBytes) { return (rawBytes + 2) / 3 * 4; }

    /**
     * The most raw bytes one picture may have so that {@code count} pictures and {@code textBytes} of text fit in a request of {@code bodyBytes}
     * (the smaller of the host's body limit and the link's own); 0 if nothing fits.
     */
    static long rawBudget(long bodyBytes, int count, long textBytes) {
        long room = bodyBytes - OVERHEAD - textBytes;
        if (room <= 0 || count <= 0) return 0;
        return room / count / 4 * 3;
    }

    /**
     * The most raw bytes one more picture (or file) may have when {@code existingRaw} bytes of pictures and files are already in the message
     * and {@code textBytes} of text: what is left of the request after those, in base64; 0 if nothing is left. A request holds the
     * already-encoded ones whole, so they are subtracted, never re-divided.
     */
    static long rawLeft(long bodyBytes, long existingRaw, long textBytes) {
        long room = bodyBytes - OVERHEAD - textBytes - base64Length(existingRaw);
        return room <= 0 ? 0 : room / 4 * 3;
    }
}
