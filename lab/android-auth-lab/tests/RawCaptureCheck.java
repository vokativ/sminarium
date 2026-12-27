package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;

/** RawCapture on the workstation: the capture is cut before the banner or the link prefix, also when split across reads, and stops and at the size limit. Prints PASS or FAIL per check and ALL PASS. */
public final class RawCaptureCheck {
    static int failures;

    static void check(String name, boolean ok) {
        if (!ok) failures++;
        System.out.println((ok ? "PASS " : "FAIL ") + name);
    }

    static void feed(RawCapture capture, String text) {
        byte[] b = text.getBytes(StandardCharsets.ISO_8859_1);
        capture.write(b, 0, b.length);
    }

    static String of(ByteArrayOutputStream out) { return new String(out.toByteArray(), StandardCharsets.ISO_8859_1); }

    static String pad(int n) { return new String(new char[n]).replace((char) 0, '.'); }

    public static void main(String[] args) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        RawCapture capture = new RawCapture(out);
        feed(capture, "\u001B[2JTheme " + pad(40));
        feed(capture, "Terms at antigravity.google.com/terms and more " + pad(40));
        capture.close();
        check("ordinary bytes are kept, also another antigravity.google.com page", of(out).contains("Theme") && of(out).contains("antigravity.google.com/terms and more") && "end".equals(capture.stopped()));

        out = new ByteArrayOutputStream();
        capture = new RawCapture(out);
        feed(capture, pad(100) + "antigravity.goo");
        feed(capture, "gle.com/r/SECRET " + pad(10));
        check("a link prefix split across two reads: cut before it, nothing of the link written", "marker".equals(capture.stopped()) && of(out).equals(pad(100)) && !of(out).contains("SECRET"));

        out = new ByteArrayOutputStream();
        capture = new RawCapture(out);
        feed(capture, "before " + pad(50));
        feed(capture, "x Remote control on " + pad(50) + " antigravity.google.com/r/LINK");
        feed(capture, "after the banner");
        check("cut at the banner: the text before it stays, nothing after it", "marker".equals(capture.stopped()) && of(out).endsWith("x ") && !of(out).contains("Remote") && !of(out).contains("LINK") && !of(out).contains("after the banner") && of(out).startsWith("before"));
        long before = capture.bytesWritten();
        feed(capture, "more");
        check("nothing is written once stopped", capture.bytesWritten() == before);

        out = new ByteArrayOutputStream();
        capture = new RawCapture(out);
        feed(capture, "x" + pad(60));
        capture.stop("marker");
        feed(capture, "late");
        check("stop() from the decoded screen ends it", "marker".equals(capture.stopped()) && !of(out).contains("late"));

        out = new ByteArrayOutputStream();
        capture = new RawCapture(out);
        for (int i = 0; i < 300; i++) feed(capture, pad(1000));
        check("capture ends at the size limit", capture.bytesWritten() == RawCapture.LIMIT && "size".equals(capture.stopped()) && out.size() == RawCapture.LIMIT);

        out = new ByteArrayOutputStream();
        capture = new RawCapture(out);
        feed(capture, "short");
        check("short output is held back until the next chunk", of(out).isEmpty());
        capture.close();
        check("close writes it", "short".equals(of(out)) && "end".equals(capture.stopped()));

        System.out.println(failures == 0 ? "ALL PASS" : "FAILURES " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
