package com.vokativ.phoneagent.authlab;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * The durable event log of one ACP session: log.jsonl, one event per line, each line starting {"seq":N,. Append-only; the file
 * is the truth for head and tail (the session's state.json only caches them), so a crash between an append and a state write
 * loses nothing. In memory there is an index of seq and byte offset per event, built by one pass over the file at open; reading
 * a page seeks into the file. A torn last line (the process died mid-write) is cut off at open.
 *
 * Not thread safe: AcpSession calls it with its own lock held.
 *
 * Seq numbers are gap-free when written. Compaction (compact(), docs/ACP.md section 5.4) rewrites the oldest part in transcript
 * form, which merges events, so retained seqs can have holes; rawFrom is the first seq at which events are still as written. A
 * reader whose cursor is before rawFrom is told to fetch the transcript.
 */
final class AcpLog {
    private static final byte[] PREFIX = "{\"seq\":".getBytes(StandardCharsets.US_ASCII);

    private final File file;
    private OutputStream out;
    private long[] seqs = new long[256], offsets = new long[256];
    private int count;
    private long length, head, rawFrom, lastTrimLength;

    AcpLog(File dir) { file = new File(dir, "log.jsonl"); }

    /** Opens the file (made if missing) and indexes it. headFloor: the highest seq the state file knew of; seqs never go below it. */
    void open(long headFloor, long rawFromFloor) throws IOException {
        count = 0; length = 0; head = headFloor;
        if (!file.exists() && !file.createNewFile()) throw new IOException("cannot create " + file);
        long good = 0;
        try (InputStream in = new java.io.FileInputStream(file)) {
            byte[] chunk = new byte[1 << 16];
            ByteArrayOutputStream prefix = new ByteArrayOutputStream(); // the first bytes of the line being read: enough to find its seq
            long lineStart = 0, position = 0;
            boolean torn = false, empty = true;
            int n;
            scan:
            while ((n = in.read(chunk)) > 0) {
                for (int i = 0; i < n; i++, position++) {
                    byte b = chunk[i];
                    if (b != '\n') {
                        if (prefix.size() < 40) prefix.write(b);
                        empty = false;
                        continue;
                    }
                    long seq = seqOf(prefix.toByteArray());
                    if (seq < 0 || (count > 0 && seq <= seqs[count - 1])) { torn = true; break scan; }
                    add(seq, lineStart);
                    lineStart = position + 1;
                    good = lineStart;
                    prefix.reset();
                    empty = true;
                }
            }
            if (torn || !empty) { // a partial or damaged tail: everything from `good` on is not an event
                try (RandomAccessFile cut = new RandomAccessFile(file, "rw")) { cut.setLength(good); }
            }
        }
        length = good;
        if (count > 0) head = Math.max(head, seqs[count - 1]);
        rawFrom = count == 0 ? head + 1 : Math.max(seqs[0], Math.min(rawFromFloor, seqs[count - 1]));
        lastTrimLength = 0;
        out = new FileOutputStream(file, true);
    }

    private static long seqOf(byte[] line) {
        if (line.length < PREFIX.length + 2) return -1;
        for (int i = 0; i < PREFIX.length; i++) if (line[i] != PREFIX[i]) return -1;
        long seq = 0;
        int i = PREFIX.length;
        for (; i < line.length && line[i] >= '0' && line[i] <= '9' && i - PREFIX.length < 18; i++) seq = seq * 10 + (line[i] - '0');
        return i == PREFIX.length || i >= line.length || line[i] != ',' ? -1 : seq;
    }

    private void add(long seq, long offset) {
        if (count == seqs.length) { seqs = Arrays.copyOf(seqs, count * 2); offsets = Arrays.copyOf(offsets, count * 2); }
        seqs[count] = seq; offsets[count] = offset; count++;
    }

    void close() {
        try { if (out != null) out.close(); } catch (IOException ignored) { }
        out = null;
    }

    long head() { return head; }
    long tail() { return count == 0 ? head + 1 : seqs[0]; }
    long rawFrom() { return rawFrom; }
    long length() { return length; }
    int count() { return count; }
    long nextSeq() { return head + 1; }

    /** Appends one event; line is its JSON (starting {"seq":seq,) without a newline. */
    void append(long seq, String line) throws IOException {
        if (seq <= head) throw new IllegalStateException("seq " + seq + " is not above " + head);
        byte[] bytes = (line + "\n").getBytes(StandardCharsets.UTF_8);
        out.write(bytes);
        out.flush();
        add(seq, length);
        length += bytes.length;
        head = seq;
    }

    /** Index of the first event with a seq above after (count if none). */
    private int firstAfter(long after) {
        int low = 0, high = count;
        while (low < high) {
            int mid = (low + high) >>> 1;
            if (seqs[mid] > after) high = mid; else low = mid + 1;
        }
        return low;
    }

    /** The lines of events with seq above after, ascending: at most limit of them and at most maxBytes, but at least one if there is one. */
    List<String> page(long after, int limit, long maxBytes) throws IOException {
        List<String> lines = new ArrayList<String>();
        int from = firstAfter(after), to = from;
        while (to < count && to - from < limit && (to == from || (end(to) - offsets[from]) <= maxBytes)) to++;
        if (to == from) return lines;
        readLines(from, to, lines);
        return lines;
    }

    /** Older logs or compacted tool updates can hold one event larger than the phone's entire page. Keep its cursor, not its body. */
    static String pageLine(String line) {
        long limit = AcpBroker.PAGE_BYTES - 1024;
        if ((long) line.length() * 3 <= limit || AcpJson.utf8Length(line) <= limit) return line;
        Map<String, Object> event = AcpJson.map(AcpJson.parse(line));
        return AcpJson.write(AcpJson.object("seq", event.get("seq"), "t", event.get("t"), "epoch", event.get("epoch"),
            "kind", "host", "event", AcpJson.object("type", "oversized_event_omitted")));
    }

    private long end(int index) { return (index + 1 < count ? offsets[index + 1] : length); }

    private void readLines(int from, int to, List<String> into) throws IOException {
        long start = offsets[from], stop = end(to - 1);
        byte[] bytes = new byte[(int) (stop - start)];
        try (RandomAccessFile in = new RandomAccessFile(file, "r")) {
            in.seek(start);
            in.readFully(bytes);
        }
        int lineStart = 0;
        for (int i = 0; i < bytes.length; i++) {
            if (bytes[i] == '\n') { into.add(new String(bytes, lineStart, i - lineStart, StandardCharsets.UTF_8)); lineStart = i + 1; }
        }
    }

    /** Every retained event, parsed. */
    List<Map<String, Object>> events() throws IOException {
        List<String> lines = new ArrayList<String>();
        if (count > 0) readLines(0, count, lines);
        List<Map<String, Object>> events = new ArrayList<Map<String, Object>>();
        for (String line : lines) events.add(AcpJson.map(AcpJson.parse(line)));
        return events;
    }

    /** Replaces the file by these events (ascending, the newest of the old file included), atomically, and re-indexes. */
    void rewrite(List<Map<String, Object>> events, long newRawFrom) throws IOException {
        File temp = new File(file.getParentFile(), "log.jsonl.tmp");
        long[] newSeqs = new long[Math.max(256, events.size())], newOffsets = new long[newSeqs.length];
        long offset = 0;
        try (FileOutputStream fresh = new FileOutputStream(temp)) {
            int i = 0;
            for (Map<String, Object> event : events) {
                byte[] bytes = (AcpJson.write(event) + "\n").getBytes(StandardCharsets.UTF_8);
                fresh.write(bytes);
                newSeqs[i] = AcpTranscript.seq(event); newOffsets[i] = offset;
                offset += bytes.length;
                i++;
            }
            fresh.getFD().sync();
        }
        close();
        Files.move(temp.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        seqs = newSeqs; offsets = newOffsets; count = events.size(); length = offset;
        rawFrom = events.isEmpty() ? head + 1 : Math.max(seqs[0], newRawFrom);
        out = new FileOutputStream(file, true);
    }

    /**
     * Keeps the file near cap bytes (docs/ACP.md section 5.5). First the oldest part, everything before the newest turn,
     * is rewritten in transcript form; if that is not enough the oldest whole turns of it are dropped, never the newest turn
     * (it may still be running). The newest event always stays. A turn starts as AcpTranscript.startsTurn says (a client session/prompt event that
     * is not queued, a host turn_started from the queue); the events
     * before the first one count as a turn of their own. Returns true if the file was rewritten. A turn that alone is much larger
     * than the cap is cut event by event from its start at twice the cap (the only way to bound the file), and the newest
     * event is kept even when it is itself over the cap.
     */
    boolean enforceCap(long cap) throws IOException {
        if (length <= cap || length < lastTrimLength + cap / 4) return false;
        List<Map<String, Object>> events = events();
        int newest = 0; // index of the newest turn's first event
        for (int i = 0; i < events.size(); i++) if (AcpTranscript.startsTurn(events.get(i))) newest = i;
        List<Map<String, Object>> old = new ArrayList<Map<String, Object>>(events.subList(0, newest));
        List<Map<String, Object>> current = new ArrayList<Map<String, Object>>(events.subList(newest, events.size()));
        long keepRaw = current.isEmpty() ? head + 1 : AcpTranscript.seq(current.get(0));
        List<Map<String, Object>> kept = new ArrayList<Map<String, Object>>(AcpTranscript.compact(old));
        long size = sizeOf(kept) + sizeOf(current);
        // Whole old turns, oldest first.
        while (size > cap && !kept.isEmpty()) {
            int next = 1;
            while (next < kept.size() && !AcpTranscript.startsTurn(kept.get(next))) next++;
            for (int i = 0; i < next; i++) size -= lineLength(kept.get(i));
            kept = new ArrayList<Map<String, Object>>(kept.subList(next, kept.size()));
        }
        // The newest turn alone is far over the cap: cut it from its start, keeping its newest event.
        while (size > 2 * cap && current.size() > 1) size -= lineLength(current.remove(0));
        List<Map<String, Object>> all = new ArrayList<Map<String, Object>>(kept);
        all.addAll(current);
        rewrite(all, keepRaw);
        lastTrimLength = length;
        return true;
    }

    private static long lineLength(Map<String, Object> event) { return AcpJson.utf8Length(AcpJson.write(event)) + 1; }

    private static long sizeOf(List<Map<String, Object>> events) {
        long size = 0;
        for (Map<String, Object> event : events) size += lineLength(event);
        return size;
    }
}
