package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Which listed files the agent pointed the user to in the turn's last message, and which files changed this turn (design 24 November 2026
 * section 2.2: "the agent's words are a hint, the host's listing is the truth"). A name counts only when the host's list has that file, and, when
 * the turn's start is known, only when the host says it changed since: agents sometimes name files they did not write.
 *
 * <p>Three ways to point: a link ({@code resource_link}, a Markdown link or picture, a {@code file:} address) that resolves to a listed path; a
 * path or a name in the text, in inline code or in plain words, that equals a listed path or the base name of exactly one listed file; and a path
 * the harness reports outside the message (Codex's {@code view_image} and the saved path of a picture it made) when it lies in the task's folder.
 * A path outside the folder, a web address or a name that matches two files by base name points at nothing.
 *
 * <p>Pure Java, no Android classes: checked on the workstation (tests/AcpFoldersCheck.java).
 */
final class AcpPointed {
    /** The most files the "Changed this turn" line shows. */
    static final int CHANGED_LINE = 8;

    /** What the Files screen takes of a turn's last answer: at most this many characters of text, this many links, and this long a Markdown link target (the rest is ignored, never parsed). */
    static final int TURN_TEXT_MAX = 64 * 1024, TURN_LINKS_MAX = 200, TARGET_MAX = 2048;

    private AcpPointed() { }

    /**
     * The listed files the message and the links point to, links first in their order, then the text in the order it names them, each file once.
     *
     * @param workDir        the task's folder on the host, to turn an absolute path into a relative one; "" when unknown (only relative names count)
     * @param text           the turn's last agent message, Markdown as sent; may be null
     * @param links          resource_link addresses and paths the harness reported (view_image, saved pictures); may be null
     * @param requireChanged only files the host marked {@code changed} count (the turn's start is known)
     */
    static List<AcpFolders.Item> pointed(AcpFolders.Listing listing, String workDir, String text, Collection<String> links, boolean requireChanged) {
        List<AcpFolders.Item> candidates = new ArrayList<>();
        Map<String, AcpFolders.Item> byPath = new HashMap<>();
        Map<String, Integer> baseCount = new HashMap<>();
        for (AcpFolders.Item item : listing.all) {
            if (item.generated) continue;
            candidates.add(item);
            byPath.put(item.path, item);
            Integer was = baseCount.get(item.name);
            baseCount.put(item.name, was == null ? 1 : was + 1);
        }
        String root = root(workDir);
        List<AcpFolders.Item> out = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        List<String> targets = new ArrayList<>();
        if (links != null) targets.addAll(links);
        String body = text == null ? "" : text;
        markdownTargets(body, targets);
        for (String target : targets) {
            AcpFolders.Item hit = resolve(target, root, byPath);
            if (hit != null && (!requireChanged || hit.changed) && seen.add(hit.path)) out.add(hit);
        }
        final Map<String, Integer> where = new HashMap<>();
        String plain = withoutRoot(body, root);
        Set<String> inCode = codeSpans(plain);
        for (AcpFolders.Item item : candidates) {
            if (requireChanged && !item.changed || seen.contains(item.path)) continue;
            int at = find(plain, item.path, inCode, false);
            if (at < 0 && baseCount.get(item.name) == 1 && !item.parent.isEmpty()) at = find(plain, item.name, inCode, true);
            if (at >= 0) where.put(item.path, at);
        }
        List<AcpFolders.Item> named = new ArrayList<>();
        for (AcpFolders.Item item : candidates) if (where.containsKey(item.path)) named.add(item);
        Collections.sort(named, new Comparator<AcpFolders.Item>() {
            @Override public int compare(AcpFolders.Item a, AcpFolders.Item b) {
                int byAt = where.get(a.path) - where.get(b.path);
                return byAt != 0 ? byAt : a.path.compareTo(b.path);
            }
        });
        for (AcpFolders.Item item : named) if (seen.add(item.path)) out.add(item);
        return out;
    }

    /** What "Changed this turn" shows: the openable files that changed, newest first, at most {@code limit}, and how many more there are. */
    static final class Changed {
        final List<AcpFolders.Item> shown;
        final int more;

        Changed(List<AcpFolders.Item> shown, int more) { this.shown = shown; this.more = more; }
    }

    /**
     * The files that changed since the turn began and that the phone can offer to open (a picture, PDF, Office file, text, page, sound or film; never
     * a script, an archive or an unknown type), newest first. {@code skip} holds files shown elsewhere (the ones the agent pointed to); may be null.
     */
    static Changed changed(AcpFolders.Listing listing, Collection<AcpFolders.Item> skip, int limit) {
        Set<String> skipped = new HashSet<>();
        if (skip != null) for (AcpFolders.Item item : skip) skipped.add(item.path);
        List<AcpFolders.Item> all = new ArrayList<>();
        for (AcpFolders.Item item : listing.all) {
            if (item.generated || !item.changed || skipped.contains(item.path) || !AcpFileTypes.isOpenable(item.name)) continue;
            all.add(item);
        }
        Collections.sort(all, new Comparator<AcpFolders.Item>() {
            @Override public int compare(AcpFolders.Item a, AcpFolders.Item b) {
                int byTime = Double.compare(b.mtime, a.mtime);
                return byTime != 0 ? byTime : a.path.compareTo(b.path);
            }
        });
        int shown = Math.min(limit, all.size());
        return new Changed(new ArrayList<>(all.subList(0, shown)), all.size() - shown);
    }

    // --- links -----------------------------------------------------------------------------------------------------------------------------

    private static String root(String workDir) {
        if (workDir == null) return "";
        String w = workDir;
        while (w.length() > 1 && w.endsWith("/")) w = w.substring(0, w.length() - 1);
        return w.equals("/") ? "" : w;
    }

    /** The turn's last agent message and its links, bounded: what {@link #turn} keeps. */
    static final class Turn {
        final String text;
        final List<String> links;

        Turn(String text, List<String> links) { this.text = text; this.links = links; }
    }

    /**
     * {@code text} cut to {@link #TURN_TEXT_MAX} characters (never inside a surrogate pair) and at most {@link #TURN_LINKS_MAX} of the {@code links}' addresses (element 1 of
     * each pair; one over {@link #TURN_TEXT_MAX} characters is dropped): the Files screen reads this from the process's own timeline, not from an Intent (Binder's 1 MB limit).
     */
    static Turn turn(CharSequence text, List<String[]> links) {
        int end = text == null ? 0 : Math.min(text.length(), TURN_TEXT_MAX);
        if (end > 0 && end < text.length() && Character.isHighSurrogate(text.charAt(end - 1))) end--;
        List<String> kept = new ArrayList<>();
        if (links != null) for (String[] link : links) {
            if (kept.size() >= TURN_LINKS_MAX) break;
            if (link != null && link.length > 1 && link[1] != null && link[1].length() <= TURN_TEXT_MAX) kept.add(link[1]);
        }
        return new Turn(text == null ? "" : text.subSequence(0, end).toString(), kept);
    }

    /**
     * The targets of the Markdown links in {@code body} ({@code [label](target)}, the parentheses' content without brackets or title), one pass: each "](" is matched with the
     * next ")" after it, found by one moving index, so text with many unfinished links costs its length once and not once per link. A target longer than {@link #TARGET_MAX}
     * characters is skipped.
     */
    static void markdownTargets(String body, List<String> out) {
        int from = 0, close = -1;
        while (true) {
            int open = body.indexOf("](", from);
            if (open < 0) return;
            int start = open + 2;
            if (close < start) {
                close = body.indexOf(')', start);
                if (close < 0) return; // no ")" anywhere after this one: no later link can finish either
            }
            if (close - start <= TARGET_MAX) {
                String inside = body.substring(start, close);
                if (!inside.trim().isEmpty()) out.add(markdownTarget(inside));
                from = close + 1;
            } else {
                from = start;
            }
        }
    }

    /** The address of a Markdown link's parentheses: without angle brackets and without a trailing title. */
    private static String markdownTarget(String inside) {
        String target = inside.trim();
        if (target.startsWith("<")) {
            int close = target.indexOf('>');
            return close > 0 ? target.substring(1, close) : target.substring(1);
        }
        int quote = target.indexOf(" \"");
        return quote > 0 ? target.substring(0, quote).trim() : target;
    }

    /** A link or reported path as a listed file, or null: outside the folder, a web address, or not in the list. */
    private static AcpFolders.Item resolve(String raw, String root, Map<String, AcpFolders.Item> byPath) {
        if (raw == null) return null;
        String target = raw.trim();
        if (target.isEmpty()) return null;
        String lower = target.toLowerCase(java.util.Locale.ROOT);
        if (lower.startsWith("file://")) target = target.substring("file://".length());
        else if (lower.startsWith("file:/")) target = target.substring("file:".length());
        else if (lower.contains("://") || lower.startsWith("mailto:") || lower.startsWith("data:") || lower.startsWith("#")) return null;
        String[] forms = {target, cut(target)};
        for (String form : forms) {
            String relative = relative(decode(form), root);
            if (relative != null && byPath.containsKey(relative)) return byPath.get(relative);
        }
        return null;
    }

    /** The address without its query and fragment ({@code report.html#top}, {@code a.png?raw=1}, {@code main.py#L12}). */
    private static String cut(String target) {
        int end = target.length();
        int hash = target.indexOf('#'), query = target.indexOf('?');
        if (hash >= 0) end = Math.min(end, hash);
        if (query >= 0) end = Math.min(end, query);
        return target.substring(0, end);
    }

    private static String relative(String path, String root) {
        String rest = path;
        if (rest.startsWith("/")) {
            if (root.isEmpty() || !rest.startsWith(root + "/")) return null;
            rest = rest.substring(root.length() + 1);
        }
        while (rest.startsWith("./")) rest = rest.substring(2);
        if (rest.isEmpty() || rest.indexOf('\\') >= 0) return null;
        for (String part : rest.split("/", -1)) if (part.isEmpty() || part.equals(".") || part.equals("..")) return null;
        return rest;
    }

    /** Percent-decoding as UTF-8; text that is not valid percent-coding stays as it is (a name may hold a literal percent sign). */
    static String decode(String text) {
        if (text.indexOf('%') < 0) return text;
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '%' && i + 2 < text.length() && hex(text.charAt(i + 1)) >= 0 && hex(text.charAt(i + 2)) >= 0) {
                bytes.write(hex(text.charAt(i + 1)) * 16 + hex(text.charAt(i + 2)));
                i += 2;
            } else {
                int length = Character.isHighSurrogate(c) && i + 1 < text.length() ? 2 : 1;
                byte[] raw = text.substring(i, i + length).getBytes(StandardCharsets.UTF_8);
                bytes.write(raw, 0, raw.length);
                i += length - 1;
            }
        }
        return new String(bytes.toByteArray(), StandardCharsets.UTF_8);
    }

    private static int hex(char c) { return Character.digit(c, 16); }

    // --- names in the text -----------------------------------------------------------------------------------------------------------------

    /** The text with the task folder's own prefix taken off, so an absolute path in the message reads like a relative one. */
    private static String withoutRoot(String text, String root) {
        if (root.isEmpty()) return text;
        return text.replace("file://" + root + "/", "").replace(root + "/", "");
    }

    /** What stands between single backticks, trimmed. */
    private static Set<String> codeSpans(String text) {
        Set<String> spans = new HashSet<>();
        int i = 0;
        while (true) {
            int open = text.indexOf('`', i);
            if (open < 0) break;
            int close = text.indexOf('`', open + 1);
            if (close < 0) break;
            if (close > open + 1) spans.add(text.substring(open + 1, close).trim());
            i = close + 1;
        }
        return spans;
    }

    /**
     * Where {@code name} stands in {@code text} as a whole name, or -1. A name with an extension is found in plain words and in code; one without
     * (Makefile, LICENSE) only when it is all of a code span, as a plain word would be nearly every sentence.
     */
    private static int find(String text, String name, Set<String> inCode, boolean baseOnly) {
        boolean extension = AcpFolders.nameOf(name).indexOf('.') > 0;
        if (!extension) return inCode.contains(name) ? text.indexOf("`" + name) : -1;
        int from = 0;
        while (true) {
            int at = text.indexOf(name, from);
            if (at < 0) return -1;
            if (boundaryBefore(text, at, baseOnly) && boundaryAfter(text, at + name.length())) return at;
            from = at + 1;
        }
    }

    private static boolean nameChar(char c) { return Character.isLetterOrDigit(c) || c == '_' || c == '-' || c == '.'; }

    private static boolean boundaryBefore(String text, int at, boolean baseOnly) {
        if (at == 0) return true;
        char before = text.charAt(at - 1);
        if (before == '/') { // "./out/a.md" is the relative path; "other/a.md" is somebody else's folder, and a base name never follows a slash
            if (baseOnly || at < 2 || text.charAt(at - 2) != '.') return false;
            return at == 2 || !nameChar(text.charAt(at - 3)) && text.charAt(at - 3) != '/';
        }
        return !nameChar(before);
    }

    private static boolean boundaryAfter(String text, int end) {
        if (end >= text.length()) return true;
        char after = text.charAt(end);
        if (after == '.') return end + 1 >= text.length() || !Character.isLetterOrDigit(text.charAt(end + 1));
        return !(Character.isLetterOrDigit(after) || after == '_' || after == '-' || after == '/');
    }
}
