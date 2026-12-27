package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.util.zip.CRC32;
import java.util.zip.Deflater;

/**
 * A PNG written one row at a time, so that the tiles of a long page become one long picture without the whole picture in memory (docs/ACP_CLIENT.md "HTML pages"): the phone holds one
 * row of ints, the row before it, and the compressor's buffers, whatever the height. 8-bit RGBA, each row filtered (none, sub or up, whichever leaves the smaller sum) and deflated.
 * Plain Java, no Android classes: the workstation checks it against a reader.
 */
final class AcpPng {
    private AcpPng() { }

    /** The rows from the top: fills {@code argb} (the picture's width) with the next row, as the colour ints of android.graphics.Color (alpha in the top byte, not premultiplied). */
    interface Rows {
        void next(int[] argb) throws IOException;
    }

    /** The most pixels one picture may have: a width and a height whose product is over it is refused before anything is written (12,000 rows of 780 px is 9.4 million). */
    static final long MAX_PIXELS = 64L << 20;

    private static final byte[] SIGNATURE = {(byte) 0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'};
    private static final int CHUNK = 32 * 1024;

    static void write(int width, int height, Rows rows, OutputStream out) throws IOException {
        if (width <= 0 || height <= 0 || (long) width * height > MAX_PIXELS) throw new IOException("the picture's size is not one to write");
        out.write(SIGNATURE);
        byte[] header = new byte[13];
        put(header, 0, width);
        put(header, 4, height);
        header[8] = 8; // bit depth
        header[9] = 6; // RGBA
        chunk(out, "IHDR", header, header.length);

        int stride = width * 4;
        int[] pixels = new int[width];
        byte[] row = new byte[stride], previous = new byte[stride];
        byte[][] filtered = {new byte[stride + 1], new byte[stride + 1], new byte[stride + 1]};
        Deflater deflater = new Deflater(6);
        byte[] buffer = new byte[CHUNK];
        try {
            for (int y = 0; y < height; y++) {
                rows.next(pixels);
                for (int x = 0, i = 0; x < width; x++) {
                    int p = pixels[x];
                    row[i++] = (byte) (p >> 16);
                    row[i++] = (byte) (p >> 8);
                    row[i++] = (byte) p;
                    row[i++] = (byte) (p >>> 24);
                }
                byte[] best = filter(row, previous, filtered);
                deflater.setInput(best, 0, best.length);
                while (!deflater.needsInput()) {
                    int n = deflater.deflate(buffer, 0, buffer.length);
                    if (n > 0) chunk(out, "IDAT", buffer, n);
                }
                byte[] swap = previous;
                previous = row;
                row = swap;
            }
            deflater.finish();
            while (!deflater.finished()) {
                int n = deflater.deflate(buffer, 0, buffer.length);
                if (n > 0) chunk(out, "IDAT", buffer, n);
            }
        } finally {
            deflater.end();
        }
        chunk(out, "IEND", new byte[0], 0);
        out.flush();
    }

    /** The row with the filter type of the smallest sum of absolute values (the usual heuristic), as filter byte + bytes; one of {@code into}. */
    private static byte[] filter(byte[] row, byte[] previous, byte[][] into) {
        int length = row.length;
        byte[] none = into[0], sub = into[1], up = into[2];
        none[0] = 0;
        sub[0] = 1;
        up[0] = 2;
        long sumNone = 0, sumSub = 0, sumUp = 0;
        for (int i = 0; i < length; i++) {
            byte raw = row[i];
            byte left = i >= 4 ? row[i - 4] : 0;
            none[i + 1] = raw;
            byte s = (byte) (raw - left);
            sub[i + 1] = s;
            byte u = (byte) (raw - previous[i]);
            up[i + 1] = u;
            sumNone += Math.abs((int) raw);
            sumSub += Math.abs((int) s);
            sumUp += Math.abs((int) u);
        }
        return sumUp < sumSub && sumUp < sumNone ? up : sumSub < sumNone ? sub : none;
    }

    private static void chunk(OutputStream out, String type, byte[] data, int length) throws IOException {
        byte[] size = new byte[4];
        put(size, 0, length);
        out.write(size);
        byte[] name = {(byte) type.charAt(0), (byte) type.charAt(1), (byte) type.charAt(2), (byte) type.charAt(3)};
        out.write(name);
        out.write(data, 0, length);
        CRC32 crc = new CRC32();
        crc.update(name, 0, 4);
        crc.update(data, 0, length);
        byte[] sum = new byte[4];
        put(sum, 0, (int) crc.getValue());
        out.write(sum);
    }

    private static void put(byte[] into, int at, int value) {
        into[at] = (byte) (value >>> 24);
        into[at + 1] = (byte) (value >>> 16);
        into[at + 2] = (byte) (value >>> 8);
        into[at + 3] = (byte) value;
    }
}
