package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Map;
import java.util.Random;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Replays a raw capture of agy's pty bytes (`agy_remote_trial.py --capture --capture-out PATH`, RawCapture) through AgyRemoteScreen, the way the session reads it
 * (UTF-8 decoding, reads of random size 1..4096 from a seed), and prints what it made of it: the escape sequences the capture holds (counts, parameters only),
 * the rendered grid rows (a link row or the wrapped rest of one as the marker, device codes and long tokens masked) and the facts (terms_box, focus_line, the
 * Toggle hint, the cursor). The capture's link prefix was masked by the app and a row that holds a link is not printed; the raw bytes are never printed.
 *
 *   python3 lab/android-auth-lab/tests/test_agy_terms.py replay CAPTURE [seed] [every]
 *
 * (or compile src/AgyRemoteScreen.java and this file together and run com.vokativ.phoneagent.authlab.AgyReplay CAPTURE [seed] [every]). `every` N also prints the
 * grid after each N bytes read. Seed defaults to 1.
 */
public final class AgyReplay {
    private static final Pattern CSI = Pattern.compile("\u001B\\[([0-?]*)([ -/]*)([@-~])");
    private static final Pattern ESC2 = Pattern.compile("\u001B([^\\[\\]P_^(\\)*+])");
    private static final Pattern STRING = Pattern.compile("\u001B([\\]P_^])");

    /** Returns reads of random size 1..4096 bytes. */
    static final class Chunks extends InputStream {
        private final ByteArrayInputStream in;
        private final Random random;
        long read;
        Chunks(byte[] data, long seed) { in = new ByteArrayInputStream(data); random = new Random(seed); }
        @Override public int read() throws IOException { int b = in.read(); if (b >= 0) read++; return b; }
        @Override public int read(byte[] b, int off, int len) throws IOException {
            int n = in.read(b, off, Math.min(len, 1 + random.nextInt(4096)));
            if (n > 0) read += n;
            return n;
        }
    }

    static void dump(AgyRemoteScreen screen, String title) {
        System.out.println("---- " + title + " (cursor " + screen.cursorPosition() + ")");
        for (String row : screen.gridDump()) System.out.println(row);
        System.out.println("terms_box=" + screen.termsBox() + " focus_line=" + screen.focusLine() + " focus_item=" + screen.focusItem() + " toggle_hint=" + screen.toggleHint() + " box_cursor=" + screen.boxCursor()
            + " needs_owner=" + screen.needsOwner() + " can_toggle=" + screen.canToggle() + " can_enter=" + screen.canPressTermsEnter() + " remote_on=" + screen.remoteOn());
    }

    static void sequences(String text) {
        Map<String, Integer> counts = new TreeMap<>();
        Matcher m = CSI.matcher(text);
        while (m.find()) {
            String shape = "CSI " + (m.group(1).isEmpty() ? "" : m.group(1).replaceAll("[0-9]+", "n")) + m.group(2) + m.group(3);
            counts.merge(shape, 1, Integer::sum);
        }
        m = ESC2.matcher(text);
        while (m.find()) counts.merge("ESC " + m.group(1), 1, Integer::sum);
        m = STRING.matcher(text);
        while (m.find()) counts.merge("ESC " + m.group(1) + " (string, body not shown)", 1, Integer::sum);
        System.out.println("---- escape sequences (shape: count; n = a number)");
        for (Map.Entry<String, Integer> e : counts.entrySet()) System.out.println(e.getKey() + ": " + e.getValue());
    }

    public static void main(String[] args) throws IOException {
        if (args.length < 1) { System.err.println("usage: AgyReplay CAPTURE [seed] [every]"); System.exit(2); }
        byte[] data = Files.readAllBytes(Paths.get(args[0]));
        long seed = args.length > 1 ? Long.parseLong(args[1]) : 1;
        long every = args.length > 2 ? Long.parseLong(args[2]) : 0;
        System.out.println("capture " + data.length + " bytes, seed " + seed);
        sequences(new String(data, java.nio.charset.StandardCharsets.ISO_8859_1));
        AgyRemoteScreen screen = new AgyRemoteScreen();
        Chunks chunks = new Chunks(data, seed);
        char[] buffer = new char[8192];
        long next = every;
        try (InputStreamReader in = new InputStreamReader(chunks, java.nio.charset.StandardCharsets.UTF_8)) {
            int n;
            while ((n = in.read(buffer)) > 0) {
                screen.feed(buffer, n);
                if (every > 0 && chunks.read >= next) { dump(screen, "after " + chunks.read + " bytes"); next = chunks.read + every; }
            }
        }
        dump(screen, "end");
        System.out.println("---- screen_tail");
        for (String line : screen.screenTail()) System.out.println(line);
        System.out.println("---- terms_lines");
        for (String line : screen.termsLines()) System.out.println(line);
    }
}
