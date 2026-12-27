package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Masks credentials in session output before anything stores or shows it (backlog §12): output.log, screen.txt,
 * status.json and, through them, any client. Plain Java (no Android), so tests/RedactorCheck.java and
 * tests/RedactorFuzz.java run it on a JVM; the APK runs RedactorCheck too (action=redactortest).
 *
 * Canonical form (PR #22, Fable analysis 1): escape sequences may sit anywhere inside a credential's syntax (a colour
 * around a field name, a cursor command after a separator). Every piece of text is therefore matched without its
 * escapes, using one escape grammar for the whole app (ESCAPES; SessionRunner renders screen.txt with the same one), and
 * each match is mapped back through an offset map to the raw bytes it covers, which are replaced by the mask. Escapes
 * outside a credential stay, so the output still renders.
 *
 * Streaming: only complete lines (ending at \n or \r) are stored, each masked with all of its context; a line that ends
 * in a field still waiting for its value is joined with the lines that bring it. An incomplete credential at the end of
 * its line (a JWT before its signature, a \r redraw) is masked there and the stream stays tainted: the start of the next
 * line is masked too. An unfinished line is only shown, through previewOf(), which leaves out any tail that could still be a
 * credential. At the seams where the stream must let go of text without its full context (the end of the output, a line
 * longer than HOLD_LIMIT), a tail that could be a credential is masked, never stored raw. Text is handled as ISO-8859-1,
 * so every byte maps to one char and back.
 */
final class Redactor {
    static final int HOLD_LIMIT = 1024 * 1024;
    /** How far back from the end a match that could still continue is looked for. */
    static final int TAIL = 4 * 1024;
    /** How much of the held text a preview looks at (the screen tail shows 3000 characters). */
    static final int PREVIEW_WINDOW = 64 * 1024;
    private static final String MASK = "<redacted>";
    /** Shown instead of text the redactor could not process: withheld, never stored raw. */
    static final String WITHHELD = "<redaction failed: output withheld>";

    /**
     * The app's one escape grammar: CSI with parameter and intermediate bytes (ESC[1m, ESC[4:3m, ESC[?25l, ESC[1 q),
     * OSC/DCS/PM/APC strings ended by BEL or ST (titles, hyperlinks), character-set selection (ESC(B), and the two-byte
     * escapes (ESC7, ESC8, ESC=, ...).
     */
    static final Pattern ESCAPES = Pattern.compile("\\x1B\\[[0-?]*+[ -/]*+[@-~]|\\x1B[\\]P_^][^\\x07\\x1B]*+(?:\\x07|\\x1B\\\\)"
        + "|\\x1B[()*+][0-9A-Za-z]|\\x1B[=>78MDEHcNO]");
    /** An OSC, DCS, PM or APC string, with its payload as group "p". */
    private static final Pattern OSC = Pattern.compile("\\x1B[\\]P_^](?<p>[^\\x07\\x1B]*+)(?:\\x07|\\x1B\\\\)");
    /** An escape cut off at the end of the text: more of it may follow. */
    private static final Pattern PARTIAL_ESCAPE = Pattern.compile("(?:\\x1B[\\]P_^][^\\x07\\x1B]*+\\x1B?|\\x1B(?:\\[[0-?]*+[ -/]*+|[()*+])?)$");

    /** Where a generic token may start: not inside a word, or right after a written-out \n, \t or a %xx escape. */
    private static final String START = "(?:(?<![A-Za-z0-9])|(?<=\\\\[nrtbf])|(?<=%[0-9A-Fa-f]{2}))";

    /** Token shapes, each masked as a whole. Order matters only where shapes overlap (sk-ant- before sk-). */
    private static final Pattern TOKENS = Pattern.compile(String.join("|",
        "sk-ant-[A-Za-z0-9_-]{16,}",                                  // Anthropic API keys and OAuth tokens
        START + "sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}",           // OpenAI
        "ya29\\.[A-Za-z0-9_-]{16,}",                                  // Google access tokens
        START + "1//[A-Za-z0-9_-]{20,}",                              // Google refresh tokens
        "AIza[0-9A-Za-z_-]{35}",                                      // Google API keys
        "gh[pousr]_[A-Za-z0-9]{30,}",                                 // GitHub tokens
        "github_pat_[A-Za-z0-9_]{22,}",
        "eyJ[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}", // JWTs (ID tokens, Codex access tokens)
        "glpat-[A-Za-z0-9_-]{20,}",                                   // GitLab
        "xox[abposre]-[A-Za-z0-9-]{20,}",                             // Slack
        START + "npm_[A-Za-z0-9]{30,}",                                // npm
        START + "hf_[A-Za-z0-9]{30,}",                                // Hugging Face
        "pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{40,}",                     // PyPI
        START + "[sr]k_(?:live|test)_[A-Za-z0-9]{20,}",               // Stripe
        START + "hvs\\.[A-Za-z0-9_-]{20,}",                            // Vault
        START + "AKIA[0-9A-Z]{16}",                                   // AWS access key id (its secret is a named field)
        START + "-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"       // PEM: the lines after it are masked by the stream (taint 3)
    ));

    /**
     * The value shapes of lab/shared/acp_redaction_rules.json (R5-2-01), compiled: applied on top of TOKENS by every use of this class once
     * AcpFrames.useRules has loaded the file (the same patterns agentd's acp_redact.py applies). Each shape is a pattern in the syntax Java and
     * Python both read; {START} stands for the file's start text. A shape with a named group v masks that group, any other the whole match.
     * {@code probe} is TOKENS and the shapes without a group in one pattern, for telling whether a token could continue past the end of the text.
     */
    static final class Shapes {
        private final Pattern[] each;
        private final boolean[] grouped;
        final Pattern probe;

        /** Throws IllegalArgumentException (PatternSyntaxException) if a pattern does not compile. */
        Shapes(String start, List<String> patterns) {
            each = new Pattern[patterns.size()];
            grouped = new boolean[each.length];
            StringBuilder plain = new StringBuilder(TOKENS.pattern());
            for (int i = 0; i < each.length; i++) {
                String text = patterns.get(i).replace("{START}", start);
                each[i] = Pattern.compile(text);
                grouped[i] = text.contains("(?<v>");
                if (!grouped[i]) plain.append("|(?:").append(text).append(")");
            }
            probe = Pattern.compile(plain.toString());
        }

        private void addSpans(Canon c, List<int[]> spans) {
            for (int i = 0; i < each.length; i++) {
                Matcher m = each[i].matcher(c.text);
                while (m.find()) {
                    int from = grouped[i] ? m.start("v") : m.start(), to = grouped[i] ? m.end("v") : m.end();
                    spans.add(new int[] {c.start(from), c.end(to)});
                }
            }
        }
    }

    private static volatile Shapes shapes;

    /** Installs the value shapes of the rules file in force; every Redactor use masks them from now on. */
    static void useShapes(Shapes loaded) { shapes = loaded; }

    private static Pattern tokens() {
        Shapes loaded = shapes;
        return loaded == null ? TOKENS : loaded.probe;
    }

    /**
     * Names whose values are credentials, in any case: anything ending in token, secret, api_key/apikey/api-key or
     * password, with or without an underscore or dash before it (refresh_token, authToken, GH_TOKEN, x-api-key,
     * clientSecret), and secret, password, passwd. "tokens" is not one, so max_tokens stays. At most 64 characters before
     * the ending, not possessive (refresh_token must backtrack to its ending): unbounded, every start in a long run of
     * dashes or base64url scanned to its end (PR #22 Opus check, P2-1).
     */
    private static final String NAMES = "secret|password|passwd|[a-z0-9_-]{0,64}(?:token|secret|api[_-]?key|password|passwd"
        + "|secret[_-]?(?:access[_-]?)?key(?:[_-]?base)?|private[_-]?key|(?:signing|encryption|master|licen[cs]e|service[_-]?account|session|auth|access|deploy)[_-]?key(?:[_-]?id)?|key[_-]?data)";
    /** A quote, escaped any number of levels (", \", \\\", ...), or a single quote or backtick. */
    private static final String Q = "(?:\\\\\\\\)*+\\\\?[\"'`]";
    /** Markdown around a name or value (**GH_TOKEN**, `refresh_token`). */
    private static final String DECO = "[*`]*+";
    /** Where a field name may start: not inside a word, and not right after a dash (one scan per dash run, P2-1). */
    private static final String NAME_START = "(?<![A-Za-z0-9_-])";

    /*
     * Field forms, each a visible prefix (name, separator, opening quote) and a masked value (group "v"): JSON and other
     * quoted names; Pi's and OMP's own "access" and "refresh" (pi-ai's auth/oauth/openai-codex.js), quoted or with a
     * quoted value of 16 characters at least, since the words are common; name=value and name: value (environment,
     * query strings and fragments, YAML); Bearer and Basic values. Not code=: device sign-in links carry the user code
     * that way, and Claude's sign-in link has code=true.
     */
    /** A separator: =, :, a hash rocket (=>) or a percent-encoded = or : (%3D, %3A). */
    private static final String SEP = "(?:=>|[=:]|%3[DdAa])";
    private static final String JSON_P = DECO + Q + "(?:" + NAMES + ")" + Q + DECO + "\\s*+" + SEP + "\\s*+" + DECO + Q;
    private static final String PI_P = "(?:" + Q + "(?:access|refresh)" + Q + "\\s*+:\\s*+" + Q + "|" + NAME_START + "(?:access|refresh)\\s*+[=:]\\s*+[\"'`])";
    private static final String KV_P = NAME_START + DECO + "(?:" + NAMES + ")['\"`*]*+\\s*+" + SEP + "\\s*+['\"`*]*+";
    /** KV_P up to its separator, for a value in quotes. */
    private static final String KV_NAME = NAME_START + DECO + "(?:" + NAMES + ")[*`]*+\\s*+" + SEP + "\\s*+(?:[A-Z][A-Za-z]*+\\()?";
    private static final String BEARER_P = START + "(?:Bearer[*`]*+\\s++[*`]*+|Basic\\s++)";
    /** JSON_P without its final quote: the value's own quote decides where it ends (PR #22 review round A, A-2). */
    private static final String JSON_NAME = DECO + Q + "(?:" + NAMES + ")" + Q + DECO + "\\s*+" + SEP + "\\s*+" + DECO;
    /** The first line of a PEM private key; the stream masks the lines after it (taint 3). */
    private static final Pattern PEM_BEGIN = Pattern.compile("-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----\\s*$");
    private static final Pattern[] FIELD_FORMS = {
        // A double-quoted value: up to its own closing quote, with JSON's backslash escapes (an apostrophe inside stays).
        Pattern.compile("(?i)" + JSON_NAME + "\"(?<v>(?:[^\"\\\\]|\\\\.){4,}+)"),
        // A value in escaped quotes (JSON inside a JSON string): up to the next backslash.
        Pattern.compile("(?i)" + JSON_NAME + "(?:\\\\\\\\)*+\\\\\"(?<v>[^\"\\\\]{8,})"),
        // Single quotes (Python, YAML) and backticks (markdown): up to the same quote.
        Pattern.compile("(?i)" + JSON_NAME + "'(?<v>(?:[^'\\\\]|\\\\.){4,}+)"),
        Pattern.compile("(?i)" + JSON_NAME + "`(?<v>[^`]{8,})"),
        Pattern.compile("(?i)" + PI_P + "(?<v>[^\"'`\\\\\\s]{16,})"),
        Pattern.compile("(?i)" + KV_P + "(?<v>[^\\s'\"`&#;,}]{8,})"),
        // An unquoted name with a quoted value (PASSWORD="correct horse battery staple", YAML password: '...'): the value
        // runs to its own closing quote, spaces and other quotes included (PR #22 review round B, B-1).
        Pattern.compile("(?i)" + KV_NAME + "\"(?<v>(?:[^\"\\\\]|\\\\.){4,}+)"),
        Pattern.compile("(?i)" + KV_NAME + "'(?<v>(?:[^'\\\\]|\\\\.){4,}+)"),
        // URL userinfo (DATABASE_URL=postgres://user:password@host, git clone https://user:token@host): the password.
        Pattern.compile("(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,20}+://[^\\s/@:'\"`]{0,256}+:(?<v>[^\\s/@'\"`]++)@"),
        // A credential as a command-line argument an agent echoes (curl -u user:pass, --password x, --token x, httpie -a).
        // The flag name before its ending is capped at 64 characters: unbounded, a long run of dashes backtracks.
        Pattern.compile("(?i)(?<![A-Za-z0-9_-])(?:--?[a-z0-9-]{0,64}(?:token|secret|password|passwd|api-?key|bearer)|--auth)[= ]\\s*+(?<v>[^\\s'\"`<$-][^\\s'\"`]{7,})"),
        Pattern.compile("(?<![A-Za-z0-9_])(?:-u|-a|--user|--auth|--proxy-user)[= ]\\s*+[^\\s:'\"`]++:(?<v>(?![0-9]++(?:\\s|$)|\\$)[^\\s'\"`]{4,})"),
        // The same with a quoted value (mysql --password 'correct horse battery staple', curl -u 'bob:pass'): up to the
        // closing quote; "$TOKEN", '<token>' and '-...' stay (PR #22 review round C, C-2).
        Pattern.compile("(?i)(?<![A-Za-z0-9_-])(?:--?[a-z0-9-]{0,64}(?:token|secret|password|passwd|api-?key|bearer)|--auth)[= ]\\s*+\"(?<v>(?![$<-])(?:[^\"\\\\]|\\\\.){4,}+)"),
        Pattern.compile("(?i)(?<![A-Za-z0-9_-])(?:--?[a-z0-9-]{0,64}(?:token|secret|password|passwd|api-?key|bearer)|--auth)[= ]\\s*+'(?<v>(?![$<-])[^']{4,}+)"),
        Pattern.compile("(?<![A-Za-z0-9_])(?:-u|-a|--user|--auth|--proxy-user)[= ]\\s*+['\"][^\\s:'\"`]++:(?<v>(?![0-9]++['\"]|\\$)[^'\"]{4,}+)"),
        // .netrc
        Pattern.compile("(?i)(?<![A-Za-z0-9_])login\\s++\\S++\\s++password\\s++(?<v>[^\\s'\"`]{4,})"),
        // XML elements (<password>, maven settings.xml; AWS STS <SessionToken>) and OMP's {"type":"api","key":"..."}.
        Pattern.compile("(?i)<(?:" + NAMES + ")(?:\\s[^>]{0,256}+)?>\\s*+(?<v>[^<\\s]{4,})"),
        Pattern.compile("\"type\"\\s*+:\\s*+\"api\"\\s*+,\\s*+\"key\"\\s*+:\\s*+\"(?<v>(?:[^\"\\\\]|\\\\.){4,}+)"),
        // Any Authorization scheme (Token, Bot, OAuth, ...): the credential after the scheme word, 12 characters or more.
        Pattern.compile("(?i:(?:proxy-)?authorization)['\"`*]*+\\s*+[:=]\\s*+['\"`*]*+(?:[A-Za-z][A-Za-z0-9-]*+\\s++)?(?<v>[A-Za-z0-9._~+/-]{12,}=*)"),
        Pattern.compile(START + "(?i:Bearer)[*`]*+\\s++[*`]*+(?<v>[A-Za-z0-9._~+/-]{16,}=*)"),
        // Basic after Authorization (any base64, alphabetic too: "user:pass" is dXNlcjpwYXNz; A-3); elsewhere only a
        // base64 value with a digit, + / or padding, so "Basic configuration" in prose stays.
        Pattern.compile("(?i:(?:proxy-)?authorization)['\"`*]*+\\s*+[:=]\\s*+['\"`*]*+(?i:basic)\\s++(?<v>[A-Za-z0-9+/]{8,}={0,2})"),
        Pattern.compile(START + "(?i:basic)\\s++(?<v>(?=[A-Za-z]*+[0-9+/=])[A-Za-z0-9+/]{12,}={0,2})"),
    };
    /** All field forms in one pattern, for the could-it-continue test (one regex run per start instead of five). */
    private static final Pattern ANY_FIELD;
    static {
        StringBuilder any = new StringBuilder();
        for (Pattern form : FIELD_FORMS) any.append(any.length() == 0 ? "" : "|").append("(?:").append(form.pattern().replace("(?<v>", "(?:")).append(")");
        ANY_FIELD = Pattern.compile(any.toString());
    }
    /** A field's visible part (name, separator, opening quote), at the start of a credential. */
    private static final Pattern FIELD_PREFIX = Pattern.compile("(?i)(?:" + JSON_P + "|" + PI_P + "|" + KV_P + "|" + BEARER_P + ")");
    /** The same, ending where a value would start. */
    private static final Pattern FIELD_BEFORE = Pattern.compile("(?i)(?:" + JSON_P + "|" + PI_P + "|" + KV_P + "|" + BEARER_P + ")$");
    /** A field still waiting for its value at the end of a line: its name, maybe its separator and opening quote. */
    private static final Pattern UNFINISHED_FIELD = Pattern.compile("(?i)(?:" + DECO + Q + "(?:access|refresh|" + NAMES + ")" + Q + DECO
        + "(?:\\s*+" + SEP + "\\s*+" + DECO + "(?:" + Q + ")?)?"
        + "|" + NAME_START + DECO + "(?:" + NAMES + ")['\"`*]*+(?:\\s*+" + SEP + "\\s*+['\"`*]*+)?"
        + "|" + NAME_START + "(?:access|refresh)\\s*+[=:]\\s*+"
        // An XML opening tag of a credential name, its value on the next line, and a .netrc login line, its password on
        // the next line (PR #22 review round C, C-1).
        + "|<(?:" + NAMES + ")(?:\\s[^>]{0,256}+)?>"
        + "|" + NAME_START + "login\\s++\\S++"
        + "|" + START + "(?:Bearer|Basic)[*`]*+)\\s*+$");

    // ---------------------------------------------------------------------------------------
    // Canonical form.

    /** Text without its escapes, and for each character of it the offset of that character in the original. */
    static final class Canon {
        final String text, original;
        private final int[] raw;
        private final int rawLength;

        Canon(String original) {
            StringBuilder out = new StringBuilder(original.length());
            int[] map = new int[original.length() + 1];
            Matcher m = ESCAPES.matcher(original);
            int at = 0;
            while (m.find()) {
                for (int i = at; i < m.start(); i++) { map[out.length()] = i; out.append(original.charAt(i)); }
                at = m.end();
            }
            for (int i = at; i < original.length(); i++) { map[out.length()] = i; out.append(original.charAt(i)); }
            text = out.toString();
            this.original = original;
            raw = map;
            rawLength = original.length();
        }

        /** The original offset where canonical position i starts (escapes before it are outside). */
        int start(int i) { return i < text.length() ? raw[i] : rawLength; }

        /** The original offset just after canonical position i - 1 (escapes after it are outside). */
        int end(int i) { return i == 0 ? (text.isEmpty() ? rawLength : raw[0]) : raw[i - 1] + 1; }
    }

    // ---------------------------------------------------------------------------------------
    // Matching.

    /** Redacts one complete piece of text; if the patterns fail on it (a regex stack overflow), withholds it. */
    static String redact(String text) {
        try {
            return apply(text, spans(new Canon(text)));
        } catch (RuntimeException | StackOverflowError error) {
            return WITHHELD + (text.endsWith("\n") || text.endsWith("\r") ? "\n" : "");
        }
    }

    static byte[] redact(byte[] bytes) {
        return redact(new String(bytes, StandardCharsets.ISO_8859_1)).getBytes(StandardCharsets.ISO_8859_1);
    }

    /**
     * The original spans of every token and field value in c, as {start, end}: in the text, and inside the payload of
     * every OSC string (a hyperlink's target, a window title), which the canonical text leaves out (A-1).
     */
    private static List<int[]> spans(Canon c) {
        List<int[]> spans = new ArrayList<>();
        Matcher osc = OSC.matcher(c.original);
        while (osc.find()) {
            int from = osc.start("p");
            for (int[] inner : spans(new Canon(osc.group("p")))) spans.add(new int[] {from + inner[0], from + inner[1]});
        }
        Matcher t = TOKENS.matcher(c.text);
        while (t.find()) spans.add(new int[] {c.start(t.start()), c.end(t.end())});
        Shapes loaded = shapes;
        if (loaded != null) loaded.addSpans(c, spans);
        for (Pattern form : FIELD_FORMS) {
            Matcher f = form.matcher(c.text);
            while (f.find()) spans.add(new int[] {c.start(f.start("v")), c.end(f.end("v"))});
        }
        return spans;
    }

    /** text with each span (merged where they overlap) replaced by the mask. */
    private static String apply(String text, List<int[]> spans) {
        if (spans.isEmpty()) return text;
        Collections.sort(spans, new Comparator<int[]>() { public int compare(int[] a, int[] b) { return a[0] - b[0]; } });
        StringBuilder out = new StringBuilder(text.length());
        int at = 0;
        for (int i = 0; i < spans.size(); ) {
            int start = Math.max(at, spans.get(i)[0]), end = spans.get(i)[1];
            for (i++; i < spans.size() && spans.get(i)[0] <= end; i++) end = Math.max(end, spans.get(i)[1]);
            if (end <= start) continue;
            out.append(text, at, start).append(MASK);
            at = end;
        }
        return out.append(text, at, text.length()).toString();
    }

    private static boolean couldContinue(Pattern pattern, String text, int start) {
        Matcher m = pattern.matcher(text);
        m.region(start, text.length());
        m.useTransparentBounds(true); // the anchors look behind the start
        m.useAnchoringBounds(false);
        return m.lookingAt() ? m.end() == text.length() : m.hitEnd();
    }

    private static boolean fieldCouldContinue(String text, int start) { return couldContinue(ANY_FIELD, text, start); }

    /** A match that wanted more text: none at start, but more input could have made one. */
    private static boolean incomplete(Pattern pattern, String text, int start) {
        Matcher m = pattern.matcher(text);
        m.region(start, text.length());
        m.useTransparentBounds(true);
        m.useAnchoringBounds(false);
        return !m.lookingAt() && m.hitEnd();
    }

    /** Characters a credential value is made of when looking for its start (=, :, ? and & end it). */
    static boolean isValueChar(char c) { return c > 0x20 && c < 0x7f && "'\"&#;,}<>\\=:?`*".indexOf(c) < 0; }

    /** Characters that continue a value cut off at a line end or a forced release: the field value grammar. */
    static boolean isContinuation(char c) { return !Character.isWhitespace(c) && c != 0x1B && "'\"`&#;,}".indexOf(c) < 0; }

    /**
     * Where the credential that canonical text t ends in starts: the run of value characters before end, and before it
     * a field's name with its separator if there is one, however much whitespace lies between them.
     */
    static int credentialStart(String t, int end) {
        int run = end;
        while (run > 0 && isValueChar(t.charAt(run - 1))) run--;
        int k = run;
        while (k > 0 && Character.isWhitespace(t.charAt(k - 1))) k--;
        int from = Math.max(0, k - 256);
        Matcher prefix = FIELD_BEFORE.matcher(t.substring(from, run));
        return prefix.find() ? from + prefix.start() : run;
    }

    /**
     * Whether a field could start at start in canonical text t: a separator (= or :) or Bearer/Basic comes later, or the
     * text from start is a field name being written (at most 64 characters, without spaces).
     */
    private static boolean mayBeField(String t, String lower, int start, int lastSeparator) {
        if (lastSeparator >= start) return true;
        if (lower.indexOf("bearer", start) >= 0 || lower.indexOf("basic", start) >= 0) return true;
        if (t.length() - start > 64) return false;
        String word = lower.substring(start).replaceFirst("^[\\\\\"'`*]+", "").replaceFirst("[\\\\\"'`*\\s]+$", "");
        if (!word.matches("[a-z0-9_-]*")) return false;
        for (String name : new String[] {"access", "refresh", "secret", "password", "passwd", "token", "bearer", "basic"})
            if (name.startsWith(word)) return true;
        for (String suffix : new String[] {"token", "secret", "api_key", "apikey", "api-key", "password"})
            for (int i = 3; i <= suffix.length(); i++) if (word.endsWith(suffix.substring(0, i))) return true;
        return false;
    }

    /**
     * Where to cut held text (raw offset) so that what could still grow into a credential stays held: the earliest start,
     * within the last TAIL characters (or the start of a longer credential run ending there), of a token of at least 3
     * characters or a field that matches up to the end or could continue past it (Matcher.hitEnd). Escapes right before
     * that start, and an escape cut off at the end, stay held too.
     */
    static int safeCut(byte[] bytes) {
        String raw = new String(bytes, StandardCharsets.ISO_8859_1);
        Matcher partial = PARTIAL_ESCAPE.matcher(raw);
        int rawLimit = partial.find() ? partial.start() : raw.length();
        Canon c = new Canon(raw.substring(0, rawLimit));
        String t = c.text, lower = t.toLowerCase(Locale.ROOT);
        int lastSeparator = Math.max(t.lastIndexOf('='), t.lastIndexOf(':'));
        int cut = t.length();
        int run = credentialStart(t, t.length());
        if (run < t.length() - TAIL && could(t, lower, run, lastSeparator)) cut = run;
        else for (int start = Math.max(0, t.length() - TAIL); start < t.length(); start++)
            if (could(t, lower, start, lastSeparator)) { cut = start; break; }
        return cut == t.length() ? rawLimit : c.end(cut);
    }

    private static boolean could(String t, String lower, int start, int lastSeparator) {
        return (t.length() - start >= 3 && couldContinue(tokens(), t, start))
            || (mayBeField(t, lower, start, lastSeparator) && fieldCouldContinue(t, start));
    }

    /**
     * The original length of the field still waiting for its value that text ends in, or 0. Only the end of text is
     * looked at: the whitespace and escapes it ends in, however long, and 512 characters before them.
     */
    static int unfinishedFieldLength(String text) {
        int k = text.length();
        while (true) {
            while (k > 0 && Character.isWhitespace(text.charAt(k - 1))) k--;
            Matcher escape = TRAILING_ESCAPE.matcher(text.substring(Math.max(0, k - 64), k));
            if (k == 0 || !escape.find()) break;
            k = Math.max(0, k - 64) + escape.start();
        }
        int from = Math.max(0, k - 512);
        return unfinishedIn(text.substring(from));
    }

    /** An escape that text ends with. */
    private static final Pattern TRAILING_ESCAPE = Pattern.compile("(?:" + ESCAPES.pattern() + ")$");

    private static int unfinishedIn(String text) {
        Canon c = new Canon(text);
        int end = c.text.length();
        while (end > 0 && Character.isWhitespace(c.text.charAt(end - 1))) end--;
        Matcher m = UNFINISHED_FIELD.matcher(c.text);
        m.region(Math.max(0, end - 256), c.text.length());
        m.useTransparentBounds(true);
        return m.find() ? text.length() - c.end(m.start()) : 0;
    }

    /** The end of what may come between a field's name and its value in canonical text: whitespace, separators, quotes. */
    private static int awaitGapEnd(String t) {
        int i = 0;
        while (i < t.length() && (Character.isWhitespace(t.charAt(i)) || "=:'\"`*\\".indexOf(t.charAt(i)) >= 0)) i++;
        return i;
    }

    // ---------------------------------------------------------------------------------------
    // Preview.

    /**
     * The held, unfinished line as it may be shown: redacted, without any tail that could still grow into a credential.
     * Static, so the session can compute it outside the stream's lock from a copy. Only the last PREVIEW_WINDOW bytes are
     * used, and if that window starts inside a run of credential characters, the run is left out.
     */
    static byte[] previewOf(byte[] held, boolean tainted) {
        try {
            if (held.length == 0 || tainted) return new byte[0]; // the held text continues a masked credential
            int from = Math.max(0, held.length - PREVIEW_WINDOW);
            if (from > 0) while (from < held.length && isContinuation((char) (held[from] & 0xff))) from++;
            byte[] window = Arrays.copyOfRange(held, from, held.length);
            String text = new String(window, StandardCharsets.ISO_8859_1);
            return redact(text.substring(0, safeCut(window))).getBytes(StandardCharsets.ISO_8859_1);
        } catch (RuntimeException | StackOverflowError error) {
            return new byte[0];
        }
    }

    // ---------------------------------------------------------------------------------------
    // Stream.

    /**
     * A redacting stream; not thread-safe, the caller synchronizes. It counts the masks it adds, so the session can show
     * that output really went through it.
     */
    static final class Stream {
        private final ByteArrayOutputStream held = new ByteArrayOutputStream();
        /** 1 = inside a credential value that may go on, 2 = a field name came, its value has not, 3 = inside a PEM block. */
        private int taint;
        private int changes, redactions;
        /** The last line stored ended with CR; an LF right after it belongs to that line end. */
        private boolean crPending;

        /** Takes a chunk; returns the redacted complete lines that may be stored now. */
        byte[] feed(byte[] buffer, int length) {
            changes++;
            held.write(buffer, 0, length);
            byte[] all = held.toByteArray();
            try {
                int cut = all.length;
                while (cut > 0 && all[cut - 1] != '\n' && all[cut - 1] != '\r') cut--;
                if (cut > 0) cut -= unfinishedFieldLength(new String(all, 0, cut, StandardCharsets.ISO_8859_1));
                if (cut > 0) {
                    String text = new String(all, 0, cut, StandardCharsets.ISO_8859_1);
                    held.reset();
                    held.write(all, cut, all.length - cut);
                    return counted(text, lines(text, false));
                }
                return all.length > HOLD_LIMIT ? releaseForced(all) : new byte[0];
            } catch (RuntimeException | StackOverflowError error) {
                return withhold();
            }
        }

        /** The preview of the held line (see previewOf). */
        byte[] preview() { return previewOf(held.toByteArray(), taint != 0); }

        byte[] heldCopy() { return held.toByteArray(); }
        boolean tainted() { return taint != 0; }
        boolean holding() { return held.size() > 0; }

        /** Counts feeds, so the session can tell that the preview may have changed though nothing was stored. */
        int changes() { return changes; }

        /** How many masks this stream has added to the output (not counting any "<redacted>" the output already had). */
        int redactions() { return redactions; }

        /**
         * End of output: releases everything held. A tail held back because it could be a credential is masked (keeping
         * a field's name and the escapes before it), never stored raw (fail closed).
         */
        byte[] finish() {
            byte[] all = held.toByteArray();
            if (all.length == 0) return all;
            changes++; // the held text is gone: a cached preview of it is stale (A-4)
            held.reset();
            try {
                String raw = new String(all, StandardCharsets.ISO_8859_1);
                int safe = taint != 0 ? 0 : safeCut(all);
                String head = lines(raw.substring(0, safe), true);
                if (safe == raw.length()) return counted(raw, head);
                String tail = raw.substring(safe);
                Canon tc = new Canon(tail);
                if (tc.text.trim().isEmpty()) return counted(raw, head + tail); // only whitespace or a cut-off escape
                Matcher prefix = FIELD_PREFIX.matcher(tc.text);
                int keep = prefix.lookingAt() ? tc.end(prefix.end()) : tc.start(0);
                taint = 0;
                return counted(raw, head + tail.substring(0, keep) + MASK);
            } catch (RuntimeException | StackOverflowError error) {
                return withhold();
            }
        }

        /** Complete lines, each masked with its context; lines ending in an unfinished field are joined with the next. */
        private String lines(String text, boolean last) {
            StringBuilder out = new StringBuilder(), chunk = new StringBuilder();
            boolean waiting = false;
            int from = 0;
            // CRLF is one line end, also when the LF arrives in the next feed: it is not an empty line, which would end a
            // taint (PR #22 review round B, B-3).
            if (crPending && text.startsWith("\n")) { out.append('\n'); from = 1; }
            crPending = false;
            while (from < text.length()) {
                int end = from;
                while (end < text.length() && text.charAt(end) != '\n' && text.charAt(end) != '\r') end++;
                if (end < text.length()) end += text.charAt(end) == '\r' && end + 1 < text.length() && text.charAt(end + 1) == '\n' ? 2 : 1;
                if (end == text.length() && text.charAt(end - 1) == '\r') crPending = true;
                String piece = text.substring(from, end);
                chunk.append(piece);
                from = end;
                // A field still waiting for its value stays waiting through blank lines (no need to look again).
                if (from < text.length() && (waiting && new Canon(piece).text.trim().isEmpty() || unfinishedFieldLength(piece.length() == chunk.length()
                        ? piece : chunk.substring(Math.max(0, chunk.length() - piece.length() - 1024))) > 0)) {
                    waiting = true;
                    continue;
                }
                out.append(line(chunk.toString(), last && from == text.length()));
                chunk.setLength(0);
                waiting = false;
            }
            if (chunk.length() > 0) out.append(line(chunk.toString(), last));
            return out.toString();
        }

        /**
         * One line (or several joined): its tokens and field values masked; while tainted, the rest of a credential cut
         * at the previous line end masked too; and a credential that may go on past the line end (a token of at least 8
         * characters, or a field whose name and separator are complete, reaching the end) masked and the next line
         * tainted. All of it found on the canonical form and masked in the original. last: nothing follows.
         */
        private String line(String line, boolean last) {
            int contentEnd = line.length();
            while (contentEnd > 0 && (line.charAt(contentEnd - 1) == '\n' || line.charAt(contentEnd - 1) == '\r')) contentEnd--;
            String content = line.substring(0, contentEnd), terminator = line.substring(contentEnd);
            Canon c = new Canon(content);
            String t = c.text;
            List<int[]> spans = spans(c);
            int carried = taint, next = 0;
            if (carried == 3) { // a PEM block: every line is masked, up to and including its END line
                if (!content.isEmpty()) spans.add(new int[] {0, content.length()});
                taint = t.contains("-----END") || last ? 0 : 3;
                return apply(content, spans) + terminator;
            }
            if (PEM_BEGIN.matcher(t).find()) {
                taint = last ? 0 : 3;
                return apply(content, spans) + terminator;
            }
            if (carried != 0) {
                int start = carried == 2 ? awaitGapEnd(t) : 0, end = start;
                while (end < t.length() && isContinuation(t.charAt(end))) end++;
                if (end > start) spans.add(new int[] {c.start(start), c.end(end)});
                // A blank line ends a cut-off value; a field still waiting for its value keeps waiting through it.
                if (end == t.length() && !last) next = end > start ? 1 : carried == 2 ? 2 : 0;
            }
            if (next == 0 && !t.isEmpty()) {
                // Only an incomplete credential at the line end (a JWT before its signature, a token or value still too
                // short to match): a complete one was masked whole, and tainting the next line would mask its first word
                // in ordinary output (on the tablet: the record ids of consecutive fixture lines). A complete token that
                // a terminal hard-wraps (pty mode only) is a known hole (backlog §12).
                int start = credentialStart(t, t.length());
                String rest = t.substring(start);
                Matcher prefix = FIELD_PREFIX.matcher(rest);
                boolean field = prefix.lookingAt() && incomplete(ANY_FIELD, t, start);
                boolean token = rest.length() >= 8 && incomplete(tokens(), t, start);
                if (start < t.length() && (field || token)) {
                    int from = field ? start + prefix.end() : start;
                    if (from < t.length()) spans.add(new int[] {c.start(from), c.end(t.length())});
                    if (!last) next = from < t.length() ? 1 : 2;
                }
            }
            taint = next;
            return apply(content, spans) + terminator;
        }

        /**
         * A line longer than HOLD_LIMIT: stores it all. If it ends in a field still waiting for its value, the stream
         * waits for the value; otherwise a run of value characters at its end is masked (a credential may be cut there)
         * and the rest of it in the next bytes too.
         */
        private byte[] releaseForced(byte[] all) {
            held.reset();
            String raw = new String(all, StandardCharsets.ISO_8859_1);
            String out = lines(raw, false);
            if (unfinishedFieldLength(raw) > 0) {
                taint = 2;
                return counted(raw, out);
            }
            if (taint == 0) {
                Canon c = new Canon(raw);
                int run = c.text.length();
                while (run > 0 && isContinuation(c.text.charAt(run - 1))) run--;
                if (run < c.text.length()) {
                    out = lines(raw.substring(0, c.end(run)), false) + MASK;
                    taint = 1;
                }
            }
            return counted(raw, out);
        }

        private byte[] withhold() {
            held.reset();
            taint = 0;
            return (WITHHELD + "\n").getBytes(StandardCharsets.ISO_8859_1);
        }

        private byte[] counted(String in, String out) {
            redactions += Math.max(0, occurrences(out, MASK) - occurrences(in, MASK));
            return out.getBytes(StandardCharsets.ISO_8859_1);
        }
    }

    private static int occurrences(String text, String part) {
        int count = 0;
        for (int i = text.indexOf(part); i >= 0; i = text.indexOf(part, i + part.length())) count++;
        return count;
    }
}
