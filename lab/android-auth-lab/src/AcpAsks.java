package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * The "asks" classifier (docs/ACP.md section 8A): is the agent's last message of a finished turn waiting for the user? Two tiers, purely local
 * string logic over the host's merged, redacted last-message text. No model is ever called and no text leaves this class: the result is the
 * tier plus the NAMES of the rules that fired, never a phrase or a character of the message.
 *
 * <pre>
 * prepare: strip fenced code, inline code and URLs
 * tier 1 {@link #QUESTION}: a '?' in the last 600 characters, or a class A phrase in the last 250
 * tier 2 {@link #MAYBE}:    not tier 1, and a class B phrase in the last 250
 * </pre>
 *
 * The phrase families and the two windows are the ones of private-artifacts/question-heuristics/recommendation-v2.md (section 3), taken from its
 * feature extractor and frozen: class B is the hand-off grammar (decision_for_you, waiting_user, if_you, your_call), class A is every other
 * family. agentd runs the same rules in lab/linux-vm/agentd/acp_asks.py; lab/client/tests/acp_asks_cases.json is run through both.
 *
 * Pure Java 8, no Android classes. The regular expressions avoid the {@code UNICODE_CHARACTER_CLASS} flag (Android's engine and the JDK's
 * differ on it): word boundaries are written as look-arounds over letters, digits and the underscore, which both engines read the same way.
 */
final class AcpAsks {
    /** Tier 1: the agent asked the user something. */
    static final String QUESTION = "question";
    /** Tier 2: the agent seems to wait for the user (a hand-off), without a question. */
    static final String MAYBE = "maybe";

    /**
     * The switch of the promotion: false, so a flag changes nothing on the board (shadow mode); true moves a tier 1 row to Needs you and a tier 2 row
     * to its own labelled sub-lane inside Needs you (AcpBoard). Flipped by the owner after the shadow review, in one line.
     */
    static final boolean PROMOTE = false;

    static final int QUESTION_MARK_WINDOW = 600;
    static final int PHRASE_WINDOW = 250;
    /** The newest characters of a message that are kept while it streams (a message is never longer than the log's 1 MiB event; this bounds memory). */
    static final int MAX_TEXT = 262144;
    /** The rule name of the question-mark signal. */
    static final String QMARK = "qmark";

    private static final int FLAGS = Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE | Pattern.MULTILINE | Pattern.UNIX_LINES;
    private static final String WORD = "[\\p{L}\\p{N}_]";
    private static final Pattern FENCE = Pattern.compile("```.*?```", Pattern.DOTALL | Pattern.UNIX_LINES);
    private static final Pattern INLINE = Pattern.compile("`[^`\\n]*`");
    private static final Pattern URL = Pattern.compile("https?://[^\\s\\p{Z}\\u0085\\u001c-\\u001f]+");

    /** Class A, the phrases aimed at the user: a request, a question, a choice. Insertion order is the order names are reported in. */
    private static final Map<String, Pattern> CLASS_A = new LinkedHashMap<String, Pattern>();
    /** Class B, the hand-off grammar: "when you're ready", "once you've", "for you:", "waiting for you", "if you want", "your call". */
    private static final Map<String, Pattern> CLASS_B = new LinkedHashMap<String, Pattern>();

    static {
        a("should_i", "\\b(should|shall) (i|we)\\b");
        a("would_you", "\\bwould you (like|prefer|want)\\b");
        a("do_you_want", "\\bdo you (want|prefer|need|have|know)\\b");
        a("want_me", "\\bwant me to\\b");
        a("let_me_know", "\\blet me know\\b");
        a("which", "\\bwhich (one|option|do you|would you|of (these|them))\\b");
        a("tell_me", "\\btell me\\b");
        a("please_x", "\\bplease (confirm|choose|specify|clarify|advise|provide|decide|say|reply|answer|share|let me)\\b");
        b("waiting_user", "\\b(waiting|awaiting|waits?|standing by) (on |for )?(you|your|the owner|owner)\\b|\\bwaiting for (a|your) (go|decision|answer|reply|approval)\\b");
        a("say_reply", "\\b(say|reply|answer|respond|write back) (with |like |by |in one line|which|if you|when|the word|[\"\u201c'`])");
        b("decision_for_you", "\\b(decisions?|questions?|needs?|input|approval|go-ahead) (for|from) you\\b|\\bfor you:|\\bneeds you\\b"
            + "|\\byour (decision|go|go-ahead|approval|pick|choice)\\b|\\bwhen you['\u2019]?re ready\\b|\\btell me when\\b|\\bsay when\\b|\\bonce you['\u2019]?ve\\b");
        b("your_call", "\\b(your call|your decision|up to you|you decide|your choice)\\b");
        a("can_could_you", "\\b(can|could|would|will) you (please )?(confirm|provide|share|tell|send|clarify|check|give|paste|point|say|let)\\b");
        a("before_i", "\\bbefore i (proceed|continue|go|start|do|make|change|run|apply|implement|move)\\b");
        b("if_you", "\\bif you (want|like|prefer|['\u2019]d like|would like|agree|approve|confirm|are ok|['\u2019]re ok)\\b");
        a("once_you", "\\bonce you (confirm|tell|let|approve|answer|reply|say|decide|have|provide)\\b");
        a("i_need", "\\bi need (you|your|to know|a decision|an answer|input|confirmation)\\b");
        a("proceed_q", "\\b(ok|okay) to (proceed|go|continue)\\b|\\bproceed\\?|\\bgo ahead\\?|\\bshall we\\b");
        a("reply_with", "\\b(reply|respond|answer) (with|yes|no)\\b|\\bsay the word\\b|\\bgive me the go\\b|\\bsay (yes|go|ok)\\b");
        a("how_would", "\\bhow (would|do) you (like|want|prefer)\\b|\\bwhat would you (like|prefer)\\b");
        a("options", "\\b(option|choice) ?[ab1-3]\\b|\\boptions?:[ \t]*$");
        // The Serbian forms of the list: the same family, written with the diacritics (\u017e \u0161 \u0107).
        a("sr", "\\b(da li|\u017eeli\u0161|zelis|\u017eelite|javi|reci mi|\u0161ta misli\u0161|sta mislis|ho\u0107e\u0161|hoces|da nastavim|sa\u010dekam|sacekam|kako \u017eeli\u0161|koju)\\b");
    }

    private static void a(String name, String regex) { CLASS_A.put(name, Pattern.compile(boundaries(regex), FLAGS)); }

    private static void b(String name, String regex) { CLASS_B.put(name, Pattern.compile(boundaries(regex), FLAGS)); }

    /**
     * {@code \b} as a look-around over {@link #WORD}: a boundary that opens a word (after the start of the pattern, "|" or "(") must not follow a word
     * character, one that closes it (after a letter, ")" or "]") must not precede one. Every {@code \b} of the lists is one of those two.
     */
    static String boundaries(String regex) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < regex.length(); i++) {
            if (regex.startsWith("\\b", i)) {
                char before = i == 0 ? '|' : regex.charAt(i - 1);
                boolean closing = before == ')' || before == ']' || Character.isLetterOrDigit(before);
                out.append(closing ? "(?!" + WORD + ")" : "(?<!" + WORD + ")");
                i++;
            } else if (regex.charAt(i) == '\\' && i + 1 < regex.length()) {
                out.append(regex, i, i + 2);
                i++;
            } else {
                out.append(regex.charAt(i));
            }
        }
        return out.toString();
    }

    private AcpAsks() { }

    /** The result of one classification: the tier (null: none) and the names of every rule that fired. Content-free. */
    static final class Result {
        final String asks;
        final List<String> signals;

        Result(String asks, List<String> signals) { this.asks = asks; this.signals = Collections.unmodifiableList(signals); }

        /** The signals as a list a JSON writer takes. */
        List<Object> signalList() { return new ArrayList<Object>(signals); }
    }

    /** The tier of a text; null when neither tier fires. */
    static Result classify(String text) {
        if (text == null) return new Result(null, new ArrayList<String>());
        String prepared = strip(clean(text));
        List<String> signals = new ArrayList<String>();
        if (lastCharacters(prepared, QUESTION_MARK_WINDOW).indexOf('?') >= 0) signals.add(QMARK);
        String tail = lastCharacters(prepared, PHRASE_WINDOW);
        for (Map.Entry<String, Pattern> family : CLASS_A.entrySet()) if (family.getValue().matcher(tail).find()) signals.add(family.getKey());
        for (Map.Entry<String, Pattern> family : CLASS_B.entrySet()) if (family.getValue().matcher(tail).find()) signals.add(family.getKey());
        return new Result(tier(signals), signals);
    }

    /** The tier the named rules give: tier 1 for the question mark or any class A family, else tier 2 for a class B family, else null. */
    static String tier(Collection<String> signals) {
        boolean b = false;
        for (String name : signals) {
            if (CLASS_A.containsKey(name) || QMARK.equals(name)) return QUESTION;
            if (CLASS_B.containsKey(name)) b = true;
        }
        return b ? MAYBE : null;
    }

    /** The names of the families of a class, in report order. */
    static List<String> families(boolean classA) { return new ArrayList<String>((classA ? CLASS_A : CLASS_B).keySet()); }

    /** Fenced code, inline code and URLs become a space, so a question in a code block or a "?" in a link is not read as the agent's. */
    static String clean(String text) {
        String t = FENCE.matcher(text).replaceAll(" ");
        t = INLINE.matcher(t).replaceAll(" ");
        return URL.matcher(t).replaceAll(" ");
    }

    /** Python's {@code str.strip}: Unicode white space at both ends. */
    static String strip(String text) {
        int start = 0, end = text.length();
        while (start < end && space(text.codePointAt(start))) start += Character.charCount(text.codePointAt(start));
        while (end > start && space(text.codePointBefore(end))) end -= Character.charCount(text.codePointBefore(end));
        return text.substring(start, end);
    }

    private static boolean space(int cp) { return Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0x85; }

    /** The last {@code count} characters (code points, as the rule counts them), or all of it. */
    static String lastCharacters(String text, int count) {
        int points = text.codePointCount(0, text.length());
        return points <= count ? text : text.substring(text.offsetByCodePoints(text.length(), -count));
    }

    /**
     * The text of the agent's last message while a turn runs: what comes after the newest tool call (a new tool call, or the echo of the user's
     * own message, starts it over). Thought chunks and every other update change nothing. Bounded by {@link #MAX_TEXT}. Not thread safe: the
     * session calls it under its own lock.
     */
    static final class TurnText {
        private final StringBuilder text = new StringBuilder();

        /** An update of the turn: its {@code sessionUpdate} kind and, for an {@code agent_message_chunk} with text content, the text (else null). */
        void note(String kind, String chunk) {
            if (kind == null) return;
            switch (kind) {
                case "agent_message_chunk":
                    if (chunk == null || chunk.isEmpty()) return;
                    text.append(chunk);
                    if (text.length() > MAX_TEXT) { // MAX_TEXT counts code points, as agentd's does: a supplementary character is one
                        int points = text.codePointCount(0, text.length());
                        if (points > MAX_TEXT) text.delete(0, text.offsetByCodePoints(0, points - MAX_TEXT));
                    }
                    return;
                case "tool_call": case "user_message_chunk":
                    text.setLength(0);
                    return;
                default:
            }
        }

        /** The text so far, and starts over. */
        String take() {
            String out = text.toString();
            text.setLength(0);
            return out;
        }

        void reset() { text.setLength(0); }
    }

    /** The values a snapshot's {@code last_turn.asks} may hold. */
    static final Set<String> TIERS = Collections.unmodifiableSet(new HashSet<String>(Arrays.asList(QUESTION, MAYBE)));
}
