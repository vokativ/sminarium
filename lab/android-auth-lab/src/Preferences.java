package com.vokativ.phoneagent.authlab;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * "How I like to work": the one global list of plain-language wishes this phone keeps (up to {@link #MAX_RULES} lines of at most
 * {@link #MAX_CHARS} characters, {@link #MAX_BYTES} bytes in all, each one switched on or off). It is used only when the phone creates a new ACP
 * task (never a suite, a one-shot task or an imported session): {@link #snapshot} freezes the switched-on lines into the create request,
 * {@link #files} turns that frozen text into the one create-time file (root {@code AGENTS.md}, the same name for every agent) and
 * {@link #noteBlock} into the first-message note under its own {@code _meta} key. Nothing here changes a launch recipe or a permission setting.
 * One JSON text in a {@link Store} (the app keeps it in a no-backup file); no Android classes, the workstation runs it.
 */
final class Preferences {
    interface Store {
        String get();

        boolean put(String json);
    }

    /** The one file name the phone ever writes into a task folder: the root of the work directory, for every agent. Pinned by a test. */
    static final String FILE_NAME = "AGENTS.md";
    /** The {@code _meta} key of the note block (not the attached-files hint key). */
    static final String NOTE_KEY = "phoneagent/preferences";
    static final int MAX_RULES = 12, MAX_CHARS = 200, MAX_BYTES = 4096;

    enum Problem { EMPTY, TOO_LONG, TOO_MANY, TOO_BIG, CANNOT_SAVE }

    static final class Rule {
        final String text;
        final boolean on;

        Rule(String text, boolean on) { this.text = text; this.on = on; }
    }

    private final Store store;
    private List<Rule> rules = new ArrayList<>();
    private boolean cardDismissed, firstSuccess;

    Preferences(Store store) {
        this.store = store;
        if (!load()) rules = defaults();
    }

    /** The starting list: every line on. */
    static List<Rule> defaults() {
        List<Rule> out = new ArrayList<>();
        for (String text : PreferencesWording.PAD_DEFAULTS) out.add(new Rule(text, true));
        return out;
    }

    /** The group a line is shown in (R4-19): a recommended line's own group, or "Your own" for a line the user wrote or changed. */
    static String group(String text) {
        for (int i = 0; i < PreferencesWording.PAD_DEFAULTS.length; i++) if (PreferencesWording.PAD_DEFAULTS[i].equals(text)) return PreferencesWording.PAD_DEFAULT_GROUPS[i];
        return PreferencesWording.GROUP_OWN;
    }

    synchronized List<Rule> rules() { return Collections.unmodifiableList(new ArrayList<>(rules)); }

    /** The lines that are on, as the text frozen into a create request: one line each, "" when nothing is on. */
    synchronized String snapshot() {
        StringBuilder out = new StringBuilder();
        for (Rule rule : rules) if (rule.on) out.append(out.length() > 0 ? "\n" : "").append(rule.text);
        return out.toString();
    }

    synchronized boolean anyOn() { return !snapshot().isEmpty(); }

    /** How many lines are on, for the Preferences row of home ("9 on"). */
    synchronized int onCount() {
        int on = 0;
        for (Rule rule : rules) if (rule.on) on++;
        return on;
    }

    // --- editing ----------------------------------------------------------------------------------------------------------------------

    /** What is wrong with a list, or null: no empty line, no line over the limit, at most 12 lines, at most 4 KB of text. */
    static Problem check(List<Rule> list) {
        if (list.size() > MAX_RULES) return Problem.TOO_MANY;
        int bytes = 0;
        for (Rule rule : list) {
            if (rule.text.trim().isEmpty()) return Problem.EMPTY;
            if (rule.text.length() > MAX_CHARS) return Problem.TOO_LONG;
            bytes += rule.text.getBytes(StandardCharsets.UTF_8).length + 1;
        }
        return bytes > MAX_BYTES ? Problem.TOO_BIG : null;
    }

    /** A line that looks like a password or key, by the app's own redaction patterns ({@link Redactor}); a warning, never a block, and not sanitising. */
    static boolean looksSecret(String text) { return !Redactor.redact(text).equals(text); }

    /** Names the line that would not fit (the caller shows its problem), or null once the whole list is saved. */
    synchronized Problem replace(List<Rule> next) {
        Problem problem = check(next);
        if (problem != null) return problem;
        List<Rule> before = rules;
        rules = new ArrayList<>(next);
        if (save()) return null;
        rules = before;
        return Problem.CANNOT_SAVE;
    }

    synchronized Problem add(String text) {
        List<Rule> next = new ArrayList<>(rules);
        next.add(new Rule(clean(text), true));
        return replace(next);
    }

    synchronized Problem edit(int index, String text) {
        if (index < 0 || index >= rules.size()) return null;
        List<Rule> next = new ArrayList<>(rules);
        next.set(index, new Rule(clean(text), rules.get(index).on));
        return replace(next);
    }

    synchronized Problem toggle(int index) {
        if (index < 0 || index >= rules.size()) return null;
        List<Rule> next = new ArrayList<>(rules);
        next.set(index, new Rule(rules.get(index).text, !rules.get(index).on));
        return replace(next);
    }

    synchronized Problem remove(int index) {
        if (index < 0 || index >= rules.size()) return null;
        List<Rule> next = new ArrayList<>(rules);
        next.remove(index);
        return replace(next);
    }

    /** "Start again from the recommended list". */
    synchronized Problem restart() { return replace(defaults()); }

    /** One line: line breaks and runs of spaces become one space, so a line stays one line of the file. */
    static String clean(String text) { return text == null ? "" : text.replaceAll("\\s+", " ").trim(); }

    // --- the home card ---------------------------------------------------------------------------------------------------------------

    /** A task of this phone finished well: from then on the home card may be offered (once). */
    synchronized void taskSucceeded() {
        if (firstSuccess) return;
        firstSuccess = true;
        save();
    }

    synchronized boolean cardVisible() { return firstSuccess && !cardDismissed; }

    /** A scripted test run (PhoneActivity's lab extras) starts with the offer either due or not yet; never called by a real run. */
    synchronized void resetOffer(boolean due) {
        firstSuccess = due;
        cardDismissed = false;
        save();
    }

    synchronized void dismissCard() {
        if (cardDismissed) return;
        cardDismissed = true;
        save();
    }

    // --- what is sent ------------------------------------------------------------------------------------------------------------------

    /**
     * The create request's {@code files} map for a frozen list: exactly {@link #FILE_NAME} with the text, or null when the list is empty. The
     * name is never built from anything else: no folder (a harness reads settings from {@code .claude/}, {@code .pi/}, {@code .omp/},
     * {@code .vibe/}), no {@code CLAUDE.md}, {@code SYSTEM.md}, {@code APPEND_SYSTEM.md} or {@code AGENTS.override.md}. The bytes are not redacted
     * on the way (the host writes them as they are).
     */
    static Map<String, Object> files(String frozen) {
        if (frozen == null || frozen.isEmpty()) return null;
        Map<String, Object> out = new LinkedHashMap<>();
        out.put(FILE_NAME, Base64.getEncoder().encodeToString(fileText(frozen).getBytes(StandardCharsets.UTF_8)));
        return out;
    }

    /** The first-message note: one text block of its own, marked so the phone's bubble does not show it. */
    static Map<String, Object> noteBlock(String frozen) {
        return AcpValues.object("type", "text", "text", noteText(frozen), "_meta", AcpValues.object(NOTE_KEY, Boolean.TRUE));
    }

    /** Sent to the agent, not shown on the phone's screens. */
    static String fileText(String frozen) {
        return "# How I like to work\n\nThese are my preferences. They are wishes, not rules, and my messages come first.\n\n" + fenced(frozen) + "\n";
    }

    /** Sent to the agent, not shown on the phone's screens. */
    static String noteText(String frozen) {
        return "How I like to work (my preferences, from my phone; wishes, not rules; my messages come first; the same list is in " + FILE_NAME + " in your working folder):\n\n"
            + fenced(frozen);
    }

    /**
     * The lines as literal text: in a code fence (longer than any run of backticks in the text), with an invisible mark after every "@" that
     * starts a word, so an agent that loads {@code @path} imports (Claude Code, Oh My Pi) never reads a file named in a wish.
     */
    private static String fenced(String frozen) {
        int longest = 0, run = 0;
        for (int i = 0; i < frozen.length(); i++) {
            run = frozen.charAt(i) == '`' ? run + 1 : 0;
            longest = Math.max(longest, run);
        }
        StringBuilder fence = new StringBuilder("```");
        while (fence.length() <= longest) fence.append('`');
        StringBuilder body = new StringBuilder();
        for (String line : frozen.split("\n")) body.append("- ").append(literal(line)).append('\n');
        return fence + "text\n" + body + fence;
    }

    static String literal(String line) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < line.length(); i++) {
            char c = line.charAt(i);
            out.append(c);
            if (c == '@' && (i == 0 || !Character.isLetterOrDigit(line.charAt(i - 1)))) out.append('\u200b');
        }
        return out.toString();
    }

    // --- the text ------------------------------------------------------------------------------------------------------------------------

    private boolean load() {
        String text = store.get();
        if (text == null || text.isEmpty()) return false;
        Object parsed;
        try { parsed = Json.parse(text); } catch (IllegalArgumentException damaged) { return false; }
        Map<String, Object> root = AcpValues.map(parsed);
        cardDismissed = AcpValues.bool(root, "card_dismissed", false);
        firstSuccess = AcpValues.bool(root, "first_success", false);
        if (!(root.get("rules") instanceof List)) return false;
        List<Rule> read = new ArrayList<>();
        for (Object item : AcpValues.list(root, "rules")) {
            Map<String, Object> one = AcpValues.map(item);
            String line = clean(AcpValues.str(one, "text"));
            if (!line.isEmpty() && line.length() <= MAX_CHARS) read.add(new Rule(line, AcpValues.bool(one, "on", true)));
        }
        if (check(read) != null) return false; // a damaged or hand-edited file: back to the starting list
        rules = read;
        return true;
    }

    private boolean save() {
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("version", 1);
        List<Object> out = new ArrayList<>();
        for (Rule rule : rules) out.add(AcpValues.object("text", rule.text, "on", rule.on));
        root.put("rules", out);
        root.put("card_dismissed", cardDismissed);
        root.put("first_success", firstSuccess);
        return store.put(Json.write(root));
    }
}
