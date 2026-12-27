package com.vokativ.phoneagent.authlab;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * JSON for ACP frames. Json.java (the job API's) turns every number into a Double, which would write an ACP integer such as
 * protocolVersion 1 back as 1.0 and break strict clients; a frame must leave the broker as the adapter wrote it, so numbers keep
 * their source text here (Num). Strict RFC 8259, objects are LinkedHashMap (field order kept), arrays ArrayList, null is null.
 * Nesting deeper than 200, trailing text, unescaped control characters and a bad escape are IllegalArgumentException.
 */
final class AcpJson {
    private static final int MAX_DEPTH = 200;

    /** A JSON number that remembers how it was written. */
    static final class Num extends Number {
        final String text;

        Num(String text) { this.text = text; }

        boolean isInteger() { return text.indexOf('.') < 0 && text.indexOf('e') < 0 && text.indexOf('E') < 0; }
        @Override public int intValue() { return (int) longValue(); }
        @Override public long longValue() { return isInteger() ? new BigDecimal(text).longValue() : (long) doubleValue(); }
        @Override public float floatValue() { return (float) doubleValue(); }
        @Override public double doubleValue() { return Double.parseDouble(text); }
        @Override public String toString() { return text; }
        @Override public boolean equals(Object other) { return other instanceof Num && ((Num) other).text.equals(text); }
        @Override public int hashCode() { return text.hashCode(); }
    }

    /** JSON text that is written as it is (a line of the log inside a page). */
    static final class Raw {
        final String text;

        Raw(String text) { this.text = text; }
    }

    static Num num(long value) { return new Num(Long.toString(value)); }

    static Num num(double value) {
        if (value == Math.rint(value) && Math.abs(value) < 1e15) return new Num(Long.toString((long) value));
        return new Num(BigDecimal.valueOf(value).toPlainString());
    }

    // --- reading -------------------------------------------------------------------------------------------------

    private final String text;
    private int at;

    private AcpJson(String text) { this.text = text; }

    static Object parse(String text) {
        AcpJson json = new AcpJson(text);
        json.space();
        Object value = json.value(0);
        json.space();
        if (json.at != text.length()) throw json.fail("trailing text");
        return value;
    }

    private IllegalArgumentException fail(String what) { return new IllegalArgumentException("not JSON: " + what + " at character " + at); }

    private void space() { while (at < text.length() && " \t\r\n".indexOf(text.charAt(at)) >= 0) at++; }

    private Object value(int depth) {
        if (depth > MAX_DEPTH) throw fail("nested too deep");
        if (at >= text.length()) throw fail("unexpected end");
        char c = text.charAt(at);
        if (c == '{') {
            at++;
            Map<String, Object> object = new LinkedHashMap<String, Object>();
            space();
            if (at < text.length() && text.charAt(at) == '}') { at++; return object; }
            while (true) {
                space();
                if (at >= text.length() || text.charAt(at) != '"') throw fail("expected a name");
                String name = string();
                space();
                if (at >= text.length() || text.charAt(at++) != ':') throw fail("expected ':'");
                space();
                object.put(name, value(depth + 1));
                space();
                if (at >= text.length()) throw fail("unexpected end");
                char next = text.charAt(at++);
                if (next == '}') return object;
                if (next != ',') throw fail("expected ',' or '}'");
            }
        }
        if (c == '[') {
            at++;
            List<Object> array = new ArrayList<Object>();
            space();
            if (at < text.length() && text.charAt(at) == ']') { at++; return array; }
            while (true) {
                space();
                array.add(value(depth + 1));
                space();
                if (at >= text.length()) throw fail("unexpected end");
                char next = text.charAt(at++);
                if (next == ']') return array;
                if (next != ',') throw fail("expected ',' or ']'");
            }
        }
        if (c == '"') return string();
        if (text.startsWith("true", at)) { at += 4; return Boolean.TRUE; }
        if (text.startsWith("false", at)) { at += 5; return Boolean.FALSE; }
        if (text.startsWith("null", at)) { at += 4; return null; }
        return number();
    }

    private Num number() {
        int start = at;
        if (at < text.length() && text.charAt(at) == '-') at++;
        int digits = at;
        if (at < text.length() && text.charAt(at) == '0') at++;
        else while (at < text.length() && Character.isDigit(text.charAt(at)) && text.charAt(at) < 128) at++;
        if (at == digits) throw fail("expected a value");
        if (at < text.length() && text.charAt(at) == '.') {
            at++;
            int fraction = at;
            while (at < text.length() && text.charAt(at) >= '0' && text.charAt(at) <= '9') at++;
            if (at == fraction) throw fail("bad number");
        }
        if (at < text.length() && (text.charAt(at) == 'e' || text.charAt(at) == 'E')) {
            at++;
            if (at < text.length() && (text.charAt(at) == '+' || text.charAt(at) == '-')) at++;
            int exponent = at;
            while (at < text.length() && text.charAt(at) >= '0' && text.charAt(at) <= '9') at++;
            if (at == exponent) throw fail("bad number");
        }
        return new Num(text.substring(start, at));
    }

    private String string() {
        at++; // the opening quote
        StringBuilder out = null;
        int run = at;
        while (true) {
            if (at >= text.length()) throw fail("unterminated string");
            char c = text.charAt(at);
            if (c == '"') {
                String piece = text.substring(run, at++);
                return out == null ? piece : out.append(piece).toString();
            }
            if (c < 0x20) throw fail("control character in a string");
            if (c != '\\') { at++; continue; }
            if (out == null) out = new StringBuilder();
            out.append(text, run, at);
            at++;
            if (at >= text.length()) throw fail("bad escape");
            char e = text.charAt(at++);
            switch (e) {
                case '"': out.append('"'); break;
                case '\\': out.append('\\'); break;
                case '/': out.append('/'); break;
                case 'b': out.append('\b'); break;
                case 'f': out.append('\f'); break;
                case 'n': out.append('\n'); break;
                case 'r': out.append('\r'); break;
                case 't': out.append('\t'); break;
                case 'u':
                    if (at + 4 > text.length()) throw fail("bad escape");
                    int code = 0;
                    for (int i = 0; i < 4; i++) {
                        int digit = Character.digit(text.charAt(at + i), 16);
                        if (digit < 0) throw fail("bad escape");
                        code = code * 16 + digit;
                    }
                    at += 4;
                    out.append((char) code);
                    break;
                default: throw fail("bad escape");
            }
            run = at;
        }
    }

    // --- writing -------------------------------------------------------------------------------------------------

    static String write(Object value) {
        StringBuilder out = new StringBuilder();
        write(out, value);
        return out.toString();
    }

    static void write(StringBuilder out, Object value) {
        if (value == null) out.append("null");
        else if (value instanceof String) writeString(out, (String) value);
        else if (value instanceof Boolean) out.append(value);
        else if (value instanceof Num) out.append(((Num) value).text);
        else if (value instanceof Raw) out.append(((Raw) value).text);
        else if (value instanceof Double || value instanceof Float) {
            double d = ((Number) value).doubleValue();
            out.append(Double.isNaN(d) || Double.isInfinite(d) ? "null" : num(d).text);
        } else if (value instanceof Number) out.append(value);
        else if (value instanceof Map) {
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
            else if (c < 0x20 || c == 0x2028 || c == 0x2029) out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
            else if (Character.isHighSurrogate(c) && i + 1 < value.length() && Character.isLowSurrogate(value.charAt(i + 1))) {
                out.append(c).append(value.charAt(++i));
            } else if (Character.isSurrogate(c)) out.append(String.format(Locale.ROOT, "\\u%04x", (int) c)); // a lone surrogate is not UTF-8
            else out.append(c);
        }
        out.append('"');
    }

    // --- access helpers --------------------------------------------------------------------------------------------

    @SuppressWarnings("unchecked")
    static Map<String, Object> map(Object value) { return value instanceof Map ? (Map<String, Object>) value : null; }

    @SuppressWarnings("unchecked")
    static List<Object> list(Object value) { return value instanceof List ? (List<Object>) value : null; }

    static String str(Object value) { return value instanceof String ? (String) value : null; }

    static String str(Map<String, Object> map, String key) { return map == null ? null : str(map.get(key)); }

    static Map<String, Object> map(Map<String, Object> map, String key) { return map == null ? null : map(map.get(key)); }

    static boolean isTrue(Object value) { return Boolean.TRUE.equals(value); }

    /** A whole number in value, or null. */
    static Long integer(Object value) {
        if (value instanceof Num && ((Num) value).isInteger()) {
            try { return new BigDecimal(((Num) value).text).longValueExact(); } catch (ArithmeticException tooBig) { return null; }
        }
        if (value instanceof Integer || value instanceof Long) return ((Number) value).longValue();
        return null;
    }

    static Map<String, Object> object(Object... pairs) {
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        for (int i = 0; i + 1 < pairs.length; i += 2) out.put((String) pairs[i], pairs[i + 1]);
        return out;
    }

    /** A deep copy made only of the types parse() makes (so a copy can be changed without touching the original). */
    static Object copy(Object value) {
        if (value instanceof Map) {
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) out.put(String.valueOf(entry.getKey()), copy(entry.getValue()));
            return out;
        }
        if (value instanceof List) {
            List<Object> out = new ArrayList<Object>();
            for (Object item : (List<?>) value) out.add(copy(item));
            return out;
        }
        return value;
    }

    static int utf8Length(String text) {
        int bytes = 0;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c < 0x80) bytes++;
            else if (c < 0x800) bytes += 2;
            else if (Character.isHighSurrogate(c) && i + 1 < text.length() && Character.isLowSurrogate(text.charAt(i + 1))) { bytes += 4; i++; }
            else bytes += 3;
        }
        return bytes;
    }

    static byte[] bytes(String text) { return text.getBytes(StandardCharsets.UTF_8); }
}
