package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * What happens to every string of every frame before the broker logs or serves it (docs/ACP.md section 10): the redactor runs
 * over each string leaf, except the protocol identifiers and base64 data, and a leaf over 256 KiB is cut with a marker. A
 * copy is made; the frame the adapter sent is never changed, because the broker forwards some of them (answers) unchanged.
 */
final class AcpFrames {
    private AcpFrames() { }

    static final int LEAF_LIMIT = 256 * 1024;

    /**
     * A copy of node with every string leaf redacted and cut. flags[0] becomes true if a leaf was cut; if flags has a second slot,
     * flags[1] becomes true if a leaf ends inside a PEM private key (the transcript must then drop the key's body in the next
     * chunk, see maskOpenPem). The value of a credential key (sensitiveKey) is masked whatever its shape, to every leaf below it
     * (lab/client/tests/acp_redaction_object_cases.json, shared with agentd).
     */
    static Object clean(Object node, String key, boolean[] truncated) {
        if (node instanceof String && rules().identifiers.contains(key)) return node;
        return clean(node, truncated, DATA, schemaTrail(node));
    }

    /** What a node is (acp_redaction_rules.json, "schema"): an instance value; a JSON-schema object, whose keys are keywords; a map of names to schemas; data below a schema keyword. */
    private static final int DATA = 0, SCHEMA = 1, NAMES = 2, EMBEDDED = 3;

    /**
     * The keys that lead from a frame to its one schema (the rules' schema.request: params.requestedSchema of an elicitation/create request),
     * an empty array for any other value. FC7-01: a key named requestedSchema or inputSchema anywhere else is an ordinary key.
     */
    private static String[] schemaTrail(Object frame) {
        Rules loaded = rules();
        if (frame instanceof Map) {
            Map<?, ?> map = (Map<?, ?>) frame;
            if (loaded.schemaMethod.equals(map.get("method")) && map.get("id") != null) return loaded.schemaPath;
        }
        return NO_TRAIL;
    }

    private static final String[] NO_TRAIL = new String[0];

    /**
     * What the value under key is, given what its object is: in a schema, a name map (properties, $defs) holds field names whose values are
     * schemas, a subschema keyword (items, oneOf) holds a schema, and every other keyword (default, enum, const, examples, x-*, _meta, an
     * unknown one) holds data below a schema keyword (EMBEDDED: credential key names apply, the protocol-key and image exceptions do not). FC6-1-01: the KEYS of a name map are field names, not credential names (author_name, tokenizer,
     * password_hint: masking their type would make the form unusable); nothing else in a schema is exempt from the key names.
     */
    private static int childMode(int mode, String key) {
        Rules loaded = rules();
        if (mode == NAMES) return SCHEMA;
        if (mode == SCHEMA) return loaded.schemaNameMaps.contains(key) ? NAMES : loaded.schemaSubschemas.contains(key) ? SCHEMA : EMBEDDED;
        return mode;
    }

    /**
     * trail is the path of keys to the schema below, mode what node is. Only the keys of a name map inside a schema are exempt from the
     * credential key names, and only data outside a schema keeps its protocol identifiers and base64 images (a data string beside a mimeType); every value in a schema goes through the text shapes.
     */
    private static Object clean(Object node, boolean[] truncated, int mode, String[] trail) {
        if (node instanceof String) return cleanText((String) node, truncated);
        if (node instanceof Map) {
            Map<?, ?> map = (Map<?, ?>) node;
            boolean mime = map.containsKey("mimeType");
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                String name = String.valueOf(entry.getKey());
                Object item = entry.getValue();
                if (mode != NAMES && ((sensitiveKey(name) && credentialValue(name, item)) || oauthPart(map, name))) {
                    out.put(name, mask(item));
                } else if (trail.length > 0 && trail[0].equals(name)) {
                    out.put(name, clean(item, truncated, trail.length == 1 ? SCHEMA : DATA, java.util.Arrays.copyOfRange(trail, 1, trail.length)));
                } else if (mode == DATA && item instanceof String && (rules().identifiers.contains(name) || ("data".equals(name) && mime && looksBase64((String) item)))) {
                    out.put(name, item);
                } else {
                    out.put(name, clean(item, truncated, childMode(mode, name), NO_TRAIL));
                }
            }
            return out;
        }
        if (node instanceof List) {
            int inner = mode == NAMES ? SCHEMA : mode;
            List<Object> out = new java.util.ArrayList<Object>();
            for (Object item : (List<?>) node) out.add(clean(item, truncated, inner, NO_TRAIL));
            return out;
        }
        return node;
    }

    /**
     * The credential key rules, protocol identifier keys and value shapes of lab/shared/acp_redaction_rules.json, the one list agentd's broker loads too
     * (docs/ACP.md section 10, FC4-1-03). The app ships the file as the asset acp_redaction_rules.json and JobSessions loads it with
     * useRules before the broker is made; the workstation checks load it from a plain path with useRulesFile. Nothing is cleaned until
     * a file has been loaded and accepted: clean() throws IllegalStateException, so a build without the file cannot log a frame unmasked.
     */
    static final class Rules {
        final Set<String> notNames, countSuffixes, oauthNames, oauthSiblings, identifiers, schemaNameMaps, schemaSubschemas;
        final String schemaMethod;
        final String[] schemaPath;
        final String[] parts;
        final Redactor.Shapes shapes;
        final String sha256;

        private Rules(Map<String, Object> file, String sha256) {
            if (!Long.valueOf(1).equals(AcpJson.integer(file.get("version")))) throw new IllegalArgumentException("version is not 1");
            parts = keys(file, "credential_name_parts", true).toArray(new String[0]);
            notNames = keys(file, "not_credential_names", true);
            countSuffixes = keys(file, "count_name_suffixes", true);
            Map<String, Object> oauth = AcpJson.map(file.get("oauth"));
            if (oauth == null) throw new IllegalArgumentException("oauth is missing");
            oauthNames = keys(oauth, "ambiguous_names", true);
            oauthSiblings = keys(oauth, "sibling_names", true);
            identifiers = keys(file, "protocol_keys", false);
            Map<String, Object> schema = AcpJson.map(file.get("schema"));
            if (schema == null) throw new IllegalArgumentException("schema is missing");
            Map<String, Object> request = AcpJson.map(schema.get("request"));
            if (request == null || !(request.get("method") instanceof String) || ((String) request.get("method")).isEmpty()) throw new IllegalArgumentException("schema.request.method is missing");
            schemaMethod = (String) request.get("method");
            List<Object> path = AcpJson.list(request.get("path"));
            if (path == null || path.isEmpty()) throw new IllegalArgumentException("schema.request.path is missing or empty");
            schemaPath = new String[path.size()];
            for (int i = 0; i < schemaPath.length; i++) {
                if (!(path.get(i) instanceof String) || ((String) path.get(i)).isEmpty()) throw new IllegalArgumentException("schema.request.path holds a non-string or empty entry");
                schemaPath[i] = (String) path.get(i);
            }
            schemaNameMaps = keys(schema, "name_maps", false);
            schemaSubschemas = keys(schema, "subschema_keywords", false);
            shapes = valueShapes(AcpJson.map(file.get("value_shapes")));
            this.sha256 = sha256;
        }

        /** The compiled value shapes: a start text and a non-empty list of {name, pattern} objects; throws if a pattern does not compile. */
        private static Redactor.Shapes valueShapes(Map<String, Object> section) {
            if (section == null || !(section.get("start") instanceof String) || ((String) section.get("start")).isEmpty()) throw new IllegalArgumentException("value_shapes.start is missing");
            List<Object> listed = AcpJson.list(section.get("shapes"));
            if (listed == null || listed.isEmpty()) throw new IllegalArgumentException("value_shapes.shapes is missing or empty");
            List<String> patterns = new java.util.ArrayList<String>();
            for (Object item : listed) {
                Map<String, Object> shape = AcpJson.map(item);
                if (shape == null || !(shape.get("name") instanceof String) || !(shape.get("pattern") instanceof String) || ((String) shape.get("pattern")).isEmpty())
                    throw new IllegalArgumentException("value_shapes.shapes holds an entry without a name and a pattern");
                patterns.add((String) shape.get("pattern"));
            }
            return new Redactor.Shapes((String) section.get("start"), patterns);
        }

        /** A non-empty list of non-empty strings; a name list must already be in its normalized form, or it would never match. */
        private static Set<String> keys(Map<String, Object> from, String field, boolean normalized) {
            List<Object> list = AcpJson.list(from.get(field));
            if (list == null || list.isEmpty()) throw new IllegalArgumentException(field + " is missing or empty");
            Set<String> out = new HashSet<String>();
            for (Object item : list) {
                if (!(item instanceof String) || ((String) item).isEmpty()) throw new IllegalArgumentException(field + " holds a non-string or empty entry");
                if (normalized && !item.equals(normal((String) item))) throw new IllegalArgumentException(field + " entry " + item + " is not normalized (lower case, no _ or -)");
                out.add((String) item);
            }
            return out;
        }
    }

    private static volatile Rules rules;

    /** The loaded rules; throws IllegalStateException when none were loaded (fail closed). */
    static Rules rules() {
        Rules loaded = rules;
        if (loaded == null) throw new IllegalStateException("the ACP redaction rules were not loaded");
        return loaded;
    }

    /** Loads and installs the rules from the JSON file's stream; throws (and keeps what was loaded) if it cannot be read or is not valid. */
    static void useRules(InputStream in) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        try {
            for (int n; (n = in.read(buffer)) > 0; ) bytes.write(buffer, 0, n);
        } finally {
            in.close();
        }
        byte[] data = bytes.toByteArray();
        try {
            Object parsed = AcpJson.parse(new String(data, java.nio.charset.StandardCharsets.UTF_8));
            if (!(parsed instanceof Map)) throw new IllegalArgumentException("not a JSON object");
            Map<String, Object> file = AcpJson.map(parsed);
            StringBuilder hex = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(data)) hex.append(String.format(java.util.Locale.ROOT, "%02x", b & 0xff));
            Rules loaded = new Rules(file, hex.toString());
            rules = loaded;
            Redactor.useShapes(loaded.shapes);
        } catch (RuntimeException | java.security.NoSuchAlgorithmException invalid) {
            throw new IOException("the ACP redaction rules are not valid: " + invalid.getMessage(), invalid);
        }
    }

    /** useRules from a plain file (the workstation checks). */
    static void useRulesFile(File file) throws IOException { useRules(new FileInputStream(file)); }

    /** SHA-256 (hex) of the rules file as loaded: what both brokers can show to prove they read the same bytes. */
    static String rulesSha256() { return rules().sha256; }

    /**
     * True if the key names a credential (review S2-01, R5-2-01): its normalized name (lower case, only a-z and 0-9) contains one of the rules'
     * credential name parts (token, secret, password, auth, cookie ...: MISTRAL_API_KEY, AWS_ACCESS_KEY_ID, x-amz-security-token, Set-Cookie)
     * and is not one of their not-credential names (author).
     */
    static boolean sensitiveKey(String name) {
        Rules loaded = rules();
        String key = normal(name);
        if (loaded.notNames.contains(key)) return false;
        for (String part : loaded.parts) if (key.contains(part)) return true;
        return false;
    }

    /**
     * Whether the value of a sensitive key is masked: it holds a string or a number. A value of only booleans and null is a flag
     * (auth: {terminal: false}), and under a name that ends in a count suffix (inputTokens, max_tokens) a number is a count: only a string
     * there is a credential.
     */
    static boolean credentialValue(String name, Object value) {
        boolean[] kinds = new boolean[2]; // has a string, has a number
        leafKinds(value, kinds);
        String key = normal(name);
        for (String suffix : rules().countSuffixes) if (key.endsWith(suffix)) return kinds[0];
        return kinds[0] || kinds[1];
    }

    private static void leafKinds(Object node, boolean[] kinds) {
        if (node instanceof String) kinds[0] = true;
        else if (node instanceof Map) for (Object item : ((Map<?, ?>) node).values()) leafKinds(item, kinds);
        else if (node instanceof List) for (Object item : (List<?>) node) leafKinds(item, kinds);
        else if (node instanceof Number) kinds[1] = true;
    }

    private static String normal(String name) { return name.toLowerCase(java.util.Locale.ROOT).replaceAll("[^a-z0-9]", ""); }

    /**
     * True for the ambiguous names "access" and "refresh" (a native OAuth record: {"access": "...", "refresh": "...", "expires": 1}) when
     * the object around them says it is one: a sibling key from the rules' sibling names. {"access": "read-write", "path": "/x"} is not a
     * credential. (Under a parent whose own name is a credential name, such as oauth or credentials, the whole value is masked by sensitiveKey.)
     */
    static boolean oauthPart(Map<?, ?> record, String name) {
        Rules loaded = rules();
        if (!loaded.oauthNames.contains(normal(name))) return false;
        for (Object other : record.keySet()) if (!String.valueOf(other).equals(name) && loaded.oauthSiblings.contains(normal(String.valueOf(other)))) return true;
        return false;
    }

    /** The value of a credential key: every string, number and boolean leaf becomes "<redacted>", the structure and null stay. */
    private static Object mask(Object node) {
        if (node instanceof Map) {
            Map<String, Object> out = new LinkedHashMap<String, Object>();
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) node).entrySet()) out.put(String.valueOf(entry.getKey()), mask(entry.getValue()));
            return out;
        }
        if (node instanceof List) {
            List<Object> out = new java.util.ArrayList<Object>();
            for (Object item : (List<?>) node) out.add(mask(item));
            return out;
        }
        return node == null ? null : "<redacted>";
    }

    static final int TITLE_LIMIT = 120;
    /** A client image block whose base64 data is longer than this is logged without its data (omitImageData). */
    static final int IMAGE_DATA_LIMIT = 262144;

    /** A session title as stored and served: redacted first (a cut must not remove the part that identifies a credential), then cut to 120 characters. */
    static String cleanTitle(String title) {
        if (title == null) return null;
        String redacted = cleanText(title, new boolean[1]);
        if (redacted.length() <= TITLE_LIMIT) return redacted;
        int end = Character.isHighSurrogate(redacted.charAt(TITLE_LIMIT - 1)) ? TITLE_LIMIT - 1 : TITLE_LIMIT;
        return redacted.substring(0, end);
    }

    /**
     * What the log holds of a phone's session/prompt frame: the frame as sent, except that the data of image blocks is kept only while the
     * sum of the data kept in the frame stays within IMAGE_DATA_LIMIT characters. Going through the blocks in order, one that is longer
     * than the limit by itself, or would take the sum over it, is logged with data "" and _meta["phoneagent/omitted_bytes"] = its length (the
     * adapter still gets the full frame; an event with megabytes of base64 could not be read back by the phone). A copy; the frame is not changed.
     */
    static Map<String, Object> omitImageData(Map<String, Object> frame) {
        Map<String, Object> params = AcpJson.map(frame, "params");
        List<Object> blocks = params == null ? null : AcpJson.list(params.get("prompt"));
        if (blocks == null) return frame;
        List<Integer> omit = new java.util.ArrayList<Integer>();
        long kept = 0;
        for (int i = 0; i < blocks.size(); i++) {
            Map<String, Object> block = AcpJson.map(blocks.get(i));
            if (block == null || !"image".equals(block.get("type")) || !(block.get("data") instanceof String)) continue;
            int length = ((String) block.get("data")).length();
            if (length > IMAGE_DATA_LIMIT || kept + length > IMAGE_DATA_LIMIT) omit.add(i); else kept += length;
        }
        if (omit.isEmpty()) return frame;
        Map<String, Object> copy = AcpJson.map(AcpJson.copy(frame));
        List<Object> copied = AcpJson.list(AcpJson.map(copy, "params").get("prompt"));
        for (int i : omit) {
            Map<String, Object> block = AcpJson.map(copied.get(i));
            long omitted = ((String) block.get("data")).length();
            block.put("data", "");
            Map<String, Object> meta = AcpJson.map(block.get("_meta"));
            if (meta == null) { meta = new LinkedHashMap<String, Object>(); block.put("_meta", meta); }
            meta.put("phoneagent/omitted_bytes", AcpJson.num(omitted));
        }
        return copy;
    }

    static final int REASON_LIMIT = 300;

    /**
     * The reason text of a JSON-RPC error the adapter answered with: prefix, the redacted message, and (": " + text) the redacted error.data, cut so the whole
     * is at most REASON_LIMIT characters. The data text is a non-empty string, else the first string among details, message, error, reason of an object,
     * else the compact JSON of any other value; a message that already contains it is not repeated. An empty or missing message reads as fallback.
     */
    static String errorReason(String prefix, Map<String, Object> error, String fallback) {
        Object raw = error.get("message");
        String message = cleanText(raw instanceof String && !((String) raw).isEmpty() ? (String) raw : fallback, new boolean[1]);
        String data = errorData(error.get("data"));
        String text = prefix + (data == null || message.contains(data) ? message : message + ": " + data);
        if (text.length() <= REASON_LIMIT) return text;
        int end = Character.isHighSurrogate(text.charAt(REASON_LIMIT - 1)) ? REASON_LIMIT - 1 : REASON_LIMIT;
        return text.substring(0, end);
    }

    /** The most requests of the adapter a one-shot operation records, and the most characters of a recorded method or message. */
    static final int REQUEST_RECORDS = 5, REQUEST_TEXT = 100;

    /** {method, message} of a request the adapter sent: the redacted params.message, else params.title, else params.toolCall.title, each cut to REQUEST_TEXT characters ("" if none). */
    static String[] requestRecord(String method, Object params) {
        Map<String, Object> p = AcpJson.map(params);
        String text = null;
        if (p != null) {
            if (p.get("message") instanceof String) text = (String) p.get("message");
            else if (p.get("title") instanceof String) text = (String) p.get("title");
            else {
                Map<String, Object> call = AcpJson.map(p.get("toolCall"));
                if (call != null && call.get("title") instanceof String) text = (String) call.get("title");
            }
        }
        return new String[] {shortText(method), text == null ? "" : shortText(text)};
    }

    private static String shortText(String text) {
        String clean = cleanText(text, new boolean[1]);
        if (clean.length() <= REQUEST_TEXT) return clean;
        int end = Character.isHighSurrogate(clean.charAt(REQUEST_TEXT - 1)) ? REQUEST_TEXT - 1 : REQUEST_TEXT;
        return clean.substring(0, end);
    }

    /**
     * The reason of a failed one-shot operation with the first request the adapter sent (and the host refused) named after it: ` [the adapter sent request: M "T"; refused]`.
     * Unchanged if there was none; the whole stays at most REASON_LIMIT characters, the base reason is cut, never the suffix.
     */
    static String withRefusedRequest(String reason, List<String[]> requests) {
        if (requests == null || requests.isEmpty()) return reason;
        String[] first = requests.get(0);
        String suffix = " [the adapter sent request: " + first[0] + " \"" + first[1] + "\"; refused]";
        if (suffix.length() >= REASON_LIMIT) return reason;
        if (reason.length() + suffix.length() <= REASON_LIMIT) return reason + suffix;
        int keep = REASON_LIMIT - suffix.length();
        if (keep > 0 && Character.isHighSurrogate(reason.charAt(keep - 1))) keep--;
        return reason.substring(0, keep) + suffix;
    }

    private static String errorData(Object data) {
        if (data == null) return null;
        if (data instanceof Map) {
            for (String key : new String[] {"details", "message", "error", "reason"}) {
                Object value = ((Map<?, ?>) data).get(key);
                if (value instanceof String) return ((String) value).isEmpty() ? null : cleanText((String) value, new boolean[1]);
            }
        }
        if (data instanceof String) return ((String) data).isEmpty() ? null : cleanText((String) data, new boolean[1]);
        return AcpJson.write(clean(data, "error", new boolean[1]));
    }

    /** Cut to 256 KiB if longer (then redact what is left and add the marker), else redact. */
    static String cleanText(String text, boolean[] flags) {
        if (text.length() * 3 <= LEAF_LIMIT || AcpJson.utf8Length(text) <= LEAF_LIMIT) return redactLeaf(text, flags);
        int bytes = 0, end = 0;
        while (end < text.length()) {
            char c = text.charAt(end);
            int size = c < 0x80 ? 1 : c < 0x800 ? 2 : Character.isHighSurrogate(c) && end + 1 < text.length() && Character.isLowSurrogate(text.charAt(end + 1)) ? 4 : 3;
            if (bytes + size > LEAF_LIMIT) break;
            bytes += size;
            end += size == 4 ? 2 : 1;
        }
        flags[0] = true;
        int removed = AcpJson.utf8Length(text) - bytes;
        return redactLeaf(text.substring(0, end), flags) + "…[truncated " + removed + " bytes]";
    }

    private static String redactLeaf(String text, boolean[] flags) {
        if (flags.length > 1 && pemOpen(text)) flags[1] = true; // the key's body may come in the next leaves
        return redact(text);
    }

    // --- PEM private keys (docs/ACP.md section 10) ----------------------------------------------------------------------
    // Redactor.redact(String) masks only the BEGIN line of a PEM private key; the app masks the body in its byte stream
    // (Redactor.Stream), which ACP leaves do not go through. For parity with what the stream does, a leaf masks the whole key
    // inside one string, BEGIN line to END line, or to the end of the string when there is no END line. agentd's Python port
    // (acp_redact.py) does the same, and both are checked by the same fixtures. Redactor.java is not changed.

    private static final String START = "(?:(?<![A-Za-z0-9])|(?<=\\\\[nrtbf])|(?<=%[0-9A-Fa-f]{2}))"; // as in Redactor
    private static final Pattern PEM_BEGIN = Pattern.compile(START + "-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----");
    private static final Pattern PEM_END = Pattern.compile("-----END [A-Z ]*-----");

    /** Redactor.redact plus the whole PEM private key blocks of the text. */
    static String redact(String text) {
        rules(); // nothing is redacted without the shared rules: their value shapes are part of it
        if (text.isEmpty()) return text;
        if (text.indexOf("PRIVATE KEY") >= 0 || text.indexOf('\u001b') >= 0) text = maskPem(text);
        return Redactor.redact(text);
    }

    private static String maskPem(String text) {
        try {
            Redactor.Canon canon = new Redactor.Canon(text);
            Matcher begin = PEM_BEGIN.matcher(canon.text);
            StringBuilder out = null;
            int at = 0, from = 0;
            while (from <= canon.text.length() && begin.find(from)) {
                Matcher end = PEM_END.matcher(canon.text);
                boolean closed = end.find(begin.end());
                int start = canon.start(begin.start()), stop = closed ? canon.end(end.end()) : text.length();
                if (out == null) out = new StringBuilder();
                out.append(text, at, Math.max(at, start)).append("<redacted>");
                at = Math.max(at, stop);
                if (!closed) break;
                from = end.end();
            }
            return out == null ? text : out.append(text, at, text.length()).toString();
        } catch (RuntimeException | StackOverflowError failed) {
            return Redactor.WITHHELD + (text.endsWith("\n") || text.endsWith("\r") ? "\n" : "");
        }
    }

    /** True if the text ends inside a PEM private key block: a BEGIN line with no END line after it. */
    static boolean pemOpen(String text) {
        if (text.indexOf("PRIVATE KEY") < 0) return false;
        String canon = new Redactor.Canon(text).text;
        Matcher begin = PEM_BEGIN.matcher(canon);
        int last = -1;
        while (begin.find()) last = begin.end();
        return last >= 0 && !PEM_END.matcher(canon).find(last);
    }

    /**
     * The text that follows a leaf which ended inside a PEM block, with the block's body and END line dropped (the earlier leaf's
     * mask stands for them). Returns {the rest, "open" if a block is still open at its end, else ""}. The transcript merge
     * uses it (docs/ACP.md section 5.4).
     */
    static String[] maskOpenPem(String text) {
        if (text.isEmpty()) return new String[] {text, "open"};
        Matcher end = PEM_END.matcher(text);
        if (!end.find()) return new String[] {"", "open"};
        String rest = text.substring(end.end());
        return new String[] {redact(rest), pemOpen(rest) ? "open" : ""};
    }

    /** Base64 (and nothing else): the alphabet, padding and line breaks. */
    static boolean looksBase64(String text) {
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            boolean ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '+' || c == '/' || c == '=' || c == '\n' || c == '\r';
            if (!ok) return false;
        }
        return true;
    }
}
