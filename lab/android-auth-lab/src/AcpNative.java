package com.vokativ.phoneagent.authlab;

import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * "Continue in Claude" (docs/ACP.md 6.10), the parts that need no session: how the host recognises the adapter's own /remote-control command, how it reads the
 * adapter's answer to it, and how a Claude session link is kept out of everything the host writes. Plain Java.
 *
 * What the adapter does (claude-agent-acp 0.106.0, dist/remote-control.js): it advertises a slash command named "remote-control" only when the Claude
 * Code query can serve Remote Control and Claude Code offers no command of that name itself, and it answers "/remote-control" and "/remote-control off",
 * sent as the one text block of a session/prompt, without a model turn: one agent message chunk, then end_turn. The words of that message are the only
 * answer there is, so they are read here and nowhere else. The message carries the session link (a bearer of the owner's Claude session); the host reads
 * the words and never stores the link.
 */
final class AcpNative {
    private AcpNative() { }

    /**
     * The slash command the adapter offers: its name, its description and its input hint, word for word as claude-agent-acp 0.106.0 writes them (dist/remote-control.js). The adapter
     * advertises a user's own command or skill of the same name in its place, so a name alone, or a description that merely mentions claude.ai/code, proves nothing: all three must
     * match. Another wording (a newer adapter) is "not offered": the connection is not made, never guessed.
     */
    static final String COMMAND = "remote-control", ADAPTER_DESCRIPTION = "Continue this session from claude.ai/code or the Claude mobile app; `off` disconnects", ADAPTER_HINT = "[session name | off]";

    /** What the adapter said about one /remote-control call: ok, and the reason in plain words when it did not work (null when it did). */
    static final class Outcome {
        final boolean ok;
        final String reason;

        Outcome(boolean ok, String reason) { this.ok = ok; this.reason = reason; }
    }

    /** True if this available_commands_update lists the adapter's own /remote-control: the one command the host may send as a prompt. */
    static boolean offers(Map<String, Object> update) {
        List<Object> commands = update == null ? null : AcpJson.list(update.get("availableCommands"));
        if (commands == null) return false;
        for (Object each : commands) {
            Map<String, Object> command = AcpJson.map(each);
            if (command == null || !COMMAND.equals(AcpJson.str(command, "name")) || !ADAPTER_DESCRIPTION.equals(AcpJson.str(command, "description"))) continue;
            Map<String, Object> input = AcpJson.map(command.get("input"));
            if (input != null && ADAPTER_HINT.equals(AcpJson.str(input, "hint"))) return true;
        }
        return false;
    }

    /**
     * True if these prompt blocks are the adapter's own command typed as a message: one text block that begins, after any white space, with "/remote-control" and then ends or goes on with
     * anything that is not an ASCII letter, digit, "-" or "_" (the adapter's parser, remote-control.ts, reads the rest as the command's words). It accepts the whole JavaScript white space set
     * (CR, FF, VT, no-break and Unicode spaces too), so this refuses more than it must rather than less.
     */
    static boolean isCommand(List<Object> blocks) {
        if (blocks == null || blocks.size() != 1) return false;
        Map<String, Object> block = AcpJson.map(blocks.get(0));
        if (block == null || !"text".equals(AcpJson.str(block, "type"))) return false;
        String text = AcpJson.str(block, "text");
        if (text == null) return false;
        int start = 0;
        while (start < text.length() && isSpace(text.charAt(start))) start++;
        String word = "/" + COMMAND;
        if (!text.startsWith(word, start)) return false;
        int end = start + word.length();
        if (end == text.length()) return true;
        char next = text.charAt(end);
        return !((next >= 'a' && next <= 'z') || (next >= 'A' && next <= 'Z') || (next >= '0' && next <= '9') || next == '-' || next == '_');
    }

    /** White space as JavaScript's trim and \s see it, plus what Java's Character.isWhitespace adds. */
    private static boolean isSpace(char c) {
        return Character.isWhitespace(c) || Character.isSpaceChar(c) || c == '\ufeff' || c == '\u0085';
    }

    /** Reads the adapter's message to /remote-control (connect) or /remote-control off. Any other words are a failure: never a guess that it worked. */
    static Outcome parse(boolean connect, String message) {
        String text = message == null ? "" : message.trim();
        if (connect) {
            if (text.startsWith("Remote Control is active")) return new Outcome(true, null);
            String why = after(text, "Could not start Remote Control:");
            if (why != null) return new Outcome(false, reason(why, "Claude Code could not start it"));
        } else {
            if (text.startsWith("Remote Control is off")) return new Outcome(true, null);
            String why = after(text, "Could not stop Remote Control:");
            if (why != null) return new Outcome(false, reason(why, "Claude Code could not stop it"));
        }
        return new Outcome(false, "Claude Code answered in words the host does not know");
    }

    private static String after(String text, String prefix) { return text.startsWith(prefix) ? text.substring(prefix.length()).trim() : null; }

    /** A reason as the phone may show it: no link, one line, at most 200 characters. */
    static String reason(String text, String fallback) {
        String clean = text == null ? "" : scrub(text).replaceAll("\\s+", " ").trim();
        if (clean.isEmpty()) return fallback;
        return clean.length() > 200 ? clean.substring(0, 199) + "…" : clean;
    }

    /** A link to a Claude session or to Remote Control's pages, as the adapter, Claude Code or a model may write it. */
    private static final Pattern LINK = Pattern.compile("(?i)(?:https?://)?(?:www\\.)?claude\\.ai/code[/?][^\\s\"'<>)\\]]*");
    static final String LINK_WORDS = "[Claude session link]";

    /** The text with every session link replaced by LINK_WORDS. */
    static String scrub(String text) {
        if (text == null || !mentions(text)) return text; // the common case: no pattern runs
        return LINK.matcher(text).replaceAll(LINK_WORDS);
    }

    /**
     * One chunk of a message that streams in pieces, given the end of what was shown before it ({@code tail}, up to 40 characters). A link that starts in the tail and goes on in this chunk is
     * cut here: what the tail already showed (the host name and the start of the path, which hold nothing secret) stays, the rest is replaced by LINK_WORDS, so the two pieces joined are no link.
     * A link whole inside the chunk is replaced as {@link #scrub(String)} does.
     */
    static String stitch(String tail, String text) {
        if (text == null) return null;
        if (tail == null || tail.isEmpty()) return scrub(text);
        String joined = tail + text;
        if (!mentions(joined)) return text;
        java.util.regex.Matcher found = LINK.matcher(joined);
        StringBuilder out = new StringBuilder();
        int from = tail.length(); // the first character of the chunk in the joined text that is not copied yet
        boolean any = false;
        while (found.find()) {
            if (found.end() <= tail.length()) continue; // wholly in what was shown already
            any = true;
            int start = Math.max(found.start(), tail.length());
            out.append(joined, from, start).append(LINK_WORDS);
            from = found.end();
        }
        if (!any) return text;
        return out.append(joined, from, joined.length()).toString();
    }

    /** What stitching remembers of a stream that ends inside a link: a tail that makes any continuation of it, up to the next white space or closing mark, part of the link. */
    static final String OPEN = "claude.ai/code/";
    private static final String HOST_PATH = "claude.ai/code";

    /**
     * The tail to keep after a piece of a stream, given the tail kept before it: {@link #OPEN} if the stream now ends inside a link, the characters it ends with if they are the start of one
     * ("claude.ai/co"), else null: nothing of this stream can continue a link, and nothing is kept.
     */
    static String carry(String tail, String text) {
        String joined = (tail == null ? "" : tail) + text;
        if (mentions(joined)) {
            java.util.regex.Matcher found = LINK.matcher(joined);
            while (found.find()) if (found.end() == joined.length()) return OPEN;
        }
        for (int k = Math.min(joined.length(), HOST_PATH.length()); k >= 1; k--) {
            if (joined.regionMatches(true, joined.length() - k, HOST_PATH, 0, k)) return joined.substring(joined.length() - k);
        }
        return null;
    }

    /** True if the text has "claude.ai/" in any case: a host name is not case-sensitive, so neither is the precheck. */
    private static boolean mentions(String text) {
        for (int i = text.indexOf('/'); i >= 0; i = text.indexOf('/', i + 1)) if (i >= 9 && text.regionMatches(true, i - 9, "claude.ai", 0, 9)) return true;
        return false;
    }

    /**
     * The same for every string inside a parsed JSON value. Nothing is changed in place: a value with no link in it comes back as the same object, one with a link comes back as a copy
     * (a map or list that holds a string with a link is copied, the rest of it shared), so a map another part of the host holds is never touched.
     */
    @SuppressWarnings("unchecked")
    static Object scrubbed(Object value) {
        if (value instanceof String) return scrub((String) value);
        if (value instanceof Map) {
            Map<String, Object> map = (Map<String, Object>) value, copy = null;
            for (Map.Entry<String, Object> entry : map.entrySet()) {
                Object inner = entry.getValue();
                if (!(inner instanceof String || inner instanceof Map || inner instanceof List)) continue;
                Object now = scrubbed(inner);
                if (now == inner) continue;
                if (copy == null) copy = new java.util.LinkedHashMap<String, Object>(map);
                copy.put(entry.getKey(), now);
            }
            return copy == null ? value : copy;
        }
        if (value instanceof List) {
            List<Object> list = (List<Object>) value, copy = null;
            for (int i = 0; i < list.size(); i++) {
                Object inner = list.get(i);
                if (!(inner instanceof String || inner instanceof Map || inner instanceof List)) continue;
                Object now = scrubbed(inner);
                if (now == inner) continue;
                if (copy == null) copy = new java.util.ArrayList<Object>(list);
                copy.set(i, now);
            }
            return copy == null ? value : copy;
        }
        return value;
    }

    /**
     * The same for a stream of bytes (the adapter's stderr, which the SDK's Remote Control helper writes failures to): text is held back to the last white space, so a link
     * split between two reads is still one link; a held tail longer than 8 KiB is released (it is not a link).
     */
    static final class Stream {
        private byte[] carry = new byte[0];

        byte[] feed(byte[] chunk) {
            byte[] all = new byte[carry.length + chunk.length];
            System.arraycopy(carry, 0, all, 0, carry.length);
            System.arraycopy(chunk, 0, all, carry.length, chunk.length);
            int cut = all.length;
            while (cut > 0 && all[cut - 1] != ' ' && all[cut - 1] != '\n' && all[cut - 1] != '\r' && all[cut - 1] != '\t') cut--;
            if (all.length - cut > 8192) cut = all.length;
            carry = java.util.Arrays.copyOfRange(all, cut, all.length);
            return scrubBytes(java.util.Arrays.copyOfRange(all, 0, cut));
        }

        byte[] finish() {
            byte[] rest = carry;
            carry = new byte[0];
            return scrubBytes(rest);
        }

        private static byte[] scrubBytes(byte[] bytes) {
            if (bytes.length == 0) return bytes;
            String text = new String(bytes, java.nio.charset.StandardCharsets.UTF_8);
            String clean = scrub(text);
            return clean == text ? bytes : clean.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        }
    }
}
