package com.vokativ.phoneagent.authlab;

import com.google.zxing.BinaryBitmap;
import com.google.zxing.NotFoundException;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.Result;
import com.google.zxing.WriterException;
import com.google.zxing.common.BitMatrix;
import com.google.zxing.common.HybridBinarizer;

import java.util.Arrays;
import java.util.Collections;

/**
 * The pairing code's encoder and reader as the app configures them (src/Qr.java: QrView draws what Qr.encode makes, ScanActivity reads
 * with Qr.reader), run on the workstation with the pinned ZXing core jar and no Android classes. The "camera frame" is the grey plane
 * of a YUV_420_888 image as ScanActivity reads it: PlanarYUVLuminanceSource over a byte array whose rows may be longer than the picture.
 * Prints PASS or FAIL per check (tests/test_qr.py reads them) and ALL PASS at the end.
 */
public final class QrCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    /** A pairing offer as the device makes it (PhoneLink.Offer.uri), with the given addresses and name. */
    static String offer(String name, String... addresses) {
        String pin = "ocABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-abcd".substring(0, 43);
        return new PhoneLink.Offer(Arrays.asList(addresses), 8771, 40273, pin, "dmE-uIwfDtYwi2jC5X1mpA", name).uri();
    }

    /** The matrix as a grey picture: {@code scale} pixels per module, dark 0, light 255, every row {@code padding} bytes longer than the picture. */
    static byte[] picture(BitMatrix matrix, int scale, int padding, int[] size) {
        int width = matrix.getWidth() * scale, height = matrix.getHeight() * scale, stride = width + padding;
        byte[] grey = new byte[stride * height];
        Arrays.fill(grey, (byte) 128); // the padding at the end of a row is whatever the camera left there
        for (int y = 0; y < height; y++) {
            for (int x = 0; x < width; x++) grey[y * stride + x] = (byte) (matrix.get(x / scale, y / scale) ? 0 : 255);
        }
        size[0] = width; size[1] = height; size[2] = stride;
        return grey;
    }

    static String read(byte[] grey, int[] size) throws Exception {
        BinaryBitmap bitmap = new BinaryBitmap(new HybridBinarizer(new PlanarYUVLuminanceSource(grey, size[2], size[1], 0, 0, size[0], size[1], false)));
        Result result = Qr.reader().decodeWithState(bitmap);
        return result.getText();
    }

    /** The matrix turned a quarter turn clockwise, {@code turns} times. */
    static BitMatrix rotated(BitMatrix matrix, int turns) {
        BitMatrix current = matrix;
        for (int t = 0; t < turns; t++) {
            int n = current.getWidth();
            BitMatrix next = new BitMatrix(n, n);
            for (int y = 0; y < n; y++) for (int x = 0; x < n; x++) if (current.get(x, y)) next.set(n - 1 - y, x);
            current = next;
        }
        return current;
    }

    public static void main(String[] args) throws Exception {
        final String[] texts = {
            offer("Pixel Tablet", "192.168.1.20", "100.101.2.3"),
            offer("sdk_gphone64_x86_64", "10.0.2.15", "10.0.2.17"),
            // The longest offer the device can make: four addresses, a name of 64 characters.
            offer("N123456789012345678901234567890123456789012345678901234567890123", "192.168.100.200", "100.101.202.203", "10.100.100.100", "172.16.254.253"),
        };

        check("each offer is a pairing text of this app, and the longest one still fits a QR code", new Body() { @Override public void run() throws Exception {
            for (String text : texts) {
                PhoneLink.Offer.parse(text);
                expect(Qr.encode(text).getWidth() <= 4 * 57 + 17 + 2 * Qr.QUIET_MODULES, "version too large for " + text.length() + " characters");
            }
            expect(texts[0].length() < 200, "an ordinary offer is under 200 characters (PHONE_CLIENT.md section 3): " + texts[0].length());
        } });

        check("what the app draws, the app's reader reads back exactly, and it is still an offer", new Body() { @Override public void run() throws Exception {
            for (String text : texts) {
                int[] size = new int[3];
                String back = read(picture(Qr.encode(text), 6, 0, size), size);
                expect(back.equals(text), "round trip changed the text");
                expect(PhoneLink.Offer.parse(back).name.length() > 0, "the offer does not parse");
            }
        } });

        check("the get-the-app code (Wording.APP_PAGE, FirstRunActivity.appCode) reads back as exactly https://sminarium.com/", new Body() { @Override public void run() throws Exception {
            String page = System.getProperty("appPage"); // tests/test_qr.py reads it from src/Wording.java (Wording needs Android classes)
            expect("https://sminarium.com/".equals(page), "APP_PAGE is " + page);
            int[] size = new int[3];
            expect(read(picture(Qr.encode(page), 6, 0, size), size).equals("https://sminarium.com/"), "round trip changed the website address");
        } });

        check("a quarter, half and three-quarter turn read the same (a phone held any way up)", new Body() { @Override public void run() throws Exception {
            for (int turns = 1; turns <= 3; turns++) {
                int[] size = new int[3];
                String back = read(picture(rotated(Qr.encode(texts[1]), turns), 5, 0, size), size);
                expect(back.equals(texts[1]), turns + " turns");
            }
        } });

        check("a camera plane with rows longer than the picture reads (the row stride of YUV_420_888)", new Body() { @Override public void run() throws Exception {
            int[] size = new int[3];
            String back = read(picture(Qr.encode(texts[2]), 4, 48, size), size);
            expect(back.equals(texts[2]), "padding changed the text");
            expect(size[2] == size[0] + 48, "the test picture has the padding it should");
        } });

        check("the quiet zone is four modules on every side", new Body() { @Override public void run() throws Exception {
            BitMatrix matrix = Qr.encode(texts[0]);
            int n = matrix.getWidth();
            for (int i = 0; i < n; i++) {
                for (int q = 0; q < Qr.QUIET_MODULES; q++) {
                    expect(!matrix.get(i, q) && !matrix.get(i, n - 1 - q) && !matrix.get(q, i) && !matrix.get(n - 1 - q, i), "dark module in the quiet zone");
                }
            }
            expect(matrix.get(Qr.QUIET_MODULES, Qr.QUIET_MODULES), "the first finder pattern starts right after the quiet zone");
        } });

        check("a blank frame has no code, and a text too long for a QR code is refused", new Body() { @Override public void run() throws Exception {
            byte[] blank = new byte[320 * 240];
            Arrays.fill(blank, (byte) 255);
            try {
                read(blank, new int[] {320, 240, 320});
                expect(false, "a blank frame decoded");
            } catch (NotFoundException none) {
                // expected
            }
            try {
                Qr.encode(String.join("", Collections.nCopies(4000, "x")));
                expect(false, "4000 characters were encoded");
            } catch (WriterException tooLong) {
                // expected
            }
        } });

        check("another QR code (a web address) reads, and is refused as a pairing text", new Body() { @Override public void run() throws Exception {
            int[] size = new int[3];
            String back = read(picture(Qr.encode("https://example.com/not-a-pairing-code"), 6, 0, size), size);
            expect(back.equals("https://example.com/not-a-pairing-code"), "the other code did not read");
            try {
                PhoneLink.Offer.parse(back);
                expect(false, "a web address parsed as an offer");
            } catch (java.io.IOException refused) {
                // expected: ScanActivity ignores it with one plain line
            }
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
