package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Reads values out of what {@link Json#parse} makes (Map, List, String, Double, Boolean, null) without casts that can fail: a missing or
 * wrongly typed field gives the default, never an exception. An agent's frames are data from another program, so every field is optional.
 */
final class AcpValues {
    private AcpValues() { }

    @SuppressWarnings("unchecked")
    static Map<String, Object> map(Object value) { return value instanceof Map ? (Map<String, Object>) value : Collections.<String, Object>emptyMap(); }

    static Map<String, Object> map(Map<String, Object> from, String key) { return from == null ? Collections.<String, Object>emptyMap() : map(from.get(key)); }

    static boolean isMap(Object value) { return value instanceof Map; }

    @SuppressWarnings("unchecked")
    static List<Object> list(Object value) { return value instanceof List ? (List<Object>) value : Collections.emptyList(); }

    static List<Object> list(Map<String, Object> from, String key) { return from == null ? Collections.emptyList() : list(from.get(key)); }

    /** The maps among a list's items, in order. */
    static List<Map<String, Object>> maps(Object value) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Object item : list(value)) if (item instanceof Map) out.add(map(item));
        return out;
    }

    static String str(Object value, String otherwise) { return value instanceof String ? (String) value : otherwise; }

    static String str(Map<String, Object> from, String key) { return from == null ? "" : str(from.get(key), ""); }

    static String strOrNull(Map<String, Object> from, String key) { return from == null ? null : str(from.get(key), null); }

    static long lng(Object value, long otherwise) { return value instanceof Number ? ((Number) value).longValue() : otherwise; }

    static long lng(Map<String, Object> from, String key, long otherwise) { return from == null ? otherwise : lng(from.get(key), otherwise); }

    static double dbl(Map<String, Object> from, String key, double otherwise) {
        return from != null && from.get(key) instanceof Number ? ((Number) from.get(key)).doubleValue() : otherwise;
    }

    static boolean bool(Map<String, Object> from, String key, boolean otherwise) {
        return from != null && from.get(key) instanceof Boolean ? (Boolean) from.get(key) : otherwise;
    }

    static boolean has(Map<String, Object> from, String key) { return from != null && from.get(key) != null; }

    /** A new map from key, value, key, value ... */
    static Map<String, Object> object(Object... pairs) {
        Map<String, Object> out = new LinkedHashMap<>();
        for (int i = 0; i + 1 < pairs.length; i += 2) out.put((String) pairs[i], pairs[i + 1]);
        return out;
    }

    /** The text of a content block ({"type":"text","text":...}); other kinds give a short placeholder name in square brackets, empty for none. */
    static String blockText(Object block) {
        Map<String, Object> b = map(block);
        String type = str(b, "type");
        switch (type) {
            case "text": return str(b, "text");
            case "image": return "[image]";
            case "audio": return "[audio]";
            case "resource_link": return "[" + (str(b, "name").isEmpty() ? str(b, "uri") : str(b, "name")) + "]";
            case "resource": {
                Map<String, Object> r = map(b, "resource");
                return r.containsKey("text") ? str(r, "text") : "[" + str(r, "uri") + "]";
            }
            default: return "";
        }
    }

    /**
     * What the composer holds after a message was sent: empty if it still holds just what was sent, otherwise what the user has typed
     * meanwhile (a draft for the next message is never erased by an earlier message's success).
     */
    static String draftAfterSend(String current, String submitted) { return current.trim().equals(submitted) ? "" : current; }
}
