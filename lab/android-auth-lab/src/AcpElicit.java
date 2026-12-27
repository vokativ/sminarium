package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * An elicitation request (ACP {@code elicitation/create}) as a short form, or as a link to open. Form mode: the message, and one field for each
 * property of its JSON schema when every property is one this app can ask for: a string (free text, or one of a list of choices), a number, an
 * integer or a yes/no. Anything else (a nested object, an array, a {@code $ref}) makes {@link #supported} false and the card says plainly that the
 * question has to be answered somewhere else. The user's answer is checked here, against the schema, before it is sent. URL mode: the message, a
 * link and the id the agent will name when it is done ({@link #link}); the link is supported only when it is an https address with a host, no user
 * name and password, no redacted part and at most {@link #MAX_URL} characters. The card never opens it by itself: the user taps, and an accepted
 * answer carries no content, it only says the user opened the link.
 */
final class AcpElicit {
    enum Type { TEXT, NUMBER, INTEGER, YES_NO, CHOICE, MULTI }

    static final class Field {
        final String name, title, description;
        final Type type;
        final boolean required;
        final List<String> values, labels; // CHOICE: the value sent and what is shown
        final Object defaultValue;
        final Double minimum, maximum;
        final Long minLength, maxLength;

        Field(String name, String title, String description, Type type, boolean required, List<String> values, List<String> labels, Object defaultValue, Double minimum, Double maximum,
              Long minLength, Long maxLength) {
            this.name = name; this.title = title; this.description = description; this.type = type; this.required = required; this.values = values; this.labels = labels;
            this.defaultValue = defaultValue; this.minimum = minimum; this.maximum = maximum; this.minLength = minLength; this.maxLength = maxLength;
        }
    }

    /** The user's input does not fit the schema: which field, and which rule. */
    static final class Invalid extends Exception {
        private static final long serialVersionUID = 1L;
        final String field, rule;

        Invalid(String field, String rule) { super(field + ": " + rule); this.field = field; this.rule = rule; }
    }

    static final String REQUIRED = "required", NOT_A_NUMBER = "number", NOT_A_WHOLE_NUMBER = "integer", TOO_SMALL = "min", TOO_BIG = "max", TOO_SHORT = "minLength",
        TOO_LONG = "maxLength", NOT_A_CHOICE = "choice", TOO_FEW = "minItems", TOO_MANY = "maxItems";

    final String message;
    final List<Field> fields;
    final boolean supported;
    /** Why it is not supported: a short code for the card ("mode", "schema", "type:<name>", "url:<what>"); empty when supported. */
    final String why;
    /** True for a URL-mode request (supported or not); the fields below are set then. */
    final boolean link;
    /** The address as the agent sent it ("" if it sent none), the host to show in bold ("" unless supported), the agent's opaque id of the request, and whether the host is punycode (an "xn--" label). */
    final String url, host, elicitationId;
    final boolean punycode;

    private AcpElicit(String message, List<Field> fields, boolean supported, String why) { this(message, fields, supported, why, false, "", "", "", false); }

    private AcpElicit(String message, List<Field> fields, boolean supported, String why, boolean link, String url, String host, String elicitationId, boolean punycode) {
        this.message = message; this.fields = fields; this.supported = supported; this.why = why;
        this.link = link; this.url = url; this.host = host; this.elicitationId = elicitationId; this.punycode = punycode;
    }

    static final int MAX_URL = 2048;
    static final String REDACTED = "<redacted>";

    static AcpElicit parse(Map<String, Object> params) {
        String message = AcpValues.str(params, "message");
        String mode = AcpValues.str(params, "mode");
        if ("url".equals(mode)) return link(message, AcpValues.str(params, "url"), AcpValues.str(params, "elicitationId"));
        if (!mode.isEmpty() && !"form".equals(mode)) return new AcpElicit(message, new ArrayList<Field>(), false, "mode");
        Map<String, Object> schema = AcpValues.map(params, "requestedSchema");
        if (schema.isEmpty() || !"object".equals(AcpValues.str(schema, "type"))) return new AcpElicit(message, new ArrayList<Field>(), false, "schema");
        List<String> required = new ArrayList<>();
        for (Object name : AcpValues.list(schema, "required")) if (name instanceof String) required.add((String) name);
        List<Field> fields = new ArrayList<>();
        for (Map.Entry<String, Object> entry : AcpValues.map(schema, "properties").entrySet()) {
            Map<String, Object> property = AcpValues.map(entry.getValue());
            Field field = field(entry.getKey(), property, required.contains(entry.getKey()));
            if (field == null) return new AcpElicit(message, new ArrayList<Field>(), false, "type:" + AcpValues.str(property, "type"));
            fields.add(field);
        }
        if (fields.isEmpty()) return new AcpElicit(message, fields, true, ""); // only a message to confirm: accept, decline
        return new AcpElicit(message, fields, true, "");
    }

    /** A URL-mode request: supported only for an https address the user could safely be sent to; the reason is a code, "url:<what>". */
    private static AcpElicit link(String message, String url, String elicitationId) {
        List<Field> none = new ArrayList<Field>();
        if (url.isEmpty() || elicitationId.isEmpty()) return new AcpElicit(message, none, false, "url:missing", true, url, "", elicitationId, false);
        if (url.length() > MAX_URL) return new AcpElicit(message, none, false, "url:length", true, "", "", elicitationId, false);
        if (url.contains(REDACTED)) return new AcpElicit(message, none, false, "url:redacted", true, "", "", elicitationId, false);
        if (!url.startsWith("https://")) return new AcpElicit(message, none, false, "url:scheme", true, url, "", elicitationId, false);
        java.net.URI uri;
        try {
            uri = new java.net.URI(url);
        } catch (java.net.URISyntaxException bad) {
            return new AcpElicit(message, none, false, "url:invalid", true, url, "", elicitationId, false);
        }
        String authority = uri.getRawAuthority();
        if (authority != null && authority.indexOf('@') >= 0) return new AcpElicit(message, none, false, "url:userinfo", true, url, "", elicitationId, false);
        String host = uri.getHost();
        if (host == null || host.isEmpty()) return new AcpElicit(message, none, false, "url:host", true, url, "", elicitationId, false);
        boolean punycode = false;
        for (String label : host.toLowerCase(java.util.Locale.ROOT).split("\\.")) if (label.startsWith("xn--")) punycode = true;
        return new AcpElicit(message, none, true, "", true, url, host, elicitationId, punycode);
    }

    private static Field field(String name, Map<String, Object> property, boolean required) {
        String title = AcpValues.str(property, "title").isEmpty() ? name : AcpValues.str(property, "title");
        String description = AcpValues.str(property, "description");
        Object defaultValue = property.get("default");
        String type = AcpValues.str(property, "type");
        List<String> values = new ArrayList<>(), labels = new ArrayList<>();
        // A choice: "enum" (with "enumNames" for the labels) or "oneOf"/"anyOf" of {const, title}.
        for (Object value : AcpValues.list(property, "enum")) if (value instanceof String) values.add((String) value);
        List<Object> names = AcpValues.list(property, "enumNames");
        for (int i = 0; i < values.size(); i++) labels.add(i < names.size() && names.get(i) instanceof String ? (String) names.get(i) : values.get(i));
        if (values.isEmpty()) {
            for (String key : new String[] {"oneOf", "anyOf"}) {
                for (Map<String, Object> option : AcpValues.maps(property.get(key))) {
                    String constant = AcpValues.str(option, "const");
                    if (constant.isEmpty()) continue;
                    values.add(constant);
                    labels.add(AcpValues.str(option, "title").isEmpty() ? constant : AcpValues.str(option, "title"));
                }
                if (!values.isEmpty()) break;
            }
        }
        Double minimum = property.get("minimum") instanceof Number ? ((Number) property.get("minimum")).doubleValue() : null;
        Double maximum = property.get("maximum") instanceof Number ? ((Number) property.get("maximum")).doubleValue() : null;
        Long minLength = property.get("minLength") instanceof Number ? ((Number) property.get("minLength")).longValue() : null;
        Long maxLength = property.get("maxLength") instanceof Number ? ((Number) property.get("maxLength")).longValue() : null;
        if ("array".equals(type)) { // several of a list: items is a string enum, or anyOf/oneOf of {const, title}
            Map<String, Object> items = AcpValues.map(property, "items");
            List<String> itemValues = new ArrayList<>(), itemLabels = new ArrayList<>();
            for (Object value : AcpValues.list(items, "enum")) if (value instanceof String) itemValues.add((String) value);
            List<Object> itemNames = AcpValues.list(items, "enumNames");
            for (int i = 0; i < itemValues.size(); i++) itemLabels.add(i < itemNames.size() && itemNames.get(i) instanceof String ? (String) itemNames.get(i) : itemValues.get(i));
            if (itemValues.isEmpty()) {
                for (String key : new String[] {"anyOf", "oneOf"}) {
                    for (Map<String, Object> option : AcpValues.maps(items.get(key))) {
                        String constant = AcpValues.str(option, "const");
                        if (constant.isEmpty()) continue;
                        itemValues.add(constant);
                        itemLabels.add(AcpValues.str(option, "title").isEmpty() ? constant : AcpValues.str(option, "title"));
                    }
                    if (!itemValues.isEmpty()) break;
                }
            }
            if (itemValues.isEmpty()) return null;
            Long minItems = property.get("minItems") instanceof Number ? ((Number) property.get("minItems")).longValue() : null;
            Long maxItems = property.get("maxItems") instanceof Number ? ((Number) property.get("maxItems")).longValue() : null;
            return new Field(name, title, description, Type.MULTI, required, itemValues, itemLabels, property.get("default"), null, null, minItems, maxItems);
        }
        if ("string".equals(type) && !values.isEmpty()) return new Field(name, title, description, Type.CHOICE, required, values, labels, defaultValue, null, null, null, null);
        switch (type) {
            case "string": return new Field(name, title, description, Type.TEXT, required, values, labels, defaultValue, null, null, minLength, maxLength);
            case "number": return new Field(name, title, description, Type.NUMBER, required, values, labels, defaultValue, minimum, maximum, null, null);
            case "integer": return new Field(name, title, description, Type.INTEGER, required, values, labels, defaultValue, minimum, maximum, null, null);
            case "boolean": return new Field(name, title, description, Type.YES_NO, required, values, labels, defaultValue, null, null, null, null);
            default: return null;
        }
    }

    /**
     * The {@code content} of an "accept" answer from what the user typed or chose ({@code input}: field name to text, "true"/"false" for a
     * yes/no). Throws {@link Invalid} for the first field that does not fit. A blank optional field is left out of the content.
     */
    Map<String, Object> content(Map<String, String> input) throws Invalid {
        Map<String, Object> out = new LinkedHashMap<>();
        for (Field field : fields) {
            String raw = input.get(field.name);
            String text = raw == null ? "" : field.type == Type.TEXT ? raw : raw.trim();
            if (field.type == Type.YES_NO) {
                if (raw == null || raw.isEmpty()) { if (field.required) throw new Invalid(field.name, REQUIRED); continue; }
                out.put(field.name, Boolean.valueOf("true".equals(raw)));
                continue;
            }
            if (text.isEmpty()) {
                if (field.required) throw new Invalid(field.name, REQUIRED);
                continue;
            }
            switch (field.type) {
                case MULTI: {
                    List<Object> picked = new ArrayList<>();
                    for (String one : text.split("\n")) {
                        if (one.isEmpty()) continue;
                        if (!field.values.contains(one)) throw new Invalid(field.name, NOT_A_CHOICE);
                        picked.add(one);
                    }
                    if (picked.isEmpty() && field.required) throw new Invalid(field.name, REQUIRED);
                    if (field.minLength != null && picked.size() < field.minLength) throw new Invalid(field.name, TOO_FEW);
                    if (field.maxLength != null && picked.size() > field.maxLength) throw new Invalid(field.name, TOO_MANY);
                    out.put(field.name, picked);
                    break;
                }
                case TEXT:
                    if (field.minLength != null && text.codePointCount(0, text.length()) < field.minLength) throw new Invalid(field.name, TOO_SHORT);
                    if (field.maxLength != null && text.codePointCount(0, text.length()) > field.maxLength) throw new Invalid(field.name, TOO_LONG);
                    out.put(field.name, text);
                    break;
                case CHOICE:
                    if (!field.values.contains(text)) throw new Invalid(field.name, NOT_A_CHOICE);
                    out.put(field.name, text);
                    break;
                case INTEGER: {
                    long value;
                    try { value = Long.parseLong(text); } catch (NumberFormatException bad) { throw new Invalid(field.name, NOT_A_WHOLE_NUMBER); }
                    range(field, value);
                    out.put(field.name, Long.valueOf(value));
                    break;
                }
                default: {
                    double value;
                    try { value = Double.parseDouble(text); } catch (NumberFormatException bad) { throw new Invalid(field.name, NOT_A_NUMBER); }
                    if (Double.isNaN(value) || Double.isInfinite(value)) throw new Invalid(field.name, NOT_A_NUMBER);
                    range(field, value);
                    out.put(field.name, Double.valueOf(value));
                }
            }
        }
        return out;
    }

    private static void range(Field field, double value) throws Invalid {
        if (field.minimum != null && value < field.minimum) throw new Invalid(field.name, TOO_SMALL);
        if (field.maximum != null && value > field.maximum) throw new Invalid(field.name, TOO_BIG);
    }

    /** The result of an elicitation answer: {@code {action: "accept"|"decline"|"cancel", content?}}. */
    static Map<String, Object> answer(String action, Map<String, Object> content) {
        Map<String, Object> result = AcpValues.object("action", action);
        if ("accept".equals(action) && content != null) result.put("content", content);
        return result;
    }
}
