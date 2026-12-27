package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The small Markdown an agent's answer needs: paragraphs, headings, fenced code blocks, bullet and numbered lists (nested by indent), quotes,
 * rules, GFM pipe tables (a header row, a delimiter row with the alignments, rows of cells that hold the same inline text as a paragraph; a table past
 * the bounds below is shown as text), and inline code, bold, italic and links (a link's text may hold code or emphasis), and the
 * HTML entities a model writes for a symbol (&rarr;, &amp;, &#8594;; not in code). Nothing else is interpreted: no HTML tags, no images,
 * no footnotes. A link keeps its address; the screen decides which ones open (a web address in the phone's browser, a file of the work folder in Files:
 * D62, {@link AcpLinks}) and shows every other link as plain text. Text that opens a
 * marker and never closes it stays as typed, so a half-streamed answer reads sensibly at every step. Plain Java: it makes a model, the screen
 * makes the views.
 */
final class AcpMarkdown {
    enum Type { PARAGRAPH, HEADING, CODE, LIST_ITEM, QUOTE, RULE, TABLE }

    static final class Span {
        final String text;
        final boolean bold, italic, code;
        final String link; // the address, or null

        Span(String text, boolean bold, boolean italic, boolean code, String link) { this.text = text; this.bold = bold; this.italic = italic; this.code = code; this.link = link; }
    }

    static final class Block {
        final Type type;
        final int level; // heading level 1..6, list nesting 0..
        final String marker, language, raw;
        final List<Span> spans;
        /** A table read into cells: the rows (the first is the header), each row {@link #align}.length cells of spans; null for any other block and for a table shown as text. */
        final List<List<List<Span>>> cells;
        /** The alignment of each column of {@link #cells}: {@link #LEFT}, {@link #CENTER} or {@link #RIGHT}. */
        final int[] align;
        private String key; // AcpMarkdown.key, made once

        Block(Type type, int level, String marker, String language, String raw, List<Span> spans) {
            this(type, level, marker, language, raw, spans, null, null);
        }

        Block(Type type, int level, String marker, String language, String raw, List<Span> spans, List<List<List<Span>>> cells, int[] align) {
            this.type = type; this.level = level; this.marker = marker; this.language = language; this.raw = raw; this.spans = spans; this.cells = cells; this.align = align;
        }
    }

    static final int LEFT = 0, CENTER = 1, RIGHT = 2;
    /** Bounds of a table shown as a grid; a table past them is shown as text, whole or (rows past MAX_ROWS) in part, so nothing is dropped. */
    static final int MAX_COLUMNS = 20, MAX_ROWS = 200, MAX_CELL = 500;

    private static final Pattern FENCE = Pattern.compile("^\\s{0,3}(`{3,}|~{3,})\\s*([A-Za-z0-9_+.#-]*).*$");
    private static final Pattern HEADING = Pattern.compile("^\\s{0,3}(#{1,6})\\s+(.*?)\\s*#*\\s*$");
    private static final Pattern ITEM = Pattern.compile("^(\\s*)([-*+]|\\d{1,9}[.)])\\s+(.*)$");
    private static final Pattern QUOTE = Pattern.compile("^\\s{0,3}>\\s?(.*)$");
    private static final Pattern RULE = Pattern.compile("^\\s{0,3}([-*_])(\\s*\\1){2,}\\s*$");
    private static final Pattern TABLE_DELIMITER_CELL = Pattern.compile(":?-+:?");
    private static final Pattern ENTITY = Pattern.compile("^&(#\\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z]{2,8});");
    private static final java.util.Map<String, String> ENTITIES = new java.util.HashMap<>();
    static {
        String[][] known = {{"amp", "&"}, {"lt", "<"}, {"gt", ">"}, {"quot", "\""}, {"apos", "'"}, {"nbsp", "\u00a0"}, {"rarr", "\u2192"}, {"larr", "\u2190"}, {"uarr", "\u2191"},
            {"darr", "\u2193"}, {"harr", "\u2194"}, {"rArr", "\u21d2"}, {"lArr", "\u21d0"}, {"hArr", "\u21d4"}, {"mdash", "\u2014"}, {"ndash", "\u2013"}, {"hellip", "\u2026"},
            {"bull", "\u2022"}, {"middot", "\u00b7"}, {"copy", "\u00a9"}, {"reg", "\u00ae"}, {"trade", "\u2122"}, {"times", "\u00d7"}, {"divide", "\u00f7"}, {"plusmn", "\u00b1"},
            {"deg", "\u00b0"}, {"le", "\u2264"}, {"ge", "\u2265"}, {"ne", "\u2260"}, {"laquo", "\u00ab"}, {"raquo", "\u00bb"}, {"lsquo", "\u2018"}, {"rsquo", "\u2019"},
            {"ldquo", "\u201c"}, {"rdquo", "\u201d"}, {"euro", "\u20ac"}, {"check", "\u2713"}};
        for (String[] pair : known) ENTITIES.put(pair[0], pair[1]);
    }

    private AcpMarkdown() { }

    /**
     * What a block's view is made from: two blocks with the same key look the same (the spans and cells are read from {@code raw}), so a screen that
     * draws a growing answer keeps the views of the blocks whose key did not change (AcpViews.updateMarkdown).
     */
    static String key(Block block) {
        if (block.key == null) block.key = block.type.ordinal() + "\0" + block.level + "\0" + block.marker + "\0" + block.language + "\0" + (block.cells != null) + "\0" + block.raw;
        return block.key;
    }

    static List<Block> parse(String text) { return parsed(text, null).blocks; }

    /**
     * A text read into blocks, with the one place a later read of a longer text may start again: the last line start where the reading began a new block
     * with nothing carried over (no paragraph open, no fence, list, quote or table still running) and whose line is complete (its newline came). Every
     * decision before such a place looked at most at its own line, so the blocks before it stay the same whatever is added after. An earlier place is never
     * the better one, so only the last is kept (no index of every blank line in every answer).
     */
    static final class Parsed {
        final String text;
        final List<Block> blocks;
        final int resumeAt, resumeBlocks; // the char where that line begins (-1: none) and how many blocks come before it

        Parsed(String text, List<Block> blocks, int resumeAt, int resumeBlocks) { this.text = text; this.blocks = blocks; this.resumeAt = resumeAt; this.resumeBlocks = resumeBlocks; }
    }

    /**
     * {@link #parse}, reusing {@code before} (null: none) when {@code text} only adds to its text: the blocks before its resume place are kept as they are
     * (the same objects), and only the rest is read. An answer that streams in is read about once in all, not once per chunk. A text with a carriage
     * return is read whole (its offsets would not match the text's).
     */
    static Parsed parsed(String text, Parsed before) {
        List<Block> out = new ArrayList<>();
        int base = 0;
        if (before != null && before.resumeAt >= 0 && text.indexOf('\r') < 0 && text.startsWith(before.text)) {
            base = before.resumeAt;
            out.addAll(before.blocks.subList(0, before.resumeBlocks));
        }
        String rest = base == 0 ? text.replace("\r\n", "\n").replace('\r', '\n') : text.substring(base);
        String[] lines = rest.split("\n", -1);
        int complete = base + rest.lastIndexOf('\n'); // a line that begins at or before this has its newline
        int resumeAt = -1, resumeBlocks = 0;
        StringBuilder paragraph = new StringBuilder();
        int i = 0, at = base; // at: where lines[i] begins in text
        int lineOf = 0;
        while (i < lines.length) {
            while (lineOf < i) at += lines[lineOf++].length() + 1;
            if (paragraph.length() == 0 && at <= complete) {
                resumeAt = at;
                resumeBlocks = out.size();
            }
            String line = lines[i];
            Matcher fence = FENCE.matcher(line);
            if (fence.matches()) {
                flush(out, paragraph);
                String marker = fence.group(1);
                String language = fence.group(2);
                StringBuilder code = new StringBuilder();
                i++;
                boolean first = true;
                while (i < lines.length && !closes(lines[i], marker)) {
                    if (!first) code.append('\n');
                    code.append(lines[i]);
                    first = false;
                    i++;
                }
                i++; // the closing fence; an unclosed block (still streaming) runs to the end
                out.add(new Block(Type.CODE, 0, "", language, code.toString(), null));
                continue;
            }
            if (line.trim().isEmpty()) { flush(out, paragraph); i++; continue; }
            Matcher heading = HEADING.matcher(line);
            if (heading.matches()) {
                flush(out, paragraph);
                out.add(new Block(Type.HEADING, heading.group(1).length(), "", "", heading.group(2), inline(heading.group(2), 0)));
                i++;
                continue;
            }
            if (RULE.matcher(line).matches() && paragraph.length() == 0) { out.add(new Block(Type.RULE, 0, "", "", "", null)); i++; continue; }
            int[] align = i + 1 < lines.length && line.indexOf('|') >= 0 ? delimiterAlignment(lines[i + 1]) : null;
            if (align != null && splitRow(line, MAX_COLUMNS + 1).size() == align.length) { // a header row with as many cells as the delimiter row has columns
                flush(out, paragraph);
                i = table(out, lines, i, align);
                continue;
            }
            Matcher quote = QUOTE.matcher(line);
            if (quote.matches()) {
                flush(out, paragraph);
                StringBuilder quoted = new StringBuilder(quote.group(1));
                i++;
                while (i < lines.length) {
                    Matcher more = QUOTE.matcher(lines[i]);
                    if (!more.matches()) break;
                    quoted.append('\n').append(more.group(1));
                    i++;
                }
                out.add(new Block(Type.QUOTE, 0, "", "", quoted.toString(), inline(quoted.toString(), 0)));
                continue;
            }
            Matcher item = ITEM.matcher(line);
            if (item.matches()) {
                flush(out, paragraph);
                int level = Math.min(item.group(1).replace("\t", "    ").length() / 2, 6);
                String marker = item.group(2).matches("\\d.*") ? item.group(2) : "\u2022";
                StringBuilder body = new StringBuilder(item.group(3));
                i++;
                while (i < lines.length) { // continuation lines: indented, not a new item, not blank
                    String next = lines[i];
                    if (next.trim().isEmpty() || ITEM.matcher(next).matches() || FENCE.matcher(next).matches() || !next.startsWith("  ")) break;
                    body.append('\n').append(next.trim());
                    i++;
                }
                out.add(new Block(Type.LIST_ITEM, level, marker, "", body.toString(), inline(body.toString(), 0)));
                continue;
            }
            if (paragraph.length() > 0) paragraph.append('\n');
            paragraph.append(line.replaceAll("\\s+$", ""));
            i++;
        }
        flush(out, paragraph);
        return new Parsed(text, out, resumeAt, resumeBlocks);
    }

    // --- tables --------------------------------------------------------------------------------------------------------------

    /**
     * The alignment of each column named by a delimiter row ({@code | :-- | :-: | --: |}, outer pipes optional), or null if the line is not one.
     * At least one pipe is required, so a lone {@code ---} stays a rule. Reads at most MAX_COLUMNS + 1 columns.
     */
    private static int[] delimiterAlignment(String line) {
        if (line.indexOf('|') < 0) return null;
        List<String> cells = splitRow(line, MAX_COLUMNS + 1);
        int[] align = new int[cells.size()];
        for (int c = 0; c < align.length; c++) {
            String cell = cells.get(c);
            if (!TABLE_DELIMITER_CELL.matcher(cell).matches()) return null;
            boolean left = cell.charAt(0) == ':', right = cell.charAt(cell.length() - 1) == ':';
            align[c] = left && right ? CENTER : right ? RIGHT : LEFT;
        }
        return align;
    }

    /** A line a table goes on with: it has a pipe and does not open another block. */
    private static boolean isRowLine(String line) {
        return line.indexOf('|') >= 0 && !line.trim().isEmpty() && !FENCE.matcher(line).matches() && !HEADING.matcher(line).matches()
            && !QUOTE.matcher(line).matches() && !ITEM.matcher(line).matches();
    }

    /**
     * The cells of a table row, trimmed, in one pass over the line. An unescaped pipe ends a cell, also inside a code span (GFM); {@code \|} is a pipe
     * in the cell. The outer pipes are not cells. At most {@code limit} cells are read: the scan stops at the pipe that would start another, so a row
     * of many pipes costs no more than its length.
     */
    private static List<String> splitRow(String row, int limit) {
        String line = row.trim();
        work += line.length();
        List<String> cells = new ArrayList<>();
        StringBuilder cell = new StringBuilder();
        boolean separated = false; // the last character was a separator
        int n = line.length();
        for (int k = line.startsWith("|") ? 1 : 0; k < n; k++) {
            char c = line.charAt(k);
            if (c == '\\' && k + 1 < n && line.charAt(k + 1) == '|') { cell.append('|'); k++; separated = false; continue; }
            if (c == '|') {
                cells.add(cell.toString().trim());
                cell.setLength(0);
                separated = true;
                if (cells.size() >= limit) return cells;
                continue;
            }
            cell.append(c);
            separated = false;
        }
        if (!separated) cells.add(cell.toString().trim());
        return cells;
    }

    /**
     * Reads the table whose header row is lines[start] (its delimiter row is next) and adds it; returns the index after its last row. A table
     * read as a grid has at most MAX_COLUMNS columns, MAX_ROWS rows and MAX_CELL characters a cell; rows past the last are added as a second
     * block of text, and a table with too many columns or a cell too long is added whole as text, as it was written.
     */
    private static int table(List<Block> out, String[] lines, int start, int[] align) {
        int end = start + 2;
        while (end < lines.length && isRowLine(lines[end])) end++;
        int columns = align.length;
        List<List<List<Span>>> rows = new ArrayList<>();
        int used = start; // the last line read into rows
        boolean grid = columns <= MAX_COLUMNS;
        for (int row = start; grid && row < end && rows.size() <= MAX_ROWS; row++) {
            if (row == start + 1) { used = row; continue; } // the delimiter row
            List<String> texts = splitRow(lines[row], columns + 1);
            List<List<Span>> cells = new ArrayList<>();
            for (int c = 0; c < columns; c++) {
                String text = c < texts.size() ? texts.get(c) : ""; // a short row is padded, a long one cut
                if (text.length() > MAX_CELL) { grid = false; break; }
                cells.add(inline(text, 0));
            }
            if (!grid) break;
            rows.add(cells);
            used = row;
        }
        if (!grid) { out.add(new Block(Type.TABLE, 0, "", "", joinRows(lines, start, end), null)); return end; }
        out.add(new Block(Type.TABLE, 0, "", "", joinRows(lines, start, used + 1), null, rows, align));
        if (used + 1 < end) out.add(new Block(Type.TABLE, 0, "", "", joinRows(lines, used + 1, end), null));
        return end;
    }

    private static String joinRows(String[] lines, int from, int to) {
        StringBuilder out = new StringBuilder();
        for (int k = from; k < to; k++) {
            if (k > from) out.append('\n');
            out.append(lines[k].trim());
        }
        return out.toString();
    }

    private static boolean closes(String line, String marker) {
        String t = line.trim();
        return t.length() >= marker.length() && t.charAt(0) == marker.charAt(0) && t.matches(Pattern.quote(String.valueOf(marker.charAt(0))) + "{" + marker.length() + ",}");
    }

    private static void flush(List<Block> out, StringBuilder paragraph) {
        if (paragraph.length() == 0) return;
        String text = paragraph.toString();
        out.add(new Block(Type.PARAGRAPH, 0, "", "", text, inline(text, 0)));
        paragraph.setLength(0);
    }

    // --- inline --------------------------------------------------------------------------------------------------------------

    /** The spans of a line of text: code, bold, italic and links; markers that never close stay as text. */
    static List<Span> inline(String text, int depth) {
        List<Span> out = new ArrayList<>();
        inline(text, depth, false, false, out);
        return merge(out);
    }

    /**
     * The work inline recognition has done: characters looked at plus characters copied (the address of an accepted link, the text inside it,
     * what the bold, italic and code scans passed over), counted so a test can bound it by the text's length instead of timing it. Only the
     * one thread that renders reads or resets it. Every scan goes through {@link #indexOf} or {@link Closers#event}, which count what they look
     * at, so any closer built on them, this one or a slower one, is counted the same way.
     */
    static long work;

    /** {@code text.indexOf(what, from)}, counting the characters it passed over. */
    private static int indexOf(String text, String what, int from) {
        int at = text.indexOf(what, from);
        work += (at < 0 ? text.length() : at) - from + what.length();
        return at;
    }

    private static void inline(String text, int depth, boolean bold, boolean italic, List<Span> out) {
        StringBuilder plain = new StringBuilder();
        Links links = new Links(text);
        Closers closers = new Closers(text);
        int i = 0, n = text.length();
        while (i < n) {
            char c = text.charAt(i);
            if (c == '\\' && i + 1 < n && "\\`*_{}[]()#+-.!|~>".indexOf(text.charAt(i + 1)) >= 0) { plain.append(text.charAt(i + 1)); i += 2; continue; }
            if (c == '`') {
                int run = 1;
                while (i + run < n && text.charAt(i + run) == '`') run++;
                String ticks = text.substring(i, i + run);
                int close = closers.tickClose(i + run, run, ticks);
                if (close >= i + run) {
                    flushPlain(out, plain, bold, italic);
                    String code = text.substring(i + run, close);
                    if (code.length() > 1 && code.startsWith(" ") && code.endsWith(" ")) code = code.substring(1, code.length() - 1);
                    out.add(new Span(code, bold, italic, true, null));
                    i = close + run;
                    continue;
                }
                plain.append(ticks);
                i += run;
                continue;
            }
            if (depth < 4 && (text.startsWith("**", i) || text.startsWith("__", i))) {
                String mark = text.substring(i, i + 2);
                int close = indexOf(text, mark, i + 2);
                if (close > i + 2 && !Character.isWhitespace(text.charAt(i + 2)) && !Character.isWhitespace(text.charAt(close - 1)) && boundary(text, i, close + 2, mark.charAt(0))) {
                    flushPlain(out, plain, bold, italic);
                    inline(text.substring(i + 2, close), depth + 1, true, italic, out);
                    i = close + 2;
                    continue;
                }
            }
            if (depth < 4 && (c == '*' || c == '_') && i + 1 < n && !Character.isWhitespace(text.charAt(i + 1)) && text.charAt(i + 1) != c) {
                int close = closers.closer(i, c);
                if (close > 0 && boundary(text, i, close + 1, c)) {
                    flushPlain(out, plain, bold, italic);
                    inline(text.substring(i + 1, close), depth + 1, bold, true, out);
                    i = close + 1;
                    continue;
                }
            }
            if (c == '[') {
                int close = links.closeOf(i);
                if (close > i + 1 && links.valid(close)) {
                    flushPlain(out, plain, bold, italic);
                    List<Span> inner = new ArrayList<>();
                    work += close - i - 1;
                    inline(text.substring(i + 1, close), depth + 1, bold, italic, inner);
                    String url = links.url(close);
                    for (Span part : inner) out.add(new Span(part.text, part.bold, part.italic, part.code, url)); // code or emphasis in the link text keeps its look
                    i = links.end(close);
                    continue;
                }
            }
            if (c == '&') {
                Matcher entity = ENTITY.matcher(text.substring(i, Math.min(n, i + 12)));
                String decoded = entity.find() ? decode(entity.group(1)) : null;
                if (decoded != null) { plain.append(decoded); i += entity.end(); continue; }
            }
            plain.append(c);
            i++;
        }
        flushPlain(out, plain, bold, italic);
    }

    /**
     * Where links in one text close, found without copying the text and without looking at the same characters twice: the first ']' after an
     * opener is remembered for every later opener before it, a text with no ']' left is known after one scan, and what follows a ']' is
     * read once per ']'. So a text of many unmatched '[' costs a number of steps in proportion to its length, not its square.
     */
    private static final class Links {
        private final String text;
        private int closeFrom = -1, closeAt = -1;
        private boolean noneLeft;
        private int targetFor = -1, targetFrom = -1, targetTo = -1, targetEnd = -1;
        private final int[][] scans = {{0, -1}, {0, -1}, {0, -1}};

        Links(String text) { this.text = text; }

        /** The index of the first ']' after {@code open}, or -1. */
        int closeOf(int open) {
            if (noneLeft) return -1;
            if (closeAt > open) return closeAt;
            closeAt = indexOf(text, "]", open + 1);
            if (closeAt < 0) { noneLeft = true; return -1; }
            return closeAt;
        }

        /** The first index at or after {@code from} where {@code kind} holds (0: ')' or white space, 1: not white space, 2: a quote), or the text's length. Answers are remembered: a scan over a stretch is never done twice. */
        private int scan(int kind, int from) {
            int[] cache = scans[kind];
            if (cache[1] >= 0 && from >= cache[0] && from <= cache[1]) return cache[1];
            int n = text.length(), j = from;
            while (j < n) {
                char c = text.charAt(j);
                boolean hit = kind == 0 ? c == ')' || Character.isWhitespace(c) : kind == 1 ? !Character.isWhitespace(c) : c == '"';
                if (hit) break;
                j++;
            }
            work += j - from + 1;
            cache[0] = from; cache[1] = j;
            return j;
        }

        /**
         * True if the link whose text ends at {@code close} has an immediate "(address)" or "(address \"title\")". Decided by indices alone: the
         * address is not copied here, so a target that turns out not to be one costs only the characters looked at.
         */
        boolean valid(int close) {
            if (targetFor != close) {
                targetFor = close;
                targetFrom = targetTo = targetEnd = -1;
                int n = text.length(), j = close + 1;
                if (j < n && text.charAt(j) == '(') {
                    int from = j + 1;
                    j = scan(0, from);
                    if (j > from && j < n) {
                        if (text.charAt(j) == ')') { targetFrom = from; targetTo = j; targetEnd = j + 1; }
                        else {
                            int k = scan(1, j);
                            if (k < n && text.charAt(k) == '"') {
                                int quote = scan(2, k + 1);
                                if (quote < n && quote + 1 < n && text.charAt(quote + 1) == ')') { targetFrom = from; targetTo = j; targetEnd = quote + 2; }
                            }
                        }
                    }
                }
            }
            return targetEnd >= 0;
        }

        /** The address of a link {@link #valid} accepted: the one copy made for it. */
        String url(int close) {
            valid(close);
            work += targetTo - targetFrom;
            return text.substring(targetFrom, targetTo);
        }

        int end(int close) { valid(close); return targetEnd; }
    }

    /** The text of an entity body (the part between the {@code &} and the {@code ;}), or null if it is not one this knows. */
    private static String decode(String body) {
        if (body.charAt(0) != '#') return ENTITIES.get(body);
        try {
            int code = body.charAt(1) == 'x' || body.charAt(1) == 'X' ? Integer.parseInt(body.substring(2), 16) : Integer.parseInt(body.substring(1));
            if (code < 0x20 && code != '\t' && code != '\n' || code > 0x10ffff || code >= 0xd800 && code <= 0xdfff) return null;
            return new String(Character.toChars(code));
        } catch (NumberFormatException broken) {
            return null;
        }
    }

    /**
     * Where single markers and code spans close in one text, without scanning the same characters again for each opener. A single marker's
     * closer is the first position at or after the opener's second character that is a valid close, with a code span passed over whole (and
     * no closer at all if its backtick never closes). That depends on the position only, so one pass lists, for each marker, the positions
     * where something happens (a backtick, or a valid close) and what a scan starting at each of them answers. Openers are met in text
     * order, so each marker keeps a cursor into that list that only moves forward: all the openers of one marker together cost one walk over
     * the list, not a search each. Likewise one pass over the backticks answers every later "is there another run this long" without
     * searching. So a text of many unmatched '*a ' or '_a ' openers, or backtick runs that never close, costs a number of steps in
     * proportion to its length, not its square. Nothing is built until the first opener of that kind.
     */
    private static final class Closers {
        private final String text;
        private final int[][] at = new int[2][], answer = new int[2][];
        private final int[] cursor = new int[2];
        private int[] tail;

        Closers(String text) { this.text = text; }

        /** The index of the single marker that closes an italic opened at {@code open}, or -1. */
        int closer(int open, char mark) {
            int which = mark == '*' ? 0 : 1;
            if (at[which] == null) build(which, mark);
            int[] events = at[which];
            int low = cursor[which];
            while (low < events.length && events[low] < open + 2) { low++; work++; }
            cursor[which] = low;
            work++;
            return low < events.length ? answer[which][low] : -1;
        }

        private void build(int which, char mark) {
            int n = text.length();
            int count = 0;
            for (int j = 1; j < n; j++) if (event(text, j, mark)) count++;
            int[] events = new int[count], result = new int[count];
            int k = 0;
            for (int j = 1; j < n; j++) if (event(text, j, mark)) events[k++] = j;
            int nextTick = -1;
            for (k = count - 1; k >= 0; k--) {
                if (text.charAt(events[k]) != '`') { result[k] = events[k]; continue; }
                int resume = nextTick + 1;
                result[k] = nextTick < 0 || resume >= count ? -1 : result[resume];
                nextTick = k;
            }
            at[which] = events;
            answer[which] = result;
        }

        /** True if something happens at {@code j}: a backtick, or a valid close of {@code mark}. One look at one position. */
        private static boolean event(String text, int j, char mark) {
            work++;
            char c = text.charAt(j);
            if (c == '`') return true;
            return c == mark && !Character.isWhitespace(text.charAt(j - 1)) && (j + 1 >= text.length() || text.charAt(j + 1) != mark);
        }

        /**
         * The index where a run of {@code run} backticks ({@code ticks}) next appears at or after {@code from} (just past a whole run, so no
         * run begins before it), or -1. A failed search builds, once, the longest run at or after each position, so a later run is known
         * to have no partner at once.
         */
        int tickClose(int from, int run, String ticks) {
            if (tail == null) {
                int close = indexOf(text, ticks, from);
                if (close >= 0) return close;
                int n = text.length();
                work += n; // the pass below over every position
                tail = new int[n + 1];
                int current = 0;
                for (int p = n - 1; p >= 0; p--) {
                    current = text.charAt(p) == '`' ? current + 1 : 0;
                    tail[p] = Math.max(current, tail[p + 1]);
                }
                return -1;
            }
            work++;
            if (tail[from] < run) return -1;
            return indexOf(text, ticks, from);
        }
    }

    /** An underscore marker must stand at a word edge on both sides, so snake_case words are left alone. */
    private static boolean boundary(String text, int open, int after, char mark) {
        if (mark != '_') return true;
        boolean before = open == 0 || !Character.isLetterOrDigit(text.charAt(open - 1));
        boolean next = after >= text.length() || !Character.isLetterOrDigit(text.charAt(after));
        return before && next;
    }

    private static void flushPlain(List<Span> out, StringBuilder plain, boolean bold, boolean italic) {
        if (plain.length() == 0) return;
        out.add(new Span(plain.toString(), bold, italic, false, null));
        plain.setLength(0);
    }

    private static List<Span> merge(List<Span> spans) {
        List<Span> out = new ArrayList<>();
        StringBuilder joined = null; // the text of the span at the end of out while more of the same look is still being added to it
        for (Span span : spans) {
            Span last = out.isEmpty() ? null : out.get(out.size() - 1);
            if (last != null && last.link == null && span.link == null && !last.code && !span.code && last.bold == span.bold && last.italic == span.italic) {
                if (joined == null) joined = new StringBuilder(last.text);
                joined.append(span.text);
                work += span.text.length();
            } else {
                if (joined != null) { settle(out, joined); joined = null; }
                out.add(span);
            }
        }
        if (joined != null) settle(out, joined);
        return out;
    }

    private static void settle(List<Span> out, StringBuilder joined) {
        Span last = out.get(out.size() - 1);
        out.set(out.size() - 1, new Span(joined.toString(), last.bold, last.italic, false, null));
    }
}
