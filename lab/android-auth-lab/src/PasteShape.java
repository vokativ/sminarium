package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The shape of a pasted sign-in text, never its value (owner, 12 November 2026, item 3): the review's debug log records what kind
 * of thing was pasted so a refused or failed paste can be understood afterwards, as on the Pi retest of that day, where a refused paste left no
 * trace. An address gives its kind, scheme, host:port, path and the NAMES of its query keys; anything else is a code; both give the length.
 * Only fixed words pass as they are (the callbacks' path parts and OAuth's query key names, {@link #WORDS} and {@link #KEYS}); every other
 * path part or key, however short, is written as its length, so no value of a code, a state or a token can come through. Plain Java (tests/LoginRulesCheck.java). {@link #log} writes one PbaDebug line on
 * the phone, gated like the review's other debug lines (the system property debug.pba.debuglog, or on the workstation pba.debuglog /
 * PBA_DEBUGLOG). The phone writes it from PhoneActivity.pasteOnce, the device from LoginFlows.input.
 */
final class PasteShape {
    private PasteShape() { }

    private static final Pattern ADDRESS = Pattern.compile("([A-Za-z][A-Za-z0-9+.-]{0,15})://([^/?#\\s]*)([^?#\\s]*)(?:\\?([^#\\s]*))?.*", Pattern.DOTALL);
    private static final Pattern HOST = Pattern.compile("[A-Za-z0-9.\\[\\]:-]{1,64}");
    /**
     * The only path parts and query key names written as they are: the fixed words of the sign-in callbacks (OAuth's own names). Anything else,
     * however short, is written as its length (PR #123 fix-check review, P0: a short secret in a path or a bare query part came through).
     */
    private static final java.util.Set<String> WORDS = new java.util.HashSet<>(java.util.Arrays.asList(
        "auth", "callback", "oauth", "oauth2", "oauth-callback", "authorize", "token", "login", "signin", "sign-in", "success", "cb", "api", "accounts", "v1", "v2", "codex"));
    private static final java.util.Set<String> KEYS = new java.util.HashSet<>(java.util.Arrays.asList(
        "code", "state", "scope", "error", "error_description", "error_uri", "session_state", "iss", "authuser", "hd", "prompt", "nonce",
        "client_id", "redirect_uri", "response_type", "code_challenge", "code_challenge_method", "id_token", "access_token", "token_type", "expires_in"));
    private static final int MAX_KEYS = 16, MAX_SEGMENTS = 8;

    /** "kind=address scheme=… host=… path=… keys=a,b len=N" or "kind=code len=N"; null text is an empty code. */
    static String describe(String text) {
        String value = text == null ? "" : text;
        Matcher match = ADDRESS.matcher(value);
        if (!match.matches()) return "kind=code len=" + value.length();
        String authority = match.group(2);
        int at = authority.lastIndexOf('@'); // user and password are never shown, not even their presence's content
        String host = at < 0 ? authority : authority.substring(at + 1);
        StringBuilder out = new StringBuilder("kind=address scheme=").append(match.group(1).toLowerCase(java.util.Locale.ROOT));
        out.append(" host=").append(HOST.matcher(host).matches() ? host : "?").append(at < 0 ? "" : " userinfo=yes");
        out.append(" path=").append(path(match.group(3)));
        out.append(" keys=").append(keys(match.group(4)));
        return out.append(" len=").append(value.length()).toString();
    }

    private static String path(String path) {
        if (path.isEmpty()) return "-";
        StringBuilder out = new StringBuilder();
        String[] segments = path.split("/", -1);
        for (int i = 1; i < segments.length && i <= MAX_SEGMENTS; i++) {
            String segment = segments[i];
            out.append('/').append(segment.isEmpty() || WORDS.contains(segment.toLowerCase(java.util.Locale.ROOT)) ? segment.toLowerCase(java.util.Locale.ROOT) : "<" + segment.length() + ">");
        }
        if (segments.length - 1 > MAX_SEGMENTS) out.append("/…");
        return out.toString();
    }

    private static String keys(String query) {
        if (query == null || query.isEmpty()) return "-";
        List<String> names = new ArrayList<>();
        for (String pair : query.split("&")) {
            if (pair.isEmpty()) continue;
            int equals = pair.indexOf('=');
            String name = equals < 0 ? "" : pair.substring(0, equals); // a part with no '=' is a value: only its length
            names.add(KEYS.contains(name) ? name : "<" + (equals < 0 ? pair.length() : name.length()) + ">");
            if (names.size() == MAX_KEYS) { names.add("…"); break; }
        }
        return names.isEmpty() ? "-" : String.join(",", names);
    }

    // --- the phone's debug line ----------------------------------------------------------------------------------------

    private static volatile long checkedAt = Long.MIN_VALUE;
    private static volatile boolean enabled;

    static boolean on() {
        long now = System.nanoTime();
        if (checkedAt != Long.MIN_VALUE && now - checkedAt < 1_000_000_000L) return enabled;
        boolean value = "1".equals(System.getProperty("pba.debuglog")) || "1".equals(System.getenv("PBA_DEBUGLOG"));
        if (!value) {
            try { // android.os.SystemProperties is not public API: reflection, and false wherever it is missing
                value = "1".equals(Class.forName("android.os.SystemProperties").getMethod("get", String.class, String.class).invoke(null, "debug.pba.debuglog", ""));
            } catch (ReflectiveOperationException | RuntimeException | LinkageError unavailable) {
                value = false;
            }
        }
        enabled = value;
        checkedAt = now;
        return value;
    }

    /** One line, "paste <where> <outcome> <shape>", when the review's debug log is on. {@code where} and {@code outcome} are fixed words of the caller. */
    static void log(String where, String outcome, String text) {
        if (!on()) return;
        String line = "paste " + where + " " + outcome + " " + describe(text);
        try {
            Class.forName("android.util.Log").getMethod("i", String.class, String.class).invoke(null, "PbaDebug", line);
        } catch (ReflectiveOperationException | RuntimeException | LinkageError none) {
            System.err.println("PbaDebug " + String.format(java.util.Locale.ROOT, "%.3f", System.currentTimeMillis() / 1000.0) + " " + line);
        }
    }
}
