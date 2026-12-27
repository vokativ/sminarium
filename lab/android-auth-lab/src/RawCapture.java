package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * The debuggable-only raw capture of the Remote Control trial's pty bytes (`agyremote --ez capture true`), for replaying how agy draws its first-run screens
 * offline (tests/AgyReplay.java). The bytes are written as read, before decoding, but never the banner or the link: a masked prefix would still leave the secret
 * path after it in the file, so the stream is cut just before the first "Remote control" or "antigravity.google.com/r" in the raw bytes and capturing ends there
 * for good (the last HOLD bytes are held back until the next chunk, so a marker split across two reads is found whole; the bytes after the marker are never written).
 * It also ends when the caller stops it (the decoded screen showed the banner: nothing of that chunk is written), at LIMIT bytes, and at the session's end (close).
 * Plain Java: no Android object.
 */
final class RawCapture {
    static final int HOLD = 32, LIMIT = 256 * 1024;
    private static final byte[] PREFIX = "antigravity.google.com/r".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] BANNER = "Remote control".getBytes(StandardCharsets.US_ASCII);

    private final OutputStream out;
    private byte[] held = new byte[0];
    private long written;
    private String stopped;

    RawCapture(OutputStream out) { this.out = out; }

    /** Takes the bytes just read. */
    synchronized void write(byte[] b, int off, int len) {
        if (stopped != null || len <= 0) return;
        byte[] buf = new byte[held.length + len];
        System.arraycopy(held, 0, buf, 0, held.length);
        System.arraycopy(b, off, buf, held.length, len);
        int cut = index(buf, PREFIX), banner = index(buf, BANNER);
        if (cut < 0 || (banner >= 0 && banner < cut)) cut = banner;
        if (cut >= 0) { emit(buf, 0, cut); stopNow("marker"); return; }
        int keep = Math.max(0, buf.length - HOLD);
        emit(buf, 0, keep);
        if (stopped != null) return;
        held = java.util.Arrays.copyOfRange(buf, keep, buf.length);
    }

    /** The caller saw the banner on the decoded screen: nothing more is captured. */
    synchronized void stop(String why) { if (stopped == null) stopNow(why); }

    /** The session ended: what is held is written (it holds no marker) and the stream closed. */
    synchronized void close() {
        if (stopped != null) return;
        emit(held, 0, held.length);
        if (stopped == null) stopNow("end");
    }

    synchronized long bytesWritten() { return written; }
    /** Why capturing stopped ("marker", "size", "end"), or null while it goes on. */
    synchronized String stopped() { return stopped; }

    private void emit(byte[] buf, int from, int to) {
        int n = (int) Math.min(to - from, LIMIT - written);
        try { if (n > 0) { out.write(buf, from, n); out.flush(); written += n; } } catch (IOException failed) { stopNow("error"); return; }
        if (written >= LIMIT) stopNow("size");
    }

    private void stopNow(String why) {
        stopped = why;
        held = new byte[0];
        try { out.close(); } catch (IOException ignored) { }
    }

    private static int index(byte[] hay, byte[] needle) { return index(hay, needle, 0); }

    private static int index(byte[] hay, byte[] needle, int from) {
        for (int i = from; i + needle.length <= hay.length; i++) {
            int k = 0;
            while (k < needle.length && hay[i + k] == needle[k]) k++;
            if (k == needle.length) return i;
        }
        return -1;
    }
}
