package com.vokativ.phoneagent.authlab;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Strict JSON (RFC 8259): objects become LinkedHashMap, arrays ArrayList, numbers Double, null null. Anything else,
 * trailing text or nesting deeper than 64 is IllegalArgumentException. An empty text reads as {}.
 */
final class Json {
    private final String text;
    private int at;

    /** Already-valid JSON text, written as it is (keeps integers integers). */
    static final class Raw {
        final String text;

        Raw(String text) { this.text = text; }
    }

    private Json(String text) { this.text = text; }

    static Object parse(String text) {
        if (text.trim().isEmpty()) return new LinkedHashMap<String, Object>();
        Json json = new Json(text);
        Object value = json.value(0);
        json.space();
        if (json.at != text.length()) throw json.fail();
        return value;
    }

    private IllegalArgumentException fail() { return new IllegalArgumentException("the body is not JSON (at character " + at + ")"); }

    private void space() { while (at < text.length() && " \t\r\n".indexOf(text.charAt(at)) >= 0) at++; }

    private char next() {
        if (at >= text.length()) throw fail();
        return text.charAt(at++);
    }

    private Object value(int depth) {
        if (depth > 64) throw fail();
        space();
        if (at >= text.length()) throw fail();
        char c = text.charAt(at);
        if (c == '{') {
            at++;
            Map<String, Object> object = new LinkedHashMap<>();
            space();
            if (at < text.length() && text.charAt(at) == '}') { at++; return object; }
            do {
                space();
                if (next() != '"') throw fail();
                String key = string();
                space();
                if (next() != ':') throw fail();
                object.put(key, value(depth + 1));
                space();
            } while (consume(','));
            if (next() != '}') throw fail();
            return object;
        }
        if (c == '[') {
            at++;
            List<Object> array = new ArrayList<>();
            space();
            if (at < text.length() && text.charAt(at) == ']') { at++; return array; }
            do array.add(value(depth + 1)); while (consumeAfterSpace(','));
            if (next() != ']') throw fail();
            return array;
        }
        if (c == '"') { at++; return string(); }
        if (text.startsWith("true", at)) { at += 4; return Boolean.TRUE; }
        if (text.startsWith("false", at)) { at += 5; return Boolean.FALSE; }
        if (text.startsWith("null", at)) { at += 4; return null; }
        Matcher number = NUMBER.matcher(text).region(at, text.length());
        if (!number.lookingAt()) throw fail();
        at = number.end();
        return Double.parseDouble(number.group());
    }

    private static final Pattern NUMBER = Pattern.compile("-?(0|[1-9][0-9]*)(\\.[0-9]+)?([eE][+-]?[0-9]+)?");

    private boolean consume(char c) {
        if (at < text.length() && text.charAt(at) == c) { at++; return true; }
        return false;
    }

    private boolean consumeAfterSpace(char c) { space(); return consume(c); }

    private String string() {
        StringBuilder out = new StringBuilder();
        while (true) {
            char c = next();
            if (c == '"') return out.toString();
            if (c < 0x20) throw fail();
            if (c != '\\') { out.append(c); continue; }
            char e = next();
            switch (e) {
                case '"': case '\\': case '/': out.append(e); break;
                case 'b': out.append('\b'); break;
                case 'f': out.append('\f'); break;
                case 'n': out.append('\n'); break;
                case 'r': out.append('\r'); break;
                case 't': out.append('\t'); break;
                case 'u':
                    if (at + 4 > text.length() || !text.substring(at, at + 4).matches("[0-9A-Fa-f]{4}")) throw fail();
                    out.append((char) Integer.parseInt(text.substring(at, at + 4), 16));
                    at += 4;
                    break;
                default: throw fail();
            }
        }
    }

    static String write(Object value) {
        StringBuilder out = new StringBuilder();
        write(out, value);
        return out.toString();
    }

    private static void write(StringBuilder out, Object value) {
        if (value == null) out.append("null");
        else if (value instanceof Boolean || value instanceof Integer || value instanceof Long) out.append(value);
        else if (value instanceof Raw) out.append(((Raw) value).text);
        else if (value instanceof Double) {
            double d = (Double) value;
            out.append(Double.isNaN(d) || Double.isInfinite(d) ? "null" : BigDecimal.valueOf(d).toPlainString());
        } else if (value instanceof Map) {
            out.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) out.append(',');
                first = false;
                writeString(out, String.valueOf(entry.getKey()));
                out.append(':');
                write(out, entry.getValue());
            }
            out.append('}');
        } else if (value instanceof Collection) {
            out.append('[');
            boolean first = true;
            for (Object item : (Collection<?>) value) {
                if (!first) out.append(',');
                first = false;
                write(out, item);
            }
            out.append(']');
        } else writeString(out, value.toString());
    }

    private static void writeString(StringBuilder out, String value) {
        out.append('"');
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c < 0x20) out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
            else out.append(c);
        }
        out.append('"');
    }
}
