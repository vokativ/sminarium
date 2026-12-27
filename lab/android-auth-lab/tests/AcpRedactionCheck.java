package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Runs every case of lab/client/tests/acp_redaction_fixtures.json through the app's Redactor and through the broker's own use of
 * it (AcpFrames.clean on a session/update frame, which is what a logged event goes through), and reports which cases fail. The Linux
 * side's Python port is checked against the same file. Each case: a text, the strings that must not be in the answer, the strings
 * that must. A second file, lab/client/tests/acp_redaction_object_cases.json (finding S1-02), holds structured inputs: a credential
 * under a sensitive key must go whatever its shape, and each case lists what must be absent and present in the cleaned, serialized frame.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpRedactionCheck FIXTURES.json [OBJECT_CASES.json]
 *
 * Prints "PASS <name>" or "FAIL <name><TAB>why" per case and path, then "ALL PASS" or "<n> FAILED". Not shipped.
 */
public final class AcpRedactionCheck {
    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();
        Map<String, Object> fixtures = AcpJson.map(AcpJson.parse(new String(Files.readAllBytes(new File(args[0]).toPath()), StandardCharsets.UTF_8)));
        List<Object> cases = AcpJson.list(fixtures.get("cases"));
        int failed = 0;
        for (Object item : cases) {
            Map<String, Object> c = AcpJson.map(item);
            String name = (String) c.get("name"), input = (String) c.get("input");
            for (String path : new String[] {"redactor", "leaf", "broker frame", "transcript merge"}) {
                String output;
                // Redactor.redact(String) masks only the BEGIN line of a PEM key (the app's byte stream masks the body); the PEM cases are for the leaf.
                if (path.equals("redactor")) { if (name.startsWith("PEM")) continue; output = Redactor.redact(input); }
                else if (path.equals("leaf")) output = AcpFrames.redact(input);
                else if (path.equals("broker frame")) output = viaFrame(input);
                else output = viaTranscript(input);
                String why = check(c, output);
                if (why == null) System.out.println("PASS " + name + " [" + path + "]");
                else { failed++; System.out.println("FAIL " + name + " [" + path + "]\t" + why + " | output: " + output); }
            }
        }
        failed += markers();
        if (args.length > 1) failed += objectCases(new File(args[1]));
        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static String check(Map<String, Object> c, String output) {
        for (Object bad : AcpJson.list(c.get("must_not_contain"))) if (output.contains((String) bad)) return "output still holds " + bad;
        for (Object good : AcpJson.list(c.get("must_contain"))) if (!output.contains((String) good)) return "output lost " + good;
        return null;
    }

    /**
     * The shared structured cases: clean() itself, and the same input as the update of a session/update frame (what a logged event goes through);
     * an input that is a whole JSON-RPC frame (it has "jsonrpc": the elicitation/create requests, where the place of a schema matters) is logged as it is.
     */
    private static int objectCases(File file) throws Exception {
        Map<String, Object> fixtures = AcpJson.map(AcpJson.parse(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8)));
        int failed = 0;
        for (Object item : AcpJson.list(fixtures.get("cases"))) {
            Map<String, Object> c = AcpJson.map(item);
            String name = (String) c.get("name");
            Map<String, Object> update = AcpJson.map(c.get("input"));
            Map<String, Object> frame = update.containsKey("jsonrpc") ? AcpJson.map(AcpJson.copy(update))
                : AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s", "update", AcpJson.map(AcpJson.copy(update))));
            for (String path : new String[] {"clean", "logged update"}) {
                String output = path.equals("clean") ? AcpJson.write(AcpFrames.clean(c.get("input"), null, new boolean[1])) : AcpJson.write(AcpFrames.clean(frame, null, new boolean[1]));
                String why = null;
                for (Object bad : AcpJson.list(c.get("absent"))) if (output.contains((String) bad)) why = "output still holds " + bad;
                for (Object good : AcpJson.list(c.get("present"))) if (why == null && !output.contains((String) good)) why = "output lost " + good;
                if (why == null) System.out.println("PASS object " + name + " [" + path + "]");
                else { failed++; System.out.println("FAIL object " + name + " [" + path + "]\t" + why + " | output: " + output); }
            }
        }
        return failed;
    }

    private static Map<String, Object> frame(String text) {
        Map<String, Object> content = AcpJson.object("type", "text", "text", text);
        Map<String, Object> update = AcpJson.object("sessionUpdate", "agent_message_chunk", "messageId", "m1", "content", content);
        return AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s", "update", update));
    }

    private static Map<String, Object> updateOf(Map<String, Object> msg) { return AcpJson.map(AcpJson.map(msg, "params"), "update"); }

    /** What a logged update's text becomes. */
    private static String viaFrame(String text) {
        Map<String, Object> clean = AcpJson.map(AcpFrames.clean(frame(text), null, new boolean[1]));
        return (String) AcpJson.map(updateOf(clean), "content").get("text");
    }

    /** The chunk as the broker logs it: cleaned, with _meta pem_open set when the text ends inside a PEM key. */
    private static Map<String, Object> logged(String text) {
        boolean[] flags = new boolean[2];
        Map<String, Object> clean = AcpJson.map(AcpFrames.clean(frame(text), null, flags));
        if (flags[1]) updateOf(clean).put("_meta", AcpJson.object("phoneagent/pem_open", Boolean.TRUE));
        return clean;
    }

    /** What the transcript does to the same text split in the middle into two chunks of one message (merged, then masked again). */
    private static String viaTranscript(String text) {
        int line = text.indexOf('\n', text.length() / 2);
        int cut = line >= 0 ? line + 1 : text.length() / 2; // chunks end at line ends; a key's END line cut in two is the one seam the merge cannot see (as in agentd)
        List<Map<String, Object>> events = new ArrayList<>();
        String[] halves = {text.substring(0, cut), text.substring(cut)};
        for (int i = 0; i < 2; i++) {
            Map<String, Object> event = new LinkedHashMap<>();
            event.put("seq", AcpJson.num(i + 1)); event.put("t", AcpJson.num(1)); event.put("epoch", AcpJson.num(1)); event.put("kind", "update");
            event.put("msg", logged(halves[i]));
            events.add(event);
        }
        List<Map<String, Object>> merged = AcpTranscript.compact(events);
        if (merged.size() != 1) return "the two chunks did not merge into one event: " + merged.size();
        return (String) AcpJson.map(updateOf(AcpJson.map(merged.get(0), "msg")), "content").get("text");
    }

    /** The pem_open marker and the merge's behaviour at its seams (docs/ACP.md 5.4), explicitly. */
    private static int markers() {
        int failed = 0;
        String key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7FAKEfake\n";
        Object[][] expectations = {
            {"open: ends inside a key", key, Boolean.TRUE},
            {"closed: has its END line", key + "-----END RSA PRIVATE KEY-----\n", Boolean.FALSE},
            {"no key", "plain text with PRIVATE KEY in prose", Boolean.FALSE},
            {"second key open", key + "-----END RSA PRIVATE KEY-----\nx\n" + key, Boolean.TRUE},
        };
        for (Object[] e : expectations) {
            boolean open = AcpFrames.pemOpen((String) e[1]);
            Map<String, Object> clean = logged((String) e[1]);
            Map<String, Object> meta = AcpJson.map(updateOf(clean).get("_meta"));
            boolean marked = meta != null && AcpJson.isTrue(meta.get("phoneagent/pem_open"));
            boolean ok = open == (Boolean) e[2] && marked == (Boolean) e[2];
            System.out.println((ok ? "PASS pem_open " : "FAIL pem_open ") + e[0] + (ok ? "" : "\twanted " + e[2] + " got " + open + "/" + marked));
            if (!ok) failed++;
        }
        // three chunks: the key opens in the first, its body spans the second, the third closes it and carries more text
        List<Map<String, Object>> events = new ArrayList<>();
        String[] parts = {"before " + key, "MORE0123456789abcdefFAKEbodyZZZZ\nstill body\n", "-----END RSA PRIVATE KEY-----\nafter"};
        for (int i = 0; i < parts.length; i++) {
            Map<String, Object> event = new LinkedHashMap<>();
            event.put("seq", AcpJson.num(i + 1)); event.put("t", AcpJson.num(1)); event.put("epoch", AcpJson.num(1)); event.put("kind", "update");
            event.put("msg", logged(parts[i]));
            events.add(event);
        }
        List<Map<String, Object>> merged = AcpTranscript.compact(events);
        String text = merged.size() == 1 ? (String) AcpJson.map(updateOf(AcpJson.map(merged.get(0), "msg")), "content").get("text") : "(not merged)";
        Map<String, Object> meta = merged.size() == 1 ? AcpJson.map(updateOf(AcpJson.map(merged.get(0), "msg")).get("_meta")) : null;
        boolean ok = text.equals("before <redacted>\nafter") && meta != null && !meta.containsKey("phoneagent/pem_open");
        System.out.println((ok ? "PASS " : "FAIL ") + "pem body across chunks is dropped in the transcript" + (ok ? "" : "\t" + AcpJson.write(text)));
        if (!ok) failed++;
        return failed;
    }
}
