package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * What the screens show of an agent's text and files, on the workstation: Markdown (src/AcpMarkdown.java), line diffs (AcpDiff) and the
 * work directory's tar (AcpTar, over tars built here in memory and written to a temporary file). Prints PASS or FAIL per check
 * (tests/test_acp_render.py reads them), ALL PASS at the end. Only behaviour.
 */
public final class AcpRenderCheck extends AcpKit {
    // --- markdown helpers --------------------------------------------------------------------------------------------------

    static String plain(AcpMarkdown.Block block) {
        StringBuilder out = new StringBuilder();
        if (block.spans != null) for (AcpMarkdown.Span span : block.spans) out.append(span.text);
        return out.toString();
    }

    static String spansOf(AcpMarkdown.Block block) {
        StringBuilder out = new StringBuilder();
        if (block.spans != null) for (AcpMarkdown.Span span : block.spans) out.append(span.text).append('/').append(flags(span)).append('/').append(span.link).append(';');
        if (block.cells != null) for (List<List<AcpMarkdown.Span>> row : block.cells) for (List<AcpMarkdown.Span> cell : row) { for (AcpMarkdown.Span span : cell) out.append(span.text).append('/').append(flags(span)); out.append('|'); }
        return out.toString();
    }

    static String flags(AcpMarkdown.Span span) { return (span.bold ? "b" : "") + (span.italic ? "i" : "") + (span.code ? "c" : "") + (span.link != null ? "l" : ""); }

    /** The spans as text{flags} for a short comparison. */
    static String spans(String text) {
        StringBuilder out = new StringBuilder();
        for (AcpMarkdown.Span span : AcpMarkdown.inline(text, 0)) out.append(span.text).append("{").append(flags(span)).append("}");
        return out.toString();
    }

    /**
     * CPU time of the calling thread in nanoseconds: what the code under test costs, not how long a loaded machine took to schedule it.
     * This check only runs on the workstation's JVM, so the management bean is used directly. The clock is chosen once for the whole run, so a
     * measurement never subtracts readings of two different clocks: the thread CPU clock when the JVM supports it (turned on when it is
     * supported but disabled: a disabled clock answers -1 to every reading, every duration would be 0 and the complexity guard would pass for
     * any code), otherwise the wall clock throughout. A negative CPU reading is an error, never a time.
     */
    static final boolean CPU_CLOCK = chooseCpuClock();

    private static boolean chooseCpuClock() {
        java.lang.management.ThreadMXBean bean = java.lang.management.ManagementFactory.getThreadMXBean();
        if (!bean.isCurrentThreadCpuTimeSupported()) return false;
        if (!bean.isThreadCpuTimeEnabled()) bean.setThreadCpuTimeEnabled(true);
        return bean.isThreadCpuTimeEnabled() && bean.getCurrentThreadCpuTime() >= 0;
    }

    static long cpuNanos() {
        if (!CPU_CLOCK) return System.nanoTime();
        long reading = java.lang.management.ManagementFactory.getThreadMXBean().getCurrentThreadCpuTime();
        if (reading < 0) throw new AssertionError("the thread CPU clock answered " + reading + " after it was chosen");
        return reading;
    }

    static List<AcpMarkdown.Block> blocks(String text) { return AcpMarkdown.parse(text); }

    // --- tar helpers -------------------------------------------------------------------------------------------------------

    static void put(byte[] block, int at, String text) {
        byte[] bytes = text.getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(bytes, 0, block, at, bytes.length);
    }

    /** One 512-byte header; {@code size} is the text of the size field. */
    static byte[] header(String name, char type, String size, String prefix) {
        byte[] header = new byte[512];
        byte[] raw = name.getBytes(StandardCharsets.UTF_8);
        System.arraycopy(raw, 0, header, 0, Math.min(raw.length, 100));
        put(header, 100, "0000644");
        put(header, 108, "0000000");
        put(header, 116, "0000000");
        put(header, 124, size);
        put(header, 136, "00000000000");
        header[156] = (byte) type;
        put(header, 257, "ustar");
        put(header, 263, "00");
        if (!prefix.isEmpty()) put(header, 345, prefix);
        Arrays.fill(header, 148, 156, (byte) ' ');
        long sum = 0;
        for (byte b : header) sum += b & 0xff;
        put(header, 148, String.format("%06o", sum));
        header[154] = 0;
        header[155] = ' ';
        return header;
    }

    /** A header and its data padded to 512, as one run of bytes. */
    static byte[] entry(String name, char type, byte[] data, String prefix) {
        byte[] out = new byte[512 + (data.length + 511) / 512 * 512];
        System.arraycopy(header(name, type, String.format("%011o", data.length), prefix), 0, out, 0, 512);
        System.arraycopy(data, 0, out, 512, data.length);
        return out;
    }

    static byte[] concat(byte[]... parts) {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        for (byte[] part : parts) out.write(part, 0, part.length);
        return out.toByteArray();
    }

    static byte[] end() { return new byte[1024]; }

    /** A tar in memory of plain files, with the end marker. */
    static byte[] build(String[] names, byte[][] contents) {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        for (int i = 0; i < names.length; i++) {
            byte[] one = entry(names[i], '0', contents[i], "");
            out.write(one, 0, one.length);
        }
        out.write(end(), 0, 1024);
        return out.toByteArray();
    }

    /** One pax record "<length> key=value\n", the length counting itself. */
    static byte[] pax(String key, String value) {
        String body = " " + key + "=" + value + "\n";
        int length = body.getBytes(StandardCharsets.UTF_8).length;
        int digits = String.valueOf(length).length();
        if (String.valueOf(length + digits).length() != digits) digits++;
        return (String.valueOf(length + digits) + body).getBytes(StandardCharsets.UTF_8);
    }

    static byte[] text(String s) { return s.getBytes(StandardCharsets.UTF_8); }

    static byte[] filled(int n, char c) {
        byte[] out = new byte[n];
        Arrays.fill(out, (byte) c);
        return out;
    }

    interface TarBody { void run(File file) throws Exception; }

    static void withTar(byte[] tar, TarBody body) throws Exception {
        File file = File.createTempFile("acp-tar-check", ".tar");
        try {
            Files.write(file.toPath(), tar);
            body.run(file);
        } finally {
            file.delete();
        }
    }

    static List<String> names(AcpTar.Listing listing) {
        List<String> out = new ArrayList<>();
        for (AcpTar.Entry entry : listing.entries) out.add(entry.name);
        return out;
    }

    static String lines(List<AcpDiff.Line> list) {
        StringBuilder out = new StringBuilder();
        for (AcpDiff.Line line : list) out.append(line.kind).append(line.text).append("|");
        return out.toString();
    }

    static String numbered(int from, int to) {
        StringBuilder out = new StringBuilder();
        for (int i = from; i <= to; i++) out.append("l").append(i).append("\n");
        return out.toString();
    }

    private static String rep(String piece, int times) {
        StringBuilder out = new StringBuilder(piece.length() * times);
        for (int i = 0; i < times; i++) out.append(piece);
        return out.toString();
    }

    public static void main(String[] args) {
        // --- Markdown -------------------------------------------------------------------------------------------------------

        check("markdown: paragraphs split at a blank line and keep their own line breaks", () -> {
            List<AcpMarkdown.Block> b = blocks("one\ntwo\n\nthree\r\n\r\nfour");
            eq(3, b.size(), "three paragraphs");
            for (AcpMarkdown.Block block : b) eq(AcpMarkdown.Type.PARAGRAPH, block.type, "type");
            eq("one\ntwo", b.get(0).raw, "line break inside");
            eq("three", b.get(1).raw, "CRLF");
            eq("four", plain(b.get(2)), "text");
            eq(0, blocks("").size() + blocks("\n\n  \n").size(), "nothing to show");
        });

        check("markdown: headings with their level, closing hashes dropped, and inline markup inside", () -> {
            List<AcpMarkdown.Block> b = blocks("# One\n### Three ##\n###### Six **bold**\n####### seven hashes\n#nospace");
            eq(AcpMarkdown.Type.HEADING, b.get(0).type, "type");
            eq(1, b.get(0).level, "level 1");
            eq("One", plain(b.get(0)), "text");
            eq(3, b.get(1).level, "level 3");
            eq("Three", plain(b.get(1)), "closing hashes");
            eq(6, b.get(2).level, "level 6");
            expect(b.get(2).spans.get(b.get(2).spans.size() - 1).bold, "bold in a heading");
            eq(AcpMarkdown.Type.PARAGRAPH, b.get(3).type, "seven hashes is not a heading");
            eq(1, b.size() - 3, "and the line after it joins that paragraph");
        });

        check("markdown: a fenced code block keeps its language and its text exactly, and an unclosed fence runs to the end", () -> {
            List<AcpMarkdown.Block> b = blocks("before\n```java\nint a = 1;\n\n  int b = *2*;\n```\nafter");
            eq(3, b.size(), "paragraph, code, paragraph");
            eq(AcpMarkdown.Type.CODE, b.get(1).type, "type");
            eq("java", b.get(1).language, "language");
            eq("int a = 1;\n\n  int b = *2*;", b.get(1).raw, "text, blank line and indent kept, no markup");
            eq("after", b.get(2).raw, "text after");
            List<AcpMarkdown.Block> open = blocks("```py\nx = 1\ny = 2");
            eq(1, open.size(), "streaming");
            eq("py", open.get(0).language, "language");
            eq("x = 1\ny = 2", open.get(0).raw, "everything so far");
            eq("", blocks("```\n```").get(0).raw, "an empty block");
            eq("", blocks("```\ncode").get(0).language, "no language");
            List<AcpMarkdown.Block> tilde = blocks("~~~sh\nls\n~~~");
            eq("sh", tilde.get(0).language, "tilde fence");
            eq("ls", tilde.get(0).raw, "text");
            eq("```\ninner\n```", blocks("````\n```\ninner\n```\n````").get(0).raw, "a longer fence holds a shorter one");
        });

        check("markdown: bullet and numbered lists nest by indent and keep their markers", () -> {
            List<AcpMarkdown.Block> b = blocks("- a\n  - b\n    - c\n* d\n+ e\n1. one\n2) two\n10. ten");
            eq(8, b.size(), "eight items");
            for (AcpMarkdown.Block block : b) eq(AcpMarkdown.Type.LIST_ITEM, block.type, "type");
            eq(0, b.get(0).level, "level 0");
            eq(1, b.get(1).level, "level 1");
            eq(2, b.get(2).level, "level 2");
            eq(0, b.get(3).level, "back to 0");
            eq("\u2022", b.get(0).marker, "bullet marker");
            eq("\u2022", b.get(3).marker, "* is a bullet too");
            eq("1.", b.get(5).marker, "numbered");
            eq("2)", b.get(6).marker, "numbered with a paren");
            eq("10.", b.get(7).marker, "two digits");
            eq("b", plain(b.get(1)), "text");
            List<AcpMarkdown.Block> more = blocks("- first line\n  continues here\n- next\n\ntext");
            eq(3, more.size(), "two items and a paragraph");
            eq("first line\ncontinues here", more.get(0).raw, "an indented line continues the item");
            eq(AcpMarkdown.Type.PARAGRAPH, more.get(2).type, "the paragraph after");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("-no space").get(0).type, "a dash with no space is text");
        });

        check("markdown: quotes, rules and pipe tables", () -> {
            List<AcpMarkdown.Block> q = blocks("> quoted **bold**\n> second\nplain");
            eq(AcpMarkdown.Type.QUOTE, q.get(0).type, "quote");
            eq("quoted **bold**\nsecond", q.get(0).raw, "raw without the markers");
            expect(q.get(0).spans.get(1).bold, "inline inside a quote");
            eq(AcpMarkdown.Type.PARAGRAPH, q.get(1).type, "then a paragraph");
            for (String rule : new String[] {"---", "***", "___", "- - -", "-----"}) eq(AcpMarkdown.Type.RULE, blocks("a\n\n" + rule).get(1).type, "rule " + rule);
            List<AcpMarkdown.Block> t = blocks("| a | b |\n|---|---|\n| 1 | 2 |\n\nafter");
            eq(2, t.size(), "table and paragraph");
            eq(AcpMarkdown.Type.TABLE, t.get(0).type, "table");
            eq("| a | b |\n|---|---|\n| 1 | 2 |", t.get(0).raw, "its rows as written");
        });

        check("markdown tables: header, alignment, inline spans, escaped pipes, short and long rows, and what is not a table stays text", () -> {
            List<AcpMarkdown.Block> b = blocks("| Name | Qty | Note |\n|:--|--:|:-:|\n| **a** | 1 | `x\\|y` and \\| |\n| short |\n| b | 2 | n | extra | more |\n\nafter");
            eq(2, b.size(), "a table and a paragraph");
            AcpMarkdown.Block t = b.get(0);
            eq(AcpMarkdown.Type.TABLE, t.type, "table");
            expect(t.cells != null, "read into cells");
            eq(4, t.cells.size(), "the header and three rows");
            eq("[0, 2, 1]", java.util.Arrays.toString(t.align), "left, right, centre");
            for (List<List<AcpMarkdown.Span>> row : t.cells) eq(3, row.size(), "every row has the delimiter row's columns");
            eq("Name", t.cells.get(0).get(0).get(0).text, "header text");
            expect(t.cells.get(1).get(0).get(0).bold && t.cells.get(1).get(0).get(0).text.equals("a"), "bold inside a cell");
            AcpMarkdown.Span code = t.cells.get(1).get(2).get(0);
            expect(code.code && code.text.equals("x|y"), "an escaped pipe inside code is one pipe of the code");
            eq(" and |", t.cells.get(1).get(2).get(1).text, "and one in plain text");
            expect(t.cells.get(2).get(1).isEmpty() && t.cells.get(2).get(2).isEmpty(), "a short row is padded with empty cells");
            eq("n", t.cells.get(3).get(2).get(0).text, "a long row is cut at the column count");
            eq("after", b.get(1).raw, "the paragraph after");
            // an unescaped pipe inside a code span still splits (GFM)
            List<AcpMarkdown.Block> split = blocks("a|b\n-|-\n`x|y`|z");
            eq(2, split.get(0).cells.get(1).size(), "two columns, the third cell cut");
            eq("`x", split.get(0).cells.get(1).get(0).get(0).text, "the code span was cut at the pipe");
            // outer pipes optional; a line with a pipe and no delimiter row is a paragraph; a lone rule is not a delimiter row
            eq(AcpMarkdown.Type.TABLE, blocks("a | b\n--|--\n1 | 2").get(0).type, "no outer pipes");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("a | b\nc | d").get(0).type, "pipes alone are a paragraph");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("a | b\n---").get(0).type, "a rule has no pipe");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("| a | b |\n|---|").get(0).type, "columns that differ from the header's");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("| a |\n| x |").get(0).type, "a row is not a delimiter row");
            List<AcpMarkdown.Block> glued = blocks("intro\n| a | b |\n|---|---|\n| 1 | 2 |");
            eq(AcpMarkdown.Type.PARAGRAPH, glued.get(0).type, "a paragraph, then");
            eq(AcpMarkdown.Type.TABLE, glued.get(1).type, "the table that follows without a blank line");
            eq(2, blocks("| a |\n|---|\n| 1 |\n# h").size(), "a heading ends the table");
            eq(2, blocks("| a |\n|---|\n| 1 |\n- item\n").size(), "a bullet ends the table");
            eq(2, blocks("| a |\n|---|\n| 1 |\n> q").size(), "a quote ends the table");
        });

        check("markdown tables: among headings, bullets, code, quotes, rules and tables the other blocks read as before", () -> {
            String doc = "# Title\n\n- one\n- two\n\n```\ncode | with | pipes\n|---|---|\n```\n> quote | pipe\n\n| a | b |\n|---|---|\n| 1 | 2 |\n---\n\n1. first\n\n| c |\n|---|\nend";
            List<AcpMarkdown.Block> b = blocks(doc);
            StringBuilder kinds = new StringBuilder();
            for (AcpMarkdown.Block block : b) kinds.append(block.type).append(' ');
            eq("HEADING LIST_ITEM LIST_ITEM CODE QUOTE TABLE RULE LIST_ITEM TABLE PARAGRAPH ", kinds.toString(), "block kinds in order");
            eq("code | with | pipes\n|---|---|", b.get(3).raw, "a table inside a fence is code");
            eq("quote | pipe", b.get(4).raw, "a pipe in a quote is text");
            expect(b.get(5).cells != null && b.get(8).cells != null, "both tables are grids");
            eq("end", b.get(9).raw, "the line after a table of a header and a delimiter row only");
        });

        check("markdown: inline code, bold, italic, links and nesting", () -> {
            eq("a {}code{c} b {}", spans("a `code` b "), "inline code");
            eq("x {}bold{b} y{}", spans("x **bold** y"), "bold");
            eq("x {}bold{b} y{}", spans("x __bold__ y"), "bold with underscores");
            eq("x {}it{i} y{}", spans("x *it* y"), "italic");
            eq("x {}it{i} y{}", spans("x _it_ y"), "italic with underscores");
            eq("see {}the docs{l}!{}", spans("see [the docs](https://example.com/a?b=1)!"), "link text is shown");
            List<AcpMarkdown.Span> link = AcpMarkdown.inline("[t](https://e.com)", 0);
            eq("https://e.com", link.get(0).link, "the address is kept as data");
            eq("t", link.get(0).text, "text");
            eq("a {}b {b}c{bi} d{b} e{}", spans("a **b *c* d** e"), "italic inside bold");
            eq("invoice.pdf{cl} is read{}", spans("[`invoice.pdf`](/w/invoice.pdf) is read"), "code inside a link text keeps its look and the link");
            eq("a {}b{bl}", spans("a [**b**](u)"), "bold inside a link text");
            eq("x \u2192 y & z <b>{}", spans("x &rarr; y &amp; z &lt;b&gt;"), "entities a model wrote for symbols are decoded");
            eq("\u2192 \u2192 {}", spans("&#8594; &#x2192; "), "numeric entities too");
            eq("&nope; &#0; AT&T &{}", spans("&nope; &#0; AT&T &"), "what is not a known entity stays as typed");
            eq("&rarr;{c}", spans("`&rarr;`"), "code is never decoded");
            eq("bold code{bc}", spans("**`bold code`**"), "code inside bold");
            List<AcpMarkdown.Span> code = AcpMarkdown.inline("`a ** b` and **c**", 0);
            eq("a ** b", code.get(0).text, "markers inside code are not interpreted");
            expect(code.get(0).code && !code.get(0).bold, "code span");
            eq("a`b", AcpMarkdown.inline("``a`b``", 0).get(0).text, "a double-backtick code span holds a backtick");
            eq(1, AcpMarkdown.inline("2 * 3 * 4", 0).size(), "spaced stars are arithmetic, not italic");
        });

        check("markdown: an unclosed marker stays literal, so a half-streamed answer reads sensibly", () -> {
            eq("an **open bold{}", spans("an **open bold"), "unclosed bold");
            eq("a `tick{}", spans("a `tick"), "unclosed backtick");
            eq("*star{}", spans("*star"), "unclosed italic");
            eq("[text](http://x{}", spans("[text](http://x"), "unclosed link");
            eq("[text]{}", spans("[text]"), "brackets alone");
            eq("**{}", spans("**"), "just markers");
            eq("** not bold **{}", spans("** not bold **"), "markers hugging spaces are not bold");
            String doc = "# Title\n\nSome **bold** and `code` and [a](http://b).\n\n- one\n  - two\n\n```py\nprint(1)\n```\n> quote *it*\n| a | b |\n";
            for (int i = 0; i <= doc.length(); i++) AcpMarkdown.parse(doc.substring(0, i)); // every prefix parses without an exception
        });

        check("markdown keys: while an answer streams in, every block before the one being written keeps its key, and an equal key means an equal block", () -> {
            String doc = "# Plan\n\nFirst **step** with `code` and [a link](https://example.org).\n\n- one\n  - two\n3. three\n\n"
                + "```py\nprint(1)\nprint(2)\n```\n\n> a quote *here*\n\n| a | b |\n|---|--:|\n| 1 | 2 |\n| 3 | 4 |\n\n---\n\nThe end, at last.\n";
            List<String> before = new ArrayList<>();
            java.util.Map<String, String> looks = new java.util.HashMap<>();
            int rebuilt = 0, steps = 0;
            for (int i = 1; i <= doc.length(); i++) {
                List<AcpMarkdown.Block> now = AcpMarkdown.parse(doc.substring(0, i));
                List<String> keys = new ArrayList<>();
                for (AcpMarkdown.Block block : now) {
                    String key = AcpMarkdown.key(block);
                    keys.add(key);
                    StringBuilder look = new StringBuilder(plain(block)).append('|');
                    if (block.spans != null) for (AcpMarkdown.Span span : block.spans) look.append(flags(span)).append(span.link).append(',');
                    if (block.cells != null) look.append(block.cells.size()).append('x').append(Arrays.toString(block.align));
                    String seen = looks.put(key, look.toString());
                    expect(seen == null || seen.equals(look.toString()), "the same key made a different block at " + i + ": " + key);
                }
                int same = 0;
                while (same < keys.size() && same < before.size() && keys.get(same).equals(before.get(same))) same++;
                expect(same >= Math.min(keys.size(), before.size()) - 2, "only the last blocks may change while text is added, at " + i + " (" + same + " of " + before.size() + ")");
                rebuilt += keys.size() - same;
                steps++;
                before = keys;
            }
            expect(rebuilt <= 2 * steps, "a streamed answer rebuilds at most two blocks per step: " + rebuilt + " in " + steps);
        });

        check("markdown parsed: reading a streamed answer on from the last read gives exactly the blocks of reading it whole, for every chunk size", () -> {
            String doc = "# Plan\n\nFirst **step** with `code`\nand a second line.\n\n- one\n  continued\n  - two\n3. three\n\n"
                + "```py\nprint(1)\n\nprint(2)\n```\n> a quote *here*\n> more\n| a | b |\n|---|--:|\n| 1 | 2 |\n| 3 | 4 |\nafter the table\n\n---\n"
                + "## Two\n\n~~~\nunclosed fence\n\nstill code\n";
            for (int step : new int[] {1, 2, 3, 7, 16, 41}) {
                AcpMarkdown.Parsed last = null;
                int reused = 0;
                for (int end = Math.min(step, doc.length()); ; end = Math.min(end + step, doc.length())) {
                    String text = doc.substring(0, end);
                    AcpMarkdown.Parsed now = AcpMarkdown.parsed(text, last);
                    List<AcpMarkdown.Block> whole = AcpMarkdown.parse(text);
                    eq(whole.size(), now.blocks.size(), "blocks at " + end + " (step " + step + ")");
                    for (int b = 0; b < whole.size(); b++) {
                        eq(AcpMarkdown.key(whole.get(b)), AcpMarkdown.key(now.blocks.get(b)), "block " + b + " at " + end + " (step " + step + ")");
                        eq(spansOf(whole.get(b)), spansOf(now.blocks.get(b)), "spans of block " + b + " at " + end + " (step " + step + ")");
                        if (last != null && b < last.blocks.size() && now.blocks.get(b) == last.blocks.get(b)) reused++;
                    }
                    last = now;
                    if (end == doc.length()) break;
                }
                expect(reused > 0, "the later reads kept earlier blocks (step " + step + ")");
            }
            String[] pieces = {"# h\n", "## h2 *x*\n", "\n", "\n\n", "text **b**", " more\n", "- item\n", "  cont\n", "  - sub\n", "1. n\n", "```\n", "```js\n", "~~~\n",
                "code();\n", "> q\n", "| a | b |\n", "|---|---|\n", "| 1 | 2 |\n", "---\n", "***\n", "x | y\n", "    indented\n", "[l](https://e.org)", "`c`", "_u_\n", "|", "-"};
            java.util.Random random = new java.util.Random(20261213L);
            for (int round = 0; round < 300; round++) {
                StringBuilder made = new StringBuilder();
                int parts = 1 + random.nextInt(30);
                for (int p = 0; p < parts; p++) made.append(pieces[random.nextInt(pieces.length)]);
                String text = made.toString();
                AcpMarkdown.Parsed last = null;
                int end = 0;
                while (end < text.length()) {
                    end = Math.min(text.length(), end + 1 + random.nextInt(12));
                    String now = text.substring(0, end);
                    last = AcpMarkdown.parsed(now, last);
                    List<AcpMarkdown.Block> whole = AcpMarkdown.parse(now);
                    StringBuilder a = new StringBuilder(), b = new StringBuilder();
                    for (AcpMarkdown.Block block : whole) a.append(AcpMarkdown.key(block)).append(spansOf(block)).append('\n');
                    for (AcpMarkdown.Block block : last.blocks) b.append(AcpMarkdown.key(block)).append(spansOf(block)).append('\n');
                    eq(a.toString(), b.toString(), "random text " + round + " at " + end + ": " + now.replace("\n", "\\n"));
                }
            }
            String crlfText = rep("w\r\n", 10) + "\r\nzz\r\n"; // read normalized, the last complete start is at 21; in the raw text 21 is inside the eighth "w" line
            AcpMarkdown.Parsed crlf = AcpMarkdown.parsed(crlfText, null);
            String crlfMore = crlfText + "\r\nmore";
            StringBuilder crlfWhole = new StringBuilder(), crlfOn = new StringBuilder();
            for (AcpMarkdown.Block block : AcpMarkdown.parse(crlfMore)) crlfWhole.append(AcpMarkdown.key(block)).append(spansOf(block)).append('\n');
            for (AcpMarkdown.Block block : AcpMarkdown.parsed(crlfMore, crlf).blocks) crlfOn.append(AcpMarkdown.key(block)).append(spansOf(block)).append('\n');
            eq(crlfWhole.toString(), crlfOn.toString(), "a text with \\r is read whole");
            AcpMarkdown.Parsed other = AcpMarkdown.parsed("one\n\ntwo\n", null); // a text that is not a continuation is read whole
            eq(AcpMarkdown.key(AcpMarkdown.parse("uno\n\ndos\n").get(0)), AcpMarkdown.key(AcpMarkdown.parsed("uno\n\ndos\n", other).blocks.get(0)), "a different text is read whole");
        });

        check("markdown: snake_case words are not italicised, and an underscore marker needs a word edge", () -> {
            eq("call my_var_name now{}", spans("call my_var_name now"), "snake_case stays");
            eq("snake_case_word{}", spans("snake_case_word"), "one word");
            List<AcpMarkdown.Span> found = AcpMarkdown.inline("file_name_x and _real_ and a_b_c", 0);
            int italic = 0;
            for (AcpMarkdown.Span span : found) if (span.italic) { italic++; eq("real", span.text, "only the standalone _real_ is italic"); }
            eq(1, italic, "one italic span");
            eq("MAX_SIZE_LIMIT{}", spans("MAX_SIZE_LIMIT"), "constants");
        });

        check("markdown: an escaped marker is plain text", () -> {
            eq("*not italic*{}", spans("\\*not italic\\*"), "escaped stars");
            eq("**not bold**{}", spans("\\*\\*not bold\\*\\*"), "escaped bold");
            eq("`not code`{}", spans("\\`not code\\`"), "escaped backticks");
            eq("[not](a){}", spans("\\[not\\]\\(a\\)"), "escaped link");
            eq("a_b_{}", spans("a\\_b\\_"), "escaped underscores");
            eq("back\\slash{}", spans("back\\slash"), "a backslash before an ordinary letter stays");
            eq("# not a heading{}", spans("\\# not a heading"), "escaped hash in inline text");
        });

        // --- Diff -----------------------------------------------------------------------------------------------------------

        check("diff: an empty old text is all additions, an empty new text is all removals", () -> {
            List<AcpDiff.Line> added = AcpDiff.changes("", "a\nb\nc\n");
            eq("+a|+b|+c|", lines(added), "all added");
            eq(0, added.get(0).oldNumber, "no old number");
            eq(1, added.get(0).newNumber, "new number");
            eq(3, added.get(2).newNumber, "new numbers count up");
            int[] c = AcpDiff.counts("", "a\nb\nc\n");
            eq(3, c[0], "added count"); eq(0, c[1], "removed count");
            List<AcpDiff.Line> removed = AcpDiff.changes("x\ny\n", "");
            eq("-x|-y|", lines(removed), "all removed");
            eq(1, removed.get(0).oldNumber, "old number");
            eq(0, removed.get(0).newNumber, "no new number");
            int[] r = AcpDiff.counts("x\ny\n", "");
            eq(0, r[0], "added count"); eq(2, r[1], "removed count");
            eq("+a|", lines(AcpDiff.changes("", "a")), "no final newline");
            eq(1, AcpDiff.counts("", "a\n")[0], "a final newline is not a line");
            eq(2, AcpDiff.counts("", "a\r\nb")[0], "CRLF is one line break");
        });

        check("diff: a one-line change shows two lines of context, and a GAP line says how many were left out", () -> {
            String old = numbered(1, 10), changed = old.replace("l5\n", "l5x\n");
            List<AcpDiff.Line> list = AcpDiff.changes(old, changed);
            eq("~2|" + " l3| l4|-l5|+l5x| l6| l7|~3|", lines(list), "the window");
            eq(AcpDiff.GAP, list.get(0).kind, "leading gap");
            eq("2", list.get(0).text, "two lines hidden before");
            eq(AcpDiff.GAP, list.get(list.size() - 1).kind, "trailing gap");
            eq("3", list.get(list.size() - 1).text, "three hidden after");
            AcpDiff.Line removed = list.get(3), added = list.get(4);
            eq(5, removed.oldNumber, "removed line's number in the old text");
            eq(5, added.newNumber, "added line's number in the new text");
            eq(3, list.get(1).oldNumber, "context has both numbers");
            eq(3, list.get(1).newNumber, "context has both numbers");
            int[] c = AcpDiff.counts(old, changed);
            eq(1, c[0], "one added"); eq(1, c[1], "one removed");
            eq("-l1|+l1x| l2| l3|~7|", lines(AcpDiff.changes(old, old.replace("l1\n", "l1x\n"))), "a change at the start has no leading gap");
            eq("~7| l8| l9|-l10|+l10x|", lines(AcpDiff.changes(old, old.replace("l10\n", "l10x\n"))), "a change at the end has no trailing gap");
        });

        check("diff: two far-apart changes keep a gap between them, near ones share their context", () -> {
            String old = numbered(1, 20);
            String far = old.replace("l3\n", "l3x\n").replace("l18\n", "l18x\n");
            List<AcpDiff.Line> list = AcpDiff.changes(old, far);
            int gaps = 0;
            for (AcpDiff.Line line : list) if (line.kind == AcpDiff.GAP) gaps++;
            eq(1, gaps, "one gap in the middle");
            String near = old.replace("l5\n", "l5x\n").replace("l8\n", "l8x\n");
            eq("~2| l3| l4|-l5|+l5x| l6| l7|-l8|+l8x| l9| l10|~10|", lines(AcpDiff.changes(old, near)), "changes three lines apart share their context");
            eq(2, AcpDiff.counts(old, near)[0], "two added");
        });

        check("diff: identical texts have no changes and no counts", () -> {
            eq(0, AcpDiff.changes("a\nb\nc\n", "a\nb\nc\n").size(), "no lines to show");
            eq(0, AcpDiff.changes("", "").size(), "both empty");
            int[] c = AcpDiff.counts("a\nb\n", "a\nb\n");
            eq(0, c[0] + c[1], "no counts");
            eq(0, AcpDiff.changes("a\r\nb", "a\nb").size(), "a line ending change alone is not a change");
            eq(3, AcpDiff.full("a\nb\nc", "a\nb\nc").size(), "full() has every line");
            eq(String.valueOf(AcpDiff.SAME), String.valueOf(AcpDiff.full("a", "a").get(0).kind), "as unchanged");
        });

        check("diff: more than 1500 lines on either side is shown as removed then added, and exactly 1500 is compared", () -> {
            String big = numbered(1, 1501);
            List<AcpDiff.Line> list = AcpDiff.full(big, big);
            eq(3002, list.size(), "every line of both");
            eq(AcpDiff.REMOVED, list.get(0).kind, "old first");
            eq(AcpDiff.ADDED, list.get(1501).kind, "then the new text");
            int[] c = AcpDiff.counts(big, big);
            eq(1501, c[0], "added"); eq(1501, c[1], "removed");
            int[] oneSide = AcpDiff.counts("small\n", big);
            eq(1501, oneSide[0], "one big side is enough"); eq(1, oneSide[1], "the other side removed");
            String limit = numbered(1, 1500);
            int[] same = AcpDiff.counts(limit, limit);
            eq(0, same[0] + same[1], "1500 lines are compared and found equal");
            eq(1, AcpDiff.counts(limit, limit.replace("l750\n", "l750x\n"))[0], "and one change among 1500 is one change");
        });

        // --- Tar ------------------------------------------------------------------------------------------------------------

        check("tar: list() gives names, sizes and offsets, read() the content and the end marker is seen", () -> {
            byte[] big = filled(600, 'b');
            byte[] tar = build(new String[] {"a.txt", "dir/b.txt", "empty"}, new byte[][] {text("hello"), big, new byte[0]});
            withTar(tar, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(Arrays.asList("a.txt", "dir/b.txt", "empty"), names(listing), "names");
                expect(listing.complete, "the end marker was seen");
                expect(!listing.truncatedList, "not truncated");
                eq(5L, listing.entries.get(0).size, "size");
                eq(600L, listing.entries.get(1).size, "size 2");
                eq(0L, listing.entries.get(2).size, "empty");
                eq(512L, listing.entries.get(0).offset, "the first data follows its header");
                eq(512L + 512 + 512, listing.entries.get(1).offset, "the next header follows the padded data");
                expect(!listing.entries.get(0).directory, "a file");
                eq("hello", new String(AcpTar.read(file, listing.entries.get(0), 1000), StandardCharsets.UTF_8), "content");
                eq(600, AcpTar.read(file, listing.entries.get(1), 1000).length, "content of 600 bytes");
                eq("hel", new String(AcpTar.read(file, listing.entries.get(0), 3), StandardCharsets.UTF_8), "read stops at max");
                eq(0, AcpTar.read(file, listing.entries.get(2), 10).length, "an empty file");
                expect(Arrays.equals(big, AcpTar.read(file, listing.entries.get(1), 1000)), "the exact bytes");
            });
        });

        check("tar: looksLikeText is false with a NUL or mostly invalid UTF-8, true for text in any script and for nothing", () -> {
            expect(AcpTar.looksLikeText(text("plain text\nwith lines\n")), "ascii");
            expect(AcpTar.looksLikeText(text("h\u00e9llo \u4e16\u754c \uD83D\uDE00")), "utf-8");
            expect(AcpTar.looksLikeText(new byte[0]), "empty");
            expect(!AcpTar.looksLikeText(new byte[] {'a', 0, 'b'}), "a NUL byte");
            expect(!AcpTar.looksLikeText(filled(200, '\u00ff')), "invalid utf-8");
            byte[] png = {(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10, 0, 0, 0, 13, 'I', 'H', 'D', 'R'};
            expect(!AcpTar.looksLikeText(png), "a png header");
        });

        check("tar: complete is false when the end marker is missing, and a file cut short is an IOException", () -> {
            byte[] full = build(new String[] {"a.txt", "b.txt"}, new byte[][] {text("hello"), text("world")});
            byte[] noEnd = Arrays.copyOf(full, full.length - 1024);
            withTar(noEnd, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                expect(!listing.complete, "a dropped connection that ended at a file boundary is not complete");
                eq(Arrays.asList("a.txt", "b.txt"), names(listing), "what arrived is listed");
            });
            withTar(Arrays.copyOf(full, full.length - 1024 + 512), file -> expect(!AcpTar.list(file).complete, "one zero block is not the end marker"));
            withTar(Arrays.copyOf(full, 512 + 100), file -> {
                try { AcpTar.list(file); throw new AssertionError("a file cut inside its data"); } catch (IOException expected) { /* right */ }
            });
            withTar(new byte[0], file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                expect(!listing.complete && listing.entries.isEmpty(), "an empty file is an incomplete, empty archive");
            });
            withTar(end(), file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                expect(listing.complete && listing.entries.isEmpty(), "an archive with no files, properly ended");
            });
        });

        check("tar: cleanName removes a leading ./ or /, and never gives an empty name", () -> {
            eq("a/b", AcpTar.cleanName("./a/b"), "./");
            eq("a/b", AcpTar.cleanName("/a/b"), "/");
            eq("a", AcpTar.cleanName("././a"), "twice");
            eq("x", AcpTar.cleanName(".//x"), "./ then /");
            eq(".", AcpTar.cleanName(""), "empty");
            eq(".", AcpTar.cleanName("./"), "just ./");
            eq(".", AcpTar.cleanName("/"), "just /");
            eq("../up", AcpTar.cleanName("../up"), "a name is shown, never followed");
            eq("plain.txt", AcpTar.cleanName("plain.txt"), "plain");
            withTar(build(new String[] {"./src/a.c", "/abs.txt"}, new byte[][] {text("x"), text("y")}), file -> eq(Arrays.asList("src/a.c", "abs.txt"), names(AcpTar.list(file)), "list() cleans names"));
        });

        check("tar: a GNU long name (type L) names the next entry", () -> {
            String longName = "deep/" + new String(new char[150]).replace('\0', 'n') + "/file.txt";
            byte[] tar = concat(entry("././@LongLink", 'L', concat(text(longName), new byte[1]), ""), entry("deep/nnnnnnnn", '0', text("data"), ""), end());
            withTar(tar, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(Arrays.asList(longName), names(listing), "the long name");
                eq(4L, listing.entries.get(0).size, "the file's own size");
                eq("data", new String(AcpTar.read(file, listing.entries.get(0), 100), StandardCharsets.UTF_8), "its content");
                expect(listing.complete, "complete");
            });
        });

        check("tar: a pax path record names the next entry, and a pax size record overrides the size field", () -> {
            String longName = "pax/" + new String(new char[130]).replace('\0', 'p') + ".txt";
            byte[] tar = concat(entry("PaxHeader", 'x', concat(pax("path", longName), pax("mtime", "123.5")), ""), entry("short", '0', text("pax data"), ""), end());
            withTar(tar, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(Arrays.asList(longName), names(listing), "the pax path");
                eq("pax data", new String(AcpTar.read(file, listing.entries.get(0), 100), StandardCharsets.UTF_8), "its content");
            });
            byte[] data = filled(700, 'z');
            byte[] withSize = concat(entry("PaxHeader", 'x', pax("size", "700"), ""), concat(header("big.bin", '0', "00000000000", ""), data, new byte[324]), entry("after", '0', text("ok"), ""), end());
            withTar(withSize, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(Arrays.asList("big.bin", "after"), names(listing), "both entries, so the size record moved the cursor over the data");
                eq(700L, listing.entries.get(0).size, "the pax size");
                eq("ok", new String(AcpTar.read(file, listing.entries.get(1), 10), StandardCharsets.UTF_8), "the entry after it");
            });
        });

        check("tar: a directory entry is listed as a directory with no size, and the ustar prefix joins the name", () -> {
            byte[] tar = concat(entry("sub/", '5', new byte[0], ""), entry("sub", '5', new byte[0], ""), entry("leaf.txt", '0', text("in prefix"), "some/long/prefix"), entry("link", '2', new byte[0], ""), entry("after.txt", '0', text("z"), ""), end());
            withTar(tar, file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(Arrays.asList("sub/", "sub", "some/long/prefix/leaf.txt", "after.txt"), names(listing), "a symlink is not listed, the rest is");
                expect(listing.entries.get(0).directory && listing.entries.get(1).directory, "directories");
                expect(!listing.entries.get(2).directory, "a file");
                eq(0L, listing.entries.get(0).size, "no size");
                expect(listing.complete, "complete");
            });
        });

        check("tar: a corrupt size field, a base-256 size past the file, and an oversized long-name record are IOExceptions", () -> {
            byte[] corrupt = concat(header("a.txt", '0', "zzzzzzzzzzz", ""), end());
            withTar(corrupt, file -> {
                try { AcpTar.list(file); throw new AssertionError("a size field that is not octal"); } catch (IOException expected) { /* right */ }
            });
            byte[] huge = header("b.bin", '0', "77777777777", "");
            withTar(concat(huge, end()), file -> {
                try { AcpTar.list(file); throw new AssertionError("a size far beyond the file"); } catch (IOException expected) { /* right */ }
            });
            byte[] negative = header("c.bin", '0', "", "");
            negative[124] = (byte) 0xff;
            for (int i = 125; i < 136; i++) negative[i] = (byte) 0xff;
            withTar(concat(negative, end()), file -> {
                try { AcpTar.list(file); throw new AssertionError("a negative base-256 size"); } catch (IOException expected) { /* right */ }
            });
            byte[] oversized = header("././@LongLink", 'L', String.format("%011o", 70 * 1024), "");
            withTar(concat(oversized, new byte[70 * 1024 + 512]), file -> {
                try { AcpTar.list(file); throw new AssertionError("a long-name record of 70 KiB"); } catch (IOException expected) { /* right */ }
            });
        });

        check("tar: more than MAX_ENTRIES entries are cut off and said to be", () -> {
            int count = AcpTar.MAX_ENTRIES + 3;
            String[] names = new String[count];
            byte[][] contents = new byte[count][];
            for (int i = 0; i < count; i++) { names[i] = "f" + i; contents[i] = new byte[0]; }
            withTar(build(names, contents), file -> {
                AcpTar.Listing listing = AcpTar.list(file);
                eq(AcpTar.MAX_ENTRIES, listing.entries.size(), "the cap");
                expect(listing.truncatedList, "and the listing says it was cut");
                expect(listing.complete, "the archive itself was complete");
            });
        });

        check("markdown links: unmatched or malformed openers cost characters in proportion to the text (a counted work budget), and real links still read as before (S5-02, FC4-3-02)", () -> {
            int n = 256 * 1024;
            String[] hostile = {
                rep("[", n),
                rep("[ ", n / 2),
                rep("[a](", n / 4),
                rep("[a](", n / 4) + " x",                       // every candidate ends at the same white space and then fails on the title
                rep("[a](", n / 8) + rep("z", n / 2) + " x",     // a long target that never closes
                rep("[a](u x", n / 7),                           // each target ends at its own white space
                rep("[a](u ", n / 6),
                rep("[a](u \"", n / 6),
                rep("[a](u \"t", n / 8),
                rep("[a]", n / 4),
                rep("[a] (", n / 5),
                rep("[", n) + "](x)",
                rep("[", n / 2) + "](" + rep("y", n / 2 - 2) + " \"t\")",
            };
            for (String text : hostile) {
                AcpMarkdown.work = 0;
                List<AcpMarkdown.Span> spans = AcpMarkdown.inline(text, 0);
                long budget = 8L * text.length();
                expect(AcpMarkdown.work <= budget, "a text of " + text.length() + " characters took " + AcpMarkdown.work + " units of work, more than " + budget + " (starts " + text.substring(0, Math.min(12, text.length())) + ")");
                StringBuilder joined = new StringBuilder();
                for (AcpMarkdown.Span span : spans) joined.append(span.text);
                expect(joined.length() > 0, "something is shown");
            }
            // no copy of an address before the link is known to be valid: a long address with no valid end copies nothing of it
            AcpMarkdown.work = 0;
            AcpMarkdown.inline("[a](" + rep("u", 100000) + " x", 0);
            expect(AcpMarkdown.work < 4L * 100000, "a long address that is not a link was copied: " + AcpMarkdown.work);
            // a long valid address is read and copied once
            AcpMarkdown.work = 0;
            List<AcpMarkdown.Span> longLink = AcpMarkdown.inline("[a](" + rep("u", 100000) + ")", 0);
            expect(AcpMarkdown.work < 4L * 100000, "a valid long address was handled more than a few times: " + AcpMarkdown.work);
            eq(100000, longLink.get(0).link.length(), "and it is kept whole");
            List<AcpMarkdown.Span> titled = AcpMarkdown.inline("see [the **docs**](https://e.com/a \"Title\") now", 0);
            String linked = null;
            for (AcpMarkdown.Span span : titled) if (span.link != null) linked = span.link;
            eq("https://e.com/a", linked, "a link with a title keeps its address");
            List<AcpMarkdown.Span> stray = AcpMarkdown.inline("[[a]] and [b](https://e.com) and [c]", 0);
            int links = 0;
            for (AcpMarkdown.Span span : stray) if (span.link != null) links++;
            eq(1, links, "one real link among stray brackets");
        });

        check("markdown emphasis and code: unmatched '*', '_', '**' and backtick openers, and many adjacent spans, cost characters in proportion to the text (a counted work budget), and what closes still reads as before (R5-5-01)", () -> {
            int n = 256 * 1024;
            StringBuilder ticks = new StringBuilder();
            for (int run = 1; ticks.length() < n; run++) ticks.append(rep("`", run)).append('a');
            StringBuilder risingTicks = new StringBuilder();
            for (int run = 1; risingTicks.length() < n; run++) risingTicks.append(rep("`", run)).append(' ');
            String[] hostile = {
                rep("*a ", n / 3),                               // no valid close: every opener used to scan to the end
                rep("_a ", n / 3),
                rep("**a ", n / 4),                              // bold does not close (white space before the marker), then the second '*' opens an italic
                rep("__a ", n / 4),
                rep("*a ", n / 3) + "b*",                        // one far close that every opener but the last would find
                rep("_a ", n / 3) + "b_c",                       // a far close at a word edge that fails: the same close for every opener
                rep("*a `", n / 4),                              // the code span between the opener and its close never closes
                rep("*a `b` ", n / 7) + "c*",
                rep("`a ", n / 3),
                ticks.toString(),                                // backtick runs of every length, none with a partner
                risingTicks.toString(),
                rep("**a**", n / 5),                             // adjacent spans of one look are joined, not recopied for each
                rep("*a*", n / 3),
                rep("a ", n / 4) + rep("*b* ", n / 8),
                rep("[a](*a ", n / 7),                           // a link target that never closes, an unmatched opener after it
                rep("[*a ", n / 4),                              // link text opened, emphasis opened inside, neither closed
                rep("*a [b](c) ", n / 10),                       // real links between unmatched openers
                rep("_a [b] ", n / 7),
                rep("a_b ", n / 4),                              // underscore candidates, every one of which fails the word-edge rule
                rep("a*b ", n / 4),
                rep("*a _b **c [d ", n / 13),                    // every kind of opener at once
                rep("[a](b \"*c ", n / 9),                       // a title that never closes
                rep("_a `b [c](d) ", n / 13),                    // a code span that never closes, over links
            };
            for (String text : hostile) {
                AcpMarkdown.work = 0;
                List<AcpMarkdown.Span> spans = AcpMarkdown.inline(text, 0);
                long budget = 12L * text.length();
                expect(AcpMarkdown.work <= budget, "a text of " + text.length() + " characters took " + AcpMarkdown.work + " units of work, more than " + budget + " (starts " + text.substring(0, Math.min(12, text.length())) + ")");
                expect(!spans.isEmpty(), "something is shown");
            }
            List<AcpMarkdown.Span> code = AcpMarkdown.inline("*a `*` b* c", 0);
            eq(4, code.size(), "an italic that holds a code span with the marker in it closes after the code");
            expect(code.get(0).italic && code.get(1).code && code.get(1).italic && code.get(2).italic && !code.get(3).italic, "italic around code, then plain");
            List<AcpMarkdown.Span> snake = AcpMarkdown.inline("snake_case_word and _real_ one", 0);
            boolean italicReal = false;
            for (AcpMarkdown.Span span : snake) if (span.italic) italicReal = span.text.equals("real");
            expect(italicReal, "a word-edge underscore pair is italic, snake_case is left alone");
            eq(1, AcpMarkdown.inline("**a****b**", 0).size(), "adjacent bold runs are one span");
            eq("ab", AcpMarkdown.inline("**a****b**", 0).get(0).text, "joined in order");
        });

        check("markdown emphasis: the time for unmatched openers grows in proportion to the text, whatever the work counter says (FC7-03)", () -> {
            // The counter above sees only scans that report to it; a closer that walks the text on its own is invisible to it. Time is not:
            // eight times the text must not cost anywhere near sixty-four times as long (a linear pass costs about eight, a quadratic one sixty-four).
            // It is the CPU time of this thread, not the wall clock: several test runs share the workstation's CPUs, and a descheduled or
            // preempted pass would read as growth. The best of several passes, after a warm-up, drops what a cache miss or a safepoint adds.
            String[] pieces = {"*a ", "_a ", "*a `b` "};
            String[] tails = {"", "", "c*"};
            for (int family = 0; family < pieces.length; family++) {
                int small = 32 * 1024, large = 256 * 1024;
                String little = rep(pieces[family], small / pieces[family].length()) + tails[family];
                String big = rep(pieces[family], large / pieces[family].length()) + tails[family];
                for (int warm = 0; warm < 5; warm++) { AcpMarkdown.inline(little, 0); AcpMarkdown.inline(big, 0); }
                long fast = Long.MAX_VALUE, slow = Long.MAX_VALUE;
                for (int run = 0; run < 7; run++) {
                    long start = cpuNanos();
                    AcpMarkdown.inline(little, 0);
                    fast = Math.min(fast, cpuNanos() - start);
                }
                for (int run = 0; run < 7; run++) {
                    long start = cpuNanos();
                    AcpMarkdown.inline(big, 0);
                    slow = Math.min(slow, cpuNanos() - start);
                }
                // A duration of nothing means the clock did not measure (or the pass was not run): the ratio below would hold for any code.
                expect(fast > 0 && slow > 0, "the clock measured nothing (" + pieces[family] + "): " + fast + " ns for " + little.length() + " characters, " + slow + " ns for " + big.length());
                expect(slow < 20L * Math.max(fast, 1_000_000L), "eight times the text (" + pieces[family] + ") took " + (slow / Math.max(fast, 1L)) + " times as long in CPU time (" + fast / 1000 + " us for " + little.length() + " characters, " + slow / 1000 + " us for " + big.length() + ")");
            }
        });

        check("markdown tables: hostile tables cost characters in proportion to the text (a counted work budget) and keep every row, as a grid within the bounds or as text beyond them", () -> {
            int n = 1024 * 1024;
            String small = "| a | b |\n|---|---|\n";
            String[] hostile = {
                "|" + rep(" a |", 10000) + "\n|" + rep("---|", 10000) + "\n| x |",     // 10k columns
                small + rep("| 1 | 2 |\n", 100000),                                  // 100k rows
                "| a |\n|---|\n| " + rep("x", n) + " |",                             // one giant cell
                "|---|---|\n|---|---|\n" + rep("|---|---|\n", n / 20),               // delimiter rows with no header
                rep("|`a|`", n / 5),                                                 // nested pipes and backticks in one line
                small + rep("| `a | `b\\| |\n", n / 14),                              // unterminated code spans in cells
                rep("a|b\r\n|-|-|\r\n", n / 12),                                     // alternating header and delimiter rows, CRLF
                rep("|", n),                                                         // one line of pipes
                rep("|\n", n / 2),                                                   // a column of pipes
                "|" + rep("a|", n / 2) + "\n|" + rep("-|", n / 2) + "\n" + rep("|a", 100), // a megabyte-wide header
                small + rep("|" + rep("*a ", 100) + "|b|\n", n / 305),               // unmatched emphasis in cells
            };
            for (String text : hostile) {
                AcpMarkdown.work = 0;
                long start = cpuNanos();
                List<AcpMarkdown.Block> parsed = blocks(text);
                long took = cpuNanos() - start;
                long budget = 16L * text.length();
                expect(AcpMarkdown.work <= budget, "a text of " + text.length() + " characters took " + AcpMarkdown.work + " units of work, more than " + budget + " (starts " + text.substring(0, Math.min(12, text.length())) + ")");
                expect(took < 5_000_000_000L, "a text of " + text.length() + " characters took " + took / 1_000_000 + " ms of CPU time");
                expect(!parsed.isEmpty(), "something is shown");
                for (AcpMarkdown.Block block : parsed) {
                    if (block.type == AcpMarkdown.Type.TABLE && block.cells != null) {
                        expect(block.align.length <= AcpMarkdown.MAX_COLUMNS && block.cells.size() <= AcpMarkdown.MAX_ROWS + 1, "a grid stays within its bounds");
                        for (List<List<AcpMarkdown.Span>> row : block.cells) eq(block.align.length, row.size(), "every row is as wide as the table");
                    }
                }
            }
            List<AcpMarkdown.Block> wide = blocks(hostile[0]);
            eq(1, wide.size(), "a table of 10k columns is one block");
            expect(wide.get(0).cells == null && wide.get(0).raw.startsWith("| a |"), "shown as the text it was written as");
            List<AcpMarkdown.Block> tall = blocks(hostile[1]);
            eq(2, tall.size(), "a grid of the first rows and the rest as text");
            eq(AcpMarkdown.MAX_ROWS + 1, tall.get(0).cells.size(), "the header and MAX_ROWS rows");
            eq(100000 - AcpMarkdown.MAX_ROWS, tall.get(1).raw.split("\n").length, "every other row is in the text block");
            expect(tall.get(1).cells == null, "as text");
            List<AcpMarkdown.Block> giant = blocks(hostile[2]);
            expect(giant.size() == 1 && giant.get(0).cells == null && giant.get(0).raw.length() > n, "a giant cell: the whole table as text, nothing lost");
            eq(AcpMarkdown.Type.PARAGRAPH, blocks("|---|---|").get(0).type, "a delimiter row without a header is a paragraph");
        });

        finish();
    }
}
