package com.vokativ.phoneagent.authlab;

import java.io.EOFException;
import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * Reads a session's work directory as the host sends it (GET .../files: a tar stream, docs/ACP.md section 4) from a file, to list what is in it
 * and read one text file. Nothing is extracted to disk: a file is read out of the archive into memory, at most {@link #MAX_TEXT} bytes of it
 * (the work directory is made by an agent, so its names and sizes are data to be shown, never trusted as paths). Understands ustar, GNU long
 * names and pax {@code path} and {@code size} records, which is what the host's tar writers produce; whether the archive ended with tar's
 * end marker is reported, because the host sends no length and a dropped connection looks like a normal end.
 */
final class AcpTar {
    static final int MAX_TEXT = 256 * 1024, MAX_ENTRIES = 5000;

    static final class Entry {
        final String name;
        final long size, offset;
        final boolean directory;

        Entry(String name, long size, long offset, boolean directory) { this.name = name; this.size = size; this.offset = offset; this.directory = directory; }
    }

    static final class Listing {
        final List<Entry> entries = new ArrayList<>();
        boolean complete, truncatedList;
    }

    private AcpTar() { }

    static Listing list(File archive) throws IOException {
        Listing listing = new Listing();
        try (RandomAccessFile in = new RandomAccessFile(archive, "r")) {
            long length = in.length(), at = 0;
            String longName = null, paxPath = null;
            long paxSize = -1;
            byte[] header = new byte[512];
            int zeros = 0;
            while (at + 512 <= length) {
                in.seek(at);
                in.readFully(header);
                at += 512;
                if (isZero(header)) {
                    zeros++;
                    if (zeros >= 2) { listing.complete = true; break; }
                    continue;
                }
                zeros = 0;
                String name = cString(header, 0, 100);
                String prefix = cString(header, 345, 155);
                if (!prefix.isEmpty() && "ustar".equals(cString(header, 257, 5))) name = prefix + "/" + name;
                long size = size(header);
                char type = header[156] == 0 ? '0' : (char) header[156];
                long dataLength = size;
                long padded = (dataLength + 511) / 512 * 512;
                if (type == 'L' || type == 'x' || type == 'g') {
                    if (size > 64 * 1024 || at + size > length) throw new IOException("the archive is damaged");
                    byte[] data = new byte[(int) size];
                    in.seek(at);
                    in.readFully(data);
                    if (type == 'L') longName = cString(data, 0, data.length);
                    else if (type == 'x') { String[] found = pax(data); if (found[0] != null) paxPath = found[0]; if (found[1] != null) paxSize = Long.parseLong(found[1]); }
                    at += padded;
                    continue;
                }
                if (longName != null) { name = longName; longName = null; }
                if (paxPath != null) { name = paxPath; paxPath = null; }
                if (paxSize >= 0) { dataLength = paxSize; padded = (dataLength + 511) / 512 * 512; paxSize = -1; }
                boolean directory = type == '5' || name.endsWith("/");
                boolean file = type == '0' || type == '7';
                if ((file || directory) && !name.isEmpty()) {
                    if (listing.entries.size() >= MAX_ENTRIES) listing.truncatedList = true;
                    else listing.entries.add(new Entry(cleanName(name), directory ? 0 : dataLength, at, directory));
                }
                if (!directory && !(type == '1' || type == '2')) at += padded; // a link has no data; the size field of one is not a length
                if (at > length && !directory) throw new EOFException("the archive ends inside a file");
            }
        }
        return listing;
    }

    /** Up to {@code max} bytes of a file of the archive. */
    static byte[] read(File archive, Entry entry, int max) throws IOException {
        int count = (int) Math.min(entry.size, max);
        byte[] data = new byte[count];
        try (RandomAccessFile in = new RandomAccessFile(archive, "r")) {
            in.seek(entry.offset);
            in.readFully(data);
        }
        return data;
    }

    /** True if the bytes look like text: no NUL, and (almost) all valid UTF-8. */
    static boolean looksLikeText(byte[] data) {
        for (byte b : data) if (b == 0) return false;
        String text = new String(data, StandardCharsets.UTF_8);
        int bad = 0;
        for (int i = 0; i < text.length(); i++) if (text.charAt(i) == '\uFFFD') bad++;
        return bad <= Math.max(1, text.length() / 200);
    }

    /** A name for display: no leading "./" or "/", never an empty string. */
    static String cleanName(String name) {
        String n = name;
        while (n.startsWith("./")) n = n.substring(2);
        while (n.startsWith("/")) n = n.substring(1);
        return n.isEmpty() ? "." : n;
    }

    private static boolean isZero(byte[] block) {
        for (byte b : block) if (b != 0) return false;
        return true;
    }

    private static String cString(byte[] data, int from, int length) {
        int end = from;
        while (end < from + length && end < data.length && data[end] != 0) end++;
        return new String(data, from, end - from, StandardCharsets.UTF_8);
    }

    private static long size(byte[] header) throws IOException {
        if ((header[124] & 0x80) != 0) { // base-256, for sizes over 8 GiB
            long value = header[124] & 0x7f;
            for (int i = 125; i < 136; i++) value = (value << 8) | (header[i] & 0xff);
            if (value < 0) throw new IOException("the archive is damaged");
            return value;
        }
        String text = cString(header, 124, 12).trim();
        if (text.isEmpty()) return 0;
        try { return Long.parseLong(text, 8); } catch (NumberFormatException bad) { throw new IOException("the archive is damaged"); }
    }

    /** The "path" and "size" of a pax extended header ("<length> <key>=<value>\n" records); null where absent. */
    private static String[] pax(byte[] data) {
        String[] out = new String[2];
        int at = 0;
        while (at < data.length) {
            int space = at;
            while (space < data.length && data[space] != ' ') space++;
            int length;
            try { length = Integer.parseInt(new String(data, at, space - at, StandardCharsets.US_ASCII)); } catch (NumberFormatException bad) { break; }
            if (length <= 0 || at + length > data.length) break;
            String record = new String(data, space + 1, at + length - space - 2, StandardCharsets.UTF_8);
            int eq = record.indexOf('=');
            if (eq > 0) {
                if (record.substring(0, eq).equals("path")) out[0] = record.substring(eq + 1);
                if (record.substring(0, eq).equals("size")) out[1] = record.substring(eq + 1);
            }
            at += length;
        }
        return out;
    }
}
