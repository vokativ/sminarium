package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;

/**
 * Seeded fuzz test for Redactor (PR #22, Fable analysis 1, §3), run by the build after RedactorCheck. It builds
 * credentials of every shape the redactor claims, in output a harness could print in normal use (the owner's threat
 * model: accidental exposure, not a hostile producer): colour and cursor escapes, tput sgr0, titles and hyperlinks,
 * markdown, newlines inside JSON, written-out escapes, among ordinary lines. Each input is fed in random chunks with a
 * preview after every chunk, in fixed reads, and ended mid-line. Oracles: no 12 characters of a secret are ever stored
 * or shown, and the ordinary lines around it are stored unchanged.
 *
 *   javac -d /tmp/rf lab/android-auth-lab/src/Redactor.java lab/android-auth-lab/tests/RedactorFuzz.java
 *   java -cp /tmp/rf com.vokativ.phoneagent.authlab.RedactorFuzz [seed] [inputs]
 *
 * A failure prints the seed, the input as a Java string literal and the cuts, so it replays as one line.
 */
public final class RedactorFuzz {
    private static final String ESC = "\u001B";
    private static final String ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    /** Escapes and markdown a harness prints in normal use. */
    private static final String[] DECOR = {
        ESC + "[1m", ESC + "[0m", ESC + "[38;5;196m", ESC + "(B" + ESC + "[m", ESC + "[K", ESC + "[?25l", ESC + "[2K",
        ESC + "]0;agent" + "\u0007", ESC + "]8;;https://example.invalid" + ESC + "\\", ESC + "]8;;" + ESC + "\\", ESC + "[4:3m",
    };
    private static final String[] NAMES = {"access_token", "refresh_token", "id_token", "client_secret", "api_key", "GH_TOKEN",
        "OPENAI_API_KEY", "clientSecret", "token", "my_secret", "x-api-key", "authToken", "password", "AWS_SECRET_ACCESS_KEY", "private_key", "SECRET_KEY"};
    private static final String[] KEEP = {
        "Open https://auth.openai.com/codex/device and enter ABCD-12345",
        "https://claude.ai/oauth/authorize?code=true&client_id=9d1c250a&response_type=code&code_challenge=Xy-z_0123456789abcdef&state=st4t3",
        "max_tokens: 4096, input_tokens: 123456789",
        "the risk-assessment-framework-for-everyone, wrote 3 files",
        "Running: git clone https://github.com/sindresorhus/escape-string-regexp",
        "DATABASE_URL=postgres://localhost/app",
        "docker run -u 1000:1000 -p 8080:80 nginx",
    };

    private final Random random;
    private int inputs, failures;

    private RedactorFuzz(long seed) { random = new Random(seed); }

    public static void main(String[] args) {
        long seed = args.length > 0 ? Long.parseLong(args[0]) : 22L;
        int count = args.length > 1 ? Integer.parseInt(args[1]) : 1500;
        RedactorFuzz fuzz = new RedactorFuzz(seed);
        long started = System.nanoTime();
        for (int i = 0; i < count; i++) fuzz.one(seed);
        long millis = (System.nanoTime() - started) / 1_000_000;
        System.out.println("RedactorFuzz seed " + seed + ": " + (fuzz.inputs - fuzz.failures) + "/" + fuzz.inputs + " inputs passed in " + millis + " ms");
        System.exit(fuzz.failures == 0 ? 0 : 1);
    }

    private String alnum(int length) {
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < length; i++) text.append(ALNUM.charAt(random.nextInt(ALNUM.length())));
        return text.toString();
    }

    private String decor() { return random.nextInt(3) == 0 ? DECOR[random.nextInt(DECOR.length)] : ""; }

    private String md() { return random.nextInt(6) == 0 ? (random.nextBoolean() ? "`" : "**") : ""; }

    /** A secret body of a length the shape masks (at least 12, so the leak window applies). */
    private String body(int minimum) {
        int[] lengths = {Math.max(12, minimum), Math.max(12, minimum) + 1, 40, 300};
        return "FAKE" + alnum(lengths[random.nextInt(lengths.length)] - 4);
    }

    /**
     * A long run a harness may print near a credential: a base64url data URI, a dash rule, a markdown table separator
     * (PR #22, Opus check P2-1), past the 64-character name cap; short, since the fuzz feeds it byte by byte with a preview
     * after each byte (RedactorCheck times the long ones). Not a keep line: random base64url may hold a token-like part.
     */
    private String longRun() {
        int length = 80 + random.nextInt(240);
        StringBuilder run = new StringBuilder();
        switch (random.nextInt(3)) {
            case 0:
                run.append("data:image/png;base64,");
                String b64 = ALNUM + "-_";
                for (int i = 0; i < length; i++) run.append(b64.charAt(random.nextInt(b64.length())));
                return run.toString();
            case 1:
                for (int i = 0; i < length; i++) run.append('-');
                return run.toString();
            default:
                while (run.length() < length) run.append("|---");
                return run.append('|').toString();
        }
    }

    /** {credential line(s), secret}. */
    private String[] credential() {
        String name = NAMES[random.nextInt(NAMES.length)], d1 = decor(), d2 = decor(), m = md();
        switch (random.nextInt(30)) {
            case 28: { String b = body(8); return new String[] {"<" + name + ">\n  " + b + "\n</" + name + ">", b}; }
            case 29: { String b = body(8); return new String[] {"tool --" + (random.nextBoolean() ? "password" : "api-key") + " '" + b + " " + b + "'", b}; }
            case 20: { String b = body(16); return new String[] {"AWS_SECRET_ACCESS_KEY=" + b, b}; }
            case 21: { String b = body(8);  return new String[] {"DATABASE_URL=postgres://app:" + b + "@db.invalid:5432/app", b}; }
            case 22: { String b = body(8);  return new String[] {"+ curl -u admin:" + b + " https://api.invalid/", b}; }
            case 23: { String b = body(8);  return new String[] {"<password>" + b + "</password>", b}; }
            case 24: { String b = body(30); return new String[] {"-----BEGIN PRIVATE KEY-----\n" + b.substring(0, 20) + "\n" + b.substring(20) + "\n-----END PRIVATE KEY-----", b.substring(20)}; }
            case 25: { String b = body(12); return new String[] {"Authorization: Token " + b, b}; }
            case 26: { String b = body(8);  return new String[] {"{\"" + name + "\"=>\"" + b + "\"}", b}; }
            case 27: { String b = body(8);  return new String[] {d1 + name + d2 + ": Some(\"" + b + "\")", b}; }
            case 17: { String b = body(8); return new String[] {name.toUpperCase() + "=\"word " + b + " more\"", b}; }
            case 18: { String b = body(8); return new String[] {"Authorization: " + (random.nextBoolean() ? "basic " : "BASIC ") + b, b}; }
            case 19: { String b = body(30); return new String[] {"key " + d1 + "sk-ant-oat01-ab\r\n" + b, b}; }
            case 14: { String b = body(8); return new String[] {ESC + "]8;;https://example.invalid/cb?" + name + "=" + b + "&x=1" + ESC + "\\link" + ESC + "]8;;" + ESC + "\\", b}; }
            case 15: { String b = body(8); return new String[] {"{\"" + name + "\": \"x'" + b + "\"}", b}; }
            case 16: { String b = body(8); return new String[] {"{\"Authorization\": \"Basic " + b + "\"}", b}; }
            case 0: { String b = body(16); return new String[] {d1 + "sk-ant-oat01-" + b + d2, b}; }
            case 1: { String b = body(20); return new String[] {"key " + d1 + "sk-proj-" + b + d2, b}; }
            case 2: { String b = body(16); return new String[] {d1 + "ya29." + b, b}; }
            case 3: { String b = body(30); return new String[] {"token: " + d1 + "ghp_" + b + d2, b}; }
            case 4: { String b = body(16); return new String[] {"jwt " + d1 + "eyJhbGciOiJub25lIn0.eyJGQUtFIjp0cnVlfQ." + b + d2, b}; }
            case 5: { String b = body(8); return new String[] {"{" + d1 + m + "\"" + name + "\"" + m + d2 + ": " + decor() + "\"" + b + "\"}", b}; }
            case 6: { String b = body(8); return new String[] {m + name + m + "=" + d1 + b + d2, b}; }
            case 7: { String b = body(8); return new String[] {"  " + name + ": " + d1 + b, b}; }
            case 8: { String b = body(8); return new String[] {"{'" + name + "': '" + b + "'}", b}; }
            case 9: { String b = body(8); return new String[] {"GET /cb?state=s&" + name + "=" + b + "&x=1", b}; }
            case 10: { String b = body(16); return new String[] {"Authorization: " + d1 + m + "Bearer" + m + d2 + " " + b, b}; }
            case 11: { String b = body(8); return new String[] {"{\"" + name + "\":" + d1 + "\n  " + d2 + "\"" + b + "\"}", b}; }
            case 12: { String b = body(16); return new String[] {"{\"type\": \"oauth\", \"refresh\": \"" + b + "\", \"expires\": 1}", b}; }
            default: { String b = body(8); return new String[] {"{\\\"" + name + "\\\": \\\"" + b + "\\\"}", b}; }
        }
    }

    private void one(long seed) {
        inputs++;
        List<String> keep = new ArrayList<>();
        StringBuilder text = new StringBuilder();
        for (int i = random.nextInt(3); i > 0; i--) { String k = KEEP[random.nextInt(KEEP.length)]; keep.add(k); text.append(k).append('\n'); }
        String[] c = credential();
        if (random.nextInt(8) == 0) text.append(longRun()).append('\n');
        text.append(c[0]).append(random.nextInt(4) == 0 ? "\r\n" : "\n");
        // A blank line after the credential: the line right after one may lose its first word by design (a wrapped token).
        text.append('\n');
        for (int i = random.nextInt(3); i > 0; i--) { String k = KEEP[random.nextInt(KEEP.length)]; keep.add(k); text.append(k).append('\n'); }
        byte[] in = text.toString().getBytes(StandardCharsets.ISO_8859_1);
        String secret = c[1];
        List<int[]> plans = new ArrayList<>();
        for (int i = 0; i < 3; i++) {
            int[] cuts = new int[1 + random.nextInt(12)];
            for (int j = 0; j < cuts.length; j++) cuts[j] = random.nextInt(in.length + 1);
            Arrays.sort(cuts);
            plans.add(cuts);
        }
        for (int size : new int[] {1, 7, 16384}) {
            int[] cuts = new int[(in.length - 1) / size];
            for (int j = 0; j < cuts.length; j++) cuts[j] = (j + 1) * size;
            plans.add(cuts);
        }
        for (int[] cuts : plans) {
            String[] out = run(in, cuts, -1);
            if (leaks(out[0] + out[1], secret)) { fail(seed, in, cuts, "leak"); return; }
            for (String k : keep) if (!out[0].contains(k + "\n")) { fail(seed, in, cuts, "context changed: " + k); return; }
        }
        for (int i = 0; i < 2; i++) { // ended mid-line: the process stopped after byte k
            int k = 1 + random.nextInt(in.length - 1);
            String[] out = run(in, new int[] {k}, k);
            if (leaks(out[0] + out[1], secret)) { fail(seed, in, new int[] {k}, "leak when ended at " + k); return; }
        }
    }

    /** {stored, every preview shown}; with end >= 0 the input stops after end bytes. */
    private static String[] run(byte[] in, int[] cuts, int end) {
        int length = end >= 0 ? end : in.length;
        Redactor.Stream stream = new Redactor.Stream();
        ByteArrayOutputStream stored = new ByteArrayOutputStream(), shown = new ByteArrayOutputStream();
        int from = 0;
        int[] all = Arrays.copyOf(cuts, cuts.length + 1);
        all[cuts.length] = length;
        for (int cut : all) {
            cut = Math.min(cut, length);
            if (cut < from) continue;
            byte[] part = stream.feed(Arrays.copyOfRange(in, from, cut), cut - from);
            stored.write(part, 0, part.length);
            byte[] preview = stream.preview();
            shown.write(preview, 0, preview.length);
            shown.write('\n');
            from = cut;
        }
        byte[] rest = stream.finish();
        stored.write(rest, 0, rest.length);
        return new String[] {new String(stored.toByteArray(), StandardCharsets.ISO_8859_1), new String(shown.toByteArray(), StandardCharsets.ISO_8859_1)};
    }

    private static boolean leaks(String text, String secret) {
        for (int i = 0; i + 12 <= secret.length(); i++) if (text.contains(secret.substring(i, i + 12))) return true;
        return false;
    }

    private void fail(long seed, byte[] in, int[] cuts, String why) {
        failures++;
        StringBuilder literal = new StringBuilder("\"");
        for (byte b : in) {
            char ch = (char) (b & 0xff);
            if (ch == '"' || ch == '\\') literal.append('\\').append(ch);
            else if (ch >= 0x20 && ch < 0x7f) literal.append(ch);
            else literal.append(String.format("\\u%04X", (int) ch));
        }
        System.out.println("FAIL (" + why + ") seed " + seed + " input " + literal + "\" cuts " + Arrays.toString(cuts));
    }
}
