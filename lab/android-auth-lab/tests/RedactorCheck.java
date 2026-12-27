package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Random;

/**
 * Plain-JVM checks for Redactor (backlog §12), no Android needed. Every token below is fake. Prints one line per failed
 * check and a summary; exits 1 if any failed.
 *
 *   javac -d /tmp/rc lab/android-auth-lab/src/Redactor.java lab/android-auth-lab/tests/RedactorCheck.java
 *   java -cp /tmp/rc com.vokativ.phoneagent.authlab.RedactorCheck
 */
public final class RedactorCheck {
    private static int checks, failures;
    private static final java.util.List<String> FAILED = new java.util.ArrayList<>();
    private static final java.util.List<String> TIMINGS = new java.util.ArrayList<>();

    static final String[] SECRETS = {
        "sk-ant-oat01-FAKEfakeFAKEfakeFAKEfakeFAKEfake0123456789",
        "sk-ant-api03-FAKEfakeFAKEfakeFAKEfake_0123456789-abc",
        "sk-proj-FAKEfakeFAKEfakeFAKEfake0123456789abcdef",
        "sk-FAKEfakeFAKEfakeFAKEfake01234567",
        "ya29.FAKEfakeFAKEfakeFAKEfake0123456789",
        "1//0gFAKEfakeFAKEfakeFAKEfake0123456789",
        "AIzaSyFAKEfakeFAKEfakeFAKEfake012345678",
        "ghp_FAKEfakeFAKEfakeFAKEfake0123456789ab",
        "gho_FAKEfakeFAKEfakeFAKEfake0123456789ab",
        "github_pat_FAKEfakeFAKEfake0123456789_abcdef",
        "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJmYWtlIn0.FAKEsignatureFAKEsignature",
    };
    /** Field forms: the value must go, the field name must stay. {text, secret value, kept name}. */
    static final String[][] FIELDS = {
        {"{\"access_token\": \"opaqueFAKEvalue123456\", \"x\": 1}", "opaqueFAKEvalue123456", "\"access_token\""},
        {"{\"refresh_token\":\"rtFAKEopaque-value_99\"}", "rtFAKEopaque-value_99", "\"refresh_token\""},
        {"\"accessToken\" : \"atFAKEopaqueValue00\"", "atFAKEopaqueValue00", "\"accessToken\""},
        {"GET /cb?state=abc&access_token=qsFAKEopaqueValue1&x=2", "qsFAKEopaqueValue1", "access_token="},
        {"Authorization: Bearer brFAKEopaqueBearerValue123", "brFAKEopaqueBearerValue123", "Bearer "},
    };
    /** Tokens behind escapes that end in a letter or digit, and escaped JSON (PR #22 review R1-1): {text, secret}. */
    static final String[][] ESCAPED = {
        {"\u001B[1msk-ant-oat01-FAKEfakeFAKEfakeFAKEfake01\u001B[0m", "FAKEfakeFAKEfakeFAKEfake01"},
        {"\u001B[32mBearer FAKEbearerFAKEbearer0123\u001B[0m", "FAKEbearerFAKEbearer0123"},
        {"\u001B[33mghp_FAKEfakeFAKEfakeFAKEfake0123456789ab", "FAKEfakeFAKEfakeFAKEfake0123456789ab"},
        {"{\"out\": \"x\\tsk-proj-FAKEfakeFAKEfakeFAKEfake0123\"}", "FAKEfakeFAKEfakeFAKEfake0123"},
        {"{\"out\": \"a\\neyJhbGciOiJub25lIn0.eyJGQUtFIjp0cnVlfQ.FAKEsignatureFAKE\"}", "FAKEsignatureFAKE"},
        {"redirect?key%3Dsk-FAKEfakeFAKEfakeFAKEfake0123", "FAKEfakeFAKEfakeFAKEfake0123"},
        {"{\\\"refresh_token\\\": \\\"FAKEescapedOpaque123\\\"}", "FAKEescapedOpaque123"},
    };
    /** Non-JSON credential fields (R1-4): {text, secret, kept name}. */
    static final String[][] KEY_VALUES = {
        {"GH_TOKEN=FAKEghTokenOpaque0123", "FAKEghTokenOpaque0123", "GH_TOKEN="},
        {"client_secret=GOCSPX-FAKEcsOpaqueValue01", "GOCSPX-FAKEcsOpaqueValue01", "client_secret="},
        {"https://x.invalid/cb?state=s&token=FAKEqueryToken0123", "FAKEqueryToken0123", "token="},
        {"{'refresh_token': 'FAKEpythonRefresh0123'}", "FAKEpythonRefresh0123", "'refresh_token'"},
        {"refresh_token: FAKEyamlRefresh0123", "FAKEyamlRefresh0123", "refresh_token:"},
        {"x;access_token=FAKEsemicolonAccess01", "FAKEsemicolonAccess01", "access_token="},
        {"https://x.invalid/cb#access_token=FAKEfragmentAccess01&type=bearer", "FAKEfragmentAccess01", "access_token="},
        {"export OPENAI_API_KEY=FAKEenvApiKey012345", "FAKEenvApiKey012345", "OPENAI_API_KEY="},
        {"{\"clientSecret\":\"FAKEcamelClientSecret0123\"}", "FAKEcamelClientSecret0123", "\"clientSecret\""},
        // Pi's and OMP's own credential keys, Node's inspect form, and other common names (PR #22 review R5-1).
        {"{\"type\":\"oauth\",\"access\":\"FAKEpiAccessOpaque0123\",\"refresh\":\"FAKEpiRefreshOpaque0123\",\"expires\":1}", "FAKEpiRefreshOpaque0123", "\"refresh\""},
        {"{\"type\":\"oauth\",\"access\":\"FAKEpiAccessOpaque0123\",\"expires\":1}", "FAKEpiAccessOpaque0123", "\"access\""},
        {"{ refresh: 'FAKEnodeInspectRefresh0123', expires: 1 }", "FAKEnodeInspectRefresh0123", "refresh:"},
        {"authToken=FAKEauthTokenValue0123", "FAKEauthTokenValue0123", "authToken="},
        {"apiToken: FAKEapiTokenValue0123", "FAKEapiTokenValue0123", "apiToken:"},
        {"x-api-key: FAKExApiKeyValue0123", "FAKExApiKeyValue0123", "x-api-key:"},
        {"{\"secret\": \"FAKEplainSecretValue0123\"}", "FAKEplainSecretValue0123", "\"secret\""},
        {"password=FAKEpasswordValue0123", "FAKEpasswordValue0123", "password="},
        {"Authorization: Basic RkFLRWJhc2ljQXV0aDAxMjM0NQ==", "RkFLRWJhc2ljQXV0aDAxMjM0NQ", "Basic"},
    };
    /** Must pass through unchanged. */
    static final String[] KEEP = {
        "Open https://auth.openai.com/codex/device and enter the code ABCD-12345",
        "https://claude.ai/oauth/authorize?code=true&client_id=9d1c250a&response_type=code&code_challenge=Xy-z_0123456789abcdefABCDEF&state=st4t3",
        "https://accounts.google.com/o/oauth2/auth?code_challenge=AAAAAAAAAAAAAAAAAAAAAAAAAAAA&redirect_uri=http%3A%2F%2Flocalhost%3A51121%2Foauth-callback",
        "sha 4256e71a7c41cd4fdfbcd832727c21548b52b740 and 3f0c1b0d5d1b8f8c6b8f0e3c1a2b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d",
        "the risk-assessment-framework-for-everyone and task-sketches-for-the-weekend-2026",
        "/data/user/0/com.vokativ.phoneagent.authlab/files/harness/codex/work-20261018T072052Z-codex-run-script",
        "token usage: 4,148 tokens; \"token\": 12",
        "eyJ alone, and a.b.c",
        "max_tokens: 4096, input_tokens: 123456789, tokens used 3,589",
        "Open https://example.invalid/device?code=ABCD-EFGH to sign in",
        "\u001B[1mbold text\u001B[0m and 100%3D done",
        // Round C: quoted placeholders and variables after credential flags stay; a line about logging in stays.
        "tool --token \"$TOKEN\" --password '<password>' -u \"$USER:$PASS\"",
        "Please login first, then continue",
        // Fable analysis 2: look-alikes the new shapes must leave alone.
        "docker run -u 1000:1000 -p 8080:80 nginx", "curl -u $USER:$PASS https://x.invalid/", "ssh -p 2222 bob@host.invalid",
        "docker login -u bob --password-stdin registry.invalid", "gh auth login --with-token < token.txt", "--token-file /path/to/file --api-key-file key.txt",
        "Authorization: Digest username=\"bob\", realm=\"x\"", "curl -H 'Authorization: Bearer <token>' https://x.invalid/", "curl -H \"Authorization: Bearer $OPENAI_API_KEY\" https://x.invalid/",
        "https://github.com/org/repo and redis://localhost:6379/0 and http://user@host/", "git@github.com:org/repo.git", "mongodb://localhost:27017/db", "DATABASE_URL=postgres://localhost/app",
        "ssh_key: ~/.ssh/id_rsa", "client_key: /etc/ssl/key.pem", "{\"private_key_id\": \"abc123def456abc123def456\"}", "{\"type\":\"api\",\"key\":\"abc\"}",
        "{\"token_type\": \"Bearer\", \"expires_in\": 3600}", "scope=org%3Acreate_api_key%20user%3Aprofile", "the token-bucket-limiter and keyword=search_query_text",
        "https://auth.openai.com/oauth/authorize?response_type=code&client_id=app_EMoamEEZ73f0CkXaXp7hrann&redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback&scope=openid%20profile%20email%20offline_access&code_challenge=FAKEchallenge0123456789abcdefghijklmnopqrstuvwxyz&code_challenge_method=S256&id_token_add_organizations=true&codex_cli_simplified_flow=true&state=FAKEstate0123456789",
    };

    public static void main(String[] args) {
        runAll();
        for (String timing : TIMINGS) System.out.println("time " + timing);
        for (String name : FAILED) System.out.println("FAIL " + name);
        System.out.println(checks - failures + "/" + checks + " checks passed");
        System.exit(failures == 0 ? 0 : 1);
    }

    /**
     * Runs every check; returns {passed, total}, with the names of failed checks in failed(). Also run inside the APK
     * (action=redactortest), because Android's java.util.regex is ICU, not HotSpot's engine (PR #22 review R5-4).
     */
    static synchronized int[] runAll() {
        checks = 0;
        failures = 0;
        FAILED.clear();
        TIMINGS.clear();
        checkAll();
        return new int[] {checks - failures, checks};
    }

    static synchronized java.util.List<String> failed() { return new java.util.ArrayList<>(FAILED); }

    /** The long-run timings of the last runAll(), for the device report. */
    static synchronized java.util.List<String> timings() { return new java.util.ArrayList<>(TIMINGS); }

    private static String repeat(String part, int times) {
        StringBuilder text = new StringBuilder(part.length() * times);
        for (int i = 0; i < times; i++) text.append(part);
        return text.toString();
    }

    private static java.lang.reflect.Method cpuClock;
    private static Object cpuClockTarget;
    private static boolean cpuClockLooked;

    /**
     * CPU time of the calling thread in nanoseconds, so a timing guard measures the work the redactor does and not how
     * long a loaded machine took to schedule it (several test runs share the workstation's CPUs). Reflection, because
     * the APK compiles this class against android.jar, which has no java.lang.management: HotSpot answers with
     * ThreadMXBean.getCurrentThreadCpuTime(), Android with Debug.threadCpuTimeNanos(). Neither: wall time.
     */
    private static long cpuNanos() {
        if (!cpuClockLooked) {
            cpuClockLooked = true;
            try {
                Object bean = Class.forName("java.lang.management.ManagementFactory").getMethod("getThreadMXBean").invoke(null);
                Class<?> type = Class.forName("java.lang.management.ThreadMXBean");
                if (Boolean.TRUE.equals(type.getMethod("isCurrentThreadCpuTimeSupported").invoke(bean))) {
                    cpuClock = type.getMethod("getCurrentThreadCpuTime");
                    cpuClockTarget = bean;
                }
            } catch (ReflectiveOperationException | RuntimeException | LinkageError notThere) { /* not a JVM with management */ }
            if (cpuClock == null) {
                try {
                    cpuClock = Class.forName("android.os.Debug").getMethod("threadCpuTimeNanos");
                    cpuClockTarget = null;
                } catch (ReflectiveOperationException | RuntimeException | LinkageError notThere) { cpuClock = null; }
            }
        }
        if (cpuClock != null) {
            try {
                long nanos = ((Number) cpuClock.invoke(cpuClockTarget)).longValue();
                if (nanos >= 0) return nanos;
            } catch (ReflectiveOperationException | RuntimeException notNow) { /* fall through */ }
        }
        return System.nanoTime();
    }

    private static void checkAll() {
        for (String secret : SECRETS) {
            String text = "before " + secret + " after";
            String out = Redactor.redact(text);
            check("token masked: " + secret.substring(0, 8), !out.contains(secret) && out.startsWith("before ") && out.endsWith(" after"));
        }
        for (String[] field : FIELDS) {
            String out = Redactor.redact(field[0]);
            check("field masked: " + field[2], !out.contains(field[1]) && out.contains(field[2]) && out.contains("<redacted>"));
        }
        for (String[] escaped : ESCAPED) {
            String out = Redactor.redact(escaped[0]);
            check("escaped masked: " + escaped[1].substring(0, 10), !out.contains(escaped[1]) && out.contains("<redacted>"));
        }
        for (String[] field : KEY_VALUES) {
            String out = Redactor.redact(field[0]);
            check("key=value masked: " + field[2], !out.contains(field[1]) && out.contains(field[2]) && out.contains("<redacted>"));
        }
        for (String keep : KEEP) check("kept: " + keep.substring(0, Math.min(30, keep.length())), Redactor.redact(keep).equals(keep));

        // Bytes outside ASCII pass through unchanged, including invalid UTF-8.
        byte[] binary = {(byte) 0xff, (byte) 0xfe, 'a', (byte) 0xc3, (byte) 0xa9, '\n'};
        check("bytes preserved", java.util.Arrays.equals(Redactor.redact(binary), binary));

        // Streaming: any split of the input gives the same result as redacting it whole.
        StringBuilder sample = new StringBuilder();
        for (String secret : SECRETS) sample.append("line with ").append(secret).append(" in it\n");
        for (String[] field : FIELDS) sample.append(field[0]).append('\n');
        for (String[] escaped : ESCAPED) sample.append(escaped[0]).append('\n');
        for (String[] field : KEY_VALUES) sample.append(field[0]).append('\n');
        sample.append("trailing prompt without newline ").append(SECRETS[0]);
        byte[] input = sample.toString().getBytes(StandardCharsets.ISO_8859_1);
        // Since round 5 the stream masks a credential that reaches a line end, and the start of the next line; so the
        // reference is the stream's own output without splits, which no split may change.
        byte[] whole = stream(input, new int[0]);
        boolean everySplit = true;
        for (int cut = 0; cut <= input.length; cut++) everySplit &= java.util.Arrays.equals(stream(input, new int[] {cut}), whole);
        check("every single split", everySplit);
        Random random = new Random(18);
        boolean randomSplits = true;
        for (int round = 0; round < 500; round++) {
            int[] cuts = new int[1 + random.nextInt(20)];
            for (int i = 0; i < cuts.length; i++) cuts[i] = random.nextInt(input.length + 1);
            java.util.Arrays.sort(cuts);
            randomSplits &= java.util.Arrays.equals(stream(input, cuts), whole);
        }
        check("500 random multi-splits", randomSplits);

        // A pause in the middle of a token must neither store nor show it (R1-2; since round 3, a pause only shows a
        // preview): at every cut, the preview taken at the pause and everything stored afterwards.
        boolean idleSplits = true;
        String failedAt = "";
        for (int cut = 1; cut < input.length; cut++) {
            String stored = streamWithPause(input, cut);
            for (String secret : SECRETS) if (containsWindow(stored, secret.substring(secret.indexOf("FAKE")), 12)) { idleSplits = false; failedAt = cut + ": " + secret; }
            for (String[] field : FIELDS) if (containsWindow(stored, field[1], 12)) { idleSplits = false; failedAt = cut + ": " + field[1]; }
            for (String[] escaped : ESCAPED) if (containsWindow(stored, escaped[1], 12)) { idleSplits = false; failedAt = cut + ": " + escaped[1]; }
            for (String[] field : KEY_VALUES) if (containsWindow(stored, field[1], 12)) { idleSplits = false; failedAt = cut + ": " + field[1]; }
        }
        check("pause mid-token never stores it " + failedAt, idleSplits);

        // PR #22 review round 2. A credential longer than the look-back window, paused at many points (R2-1).
        StringBuilder longJwt = new StringBuilder("eyJhbGciOiJub25lIn0.eyJ");
        java.util.Random fill = new java.util.Random(22);
        String alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
        for (int i = 0; i < 6000; i++) longJwt.append(alphabet.charAt(fill.nextInt(alphabet.length())));
        longJwt.append(".FAKEsignatureOfALongJwt0123456789");
        StringBuilder longValue = new StringBuilder();
        for (int i = 0; i < 6000; i++) longValue.append(alphabet.charAt(fill.nextInt(alphabet.length())));
        String[] longInputs = {"jwt: " + longJwt + " done\n", "access_token=" + longValue + "&x=1\n"};
        String[] longSecrets = {longJwt.toString(), longValue.toString()};
        boolean longSplits = true;
        for (int k = 0; k < longInputs.length; k++) {
            byte[] in = longInputs[k].getBytes(StandardCharsets.ISO_8859_1);
            for (int cut = 1; cut < in.length; cut += 97) {
                String stored = streamWithPause(in, cut);
                if (containsWindow(stored, longSecrets[k], 12)) { longSplits = false; failedAt = k + "@" + cut; }
            }
        }
        check("long credential paused anywhere " + failedAt, longSplits);

        // A line past the hold limit that is one long credential, fed in 1000-byte reads: masked, and its continuation too.
        StringBuilder huge = new StringBuilder("refresh_token=");
        for (int i = 0; i < 40000; i++) huge.append(alphabet.charAt(fill.nextInt(alphabet.length())));
        String hugeValue = huge.substring("refresh_token=".length());
        huge.append(" end\n");
        byte[] hugeBytes = huge.toString().getBytes(StandardCharsets.ISO_8859_1);
        Redactor.Stream hugeStream = new Redactor.Stream();
        ByteArrayOutputStream hugeOut = new ByteArrayOutputStream();
        for (int from = 0; from < hugeBytes.length; from += 1000) {
            int n = Math.min(1000, hugeBytes.length - from);
            byte[] part = hugeStream.feed(java.util.Arrays.copyOfRange(hugeBytes, from, from + n), n);
            hugeOut.write(part, 0, part.length);
        }
        byte[] hugeRest = hugeStream.finish();
        hugeOut.write(hugeRest, 0, hugeRest.length);
        String hugeStored = new String(hugeOut.toByteArray(), StandardCharsets.ISO_8859_1);
        check("credential past the hold limit stays masked", !containsWindow(hugeStored, hugeValue, 12) && hugeStored.endsWith(" end\n"));

        // A field whose value comes after a newline, cut at every byte, with and without a pause (R2-2).
        String[] multiline = {"{\"refresh_token\":\n \"FAKEopaqueAfterNewline0123456789\"}\n",
            "{\"refresh_token\"\n:\n\"FAKEopaqueAfterNewline0123456789\"}\n", "Authorization: Bearer\n FAKEbearerAfterNewline0123\n"};
        String[] multilineSecrets = {"FAKEopaqueAfterNewline0123456789", "FAKEopaqueAfterNewline0123456789", "FAKEbearerAfterNewline0123"};
        boolean newlineSplits = true;
        for (int k = 0; k < multiline.length; k++) {
            byte[] in = multiline[k].getBytes(StandardCharsets.ISO_8859_1);
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), multilineSecrets[k], 12)) { newlineSplits = false; failedAt = k + "@" + cut + " paused"; }
                if (containsWindow(new String(stream(in, new int[] {cut}), StandardCharsets.ISO_8859_1), multilineSecrets[k], 12)) { newlineSplits = false; failedAt = k + "@" + cut; }
            }
        }
        check("field split across lines " + failedAt, newlineSplits);

        // PR #22 review round 3. A long credential in a URL, paused at many points (R3-1).
        StringBuilder urlValue = new StringBuilder();
        for (int i = 0; i < 6000; i++) urlValue.append('Z');
        byte[] urlLine = ("https://example.test/?access_token=" + urlValue + "&x=1\n").getBytes(StandardCharsets.ISO_8859_1);
        boolean urlSplits = true;
        for (int cut = 1; cut < urlLine.length; cut += 89)
            if (streamWithPause(urlLine, cut).contains("ZZZZZZZZZZZZ")) { urlSplits = false; failedAt = "url@" + cut; }
        check("long URL credential paused anywhere " + failedAt, urlSplits);

        // The same past the hold limit, in 64 KB reads: the forced release masks the value and its continuation.
        StringBuilder hugeUrl = new StringBuilder("https://example.test/?access_token=");
        for (int i = 0; i < Redactor.HOLD_LIMIT + 300_000; i++) hugeUrl.append('Z');
        hugeUrl.append("&x=1 end\n");
        String hugeUrlStored = streamInReads(hugeUrl.toString().getBytes(StandardCharsets.ISO_8859_1), 65536);
        check("URL credential past the hold limit stays masked", !hugeUrlStored.contains("ZZZZZZZZZZZZ") && hugeUrlStored.endsWith("&x=1 end\n"));

        // A forced release that ends in "Bearer": the value on the next line, after a pause, is masked (R3-2).
        StringBuilder filler = new StringBuilder();
        for (int i = 0; i < Redactor.HOLD_LIMIT + 10; i++) filler.append(i % 50 == 49 ? ' ' : 'f');
        String bearerTail = filler + " Authorization: Bearer";
        Redactor.Stream awaiting = new Redactor.Stream();
        ByteArrayOutputStream awaitingOut = new ByteArrayOutputStream();
        byte[] first = bearerTail.getBytes(StandardCharsets.ISO_8859_1);
        byte[] part1 = awaiting.feed(first, first.length);
        awaitingOut.write(part1, 0, part1.length);
        byte[] shown = awaiting.preview();
        awaitingOut.write(shown, 0, shown.length);
        byte[] second = "\n  FAKEbearerAfterForced0123456789\n".getBytes(StandardCharsets.ISO_8859_1);
        byte[] part2 = awaiting.feed(second, second.length);
        awaitingOut.write(part2, 0, part2.length);
        byte[] part3 = awaiting.finish();
        awaitingOut.write(part3, 0, part3.length);
        check("Bearer value after a forced release stays masked",
            !new String(awaitingOut.toByteArray(), StandardCharsets.ISO_8859_1).contains("FAKEbearerAfterForced"));

        // A Bearer header and its value on the next line, with a pause and a preview between them (R3-2).
        byte[] bearerLines = "Authorization: Bearer\n opaqueCredentialValue0123456789\n".getBytes(StandardCharsets.ISO_8859_1);
        boolean bearerSplits = true;
        for (int cut = 1; cut < bearerLines.length; cut++)
            if (containsWindow(streamWithPause(bearerLines, cut), "opaqueCredentialValue0123456789", 12)) { bearerSplits = false; failedAt = "bearer@" + cut; }
        check("Bearer value on the next line, paused anywhere " + failedAt, bearerSplits);

        // PR #22 review round 4. More than 256 bytes of whitespace between a field's name and its value (R4-1), and
        // fields coloured with ANSI sequences inside their syntax (R4-2), whole and cut at every byte.
        StringBuilder gap = new StringBuilder("{\"refresh_token\":");
        for (int i = 0; i < 300; i++) gap.append(' ');
        gap.append("\n \"FAKEopaqueAfterLongGap0123456789\"}\n");
        String[][] round4 = {
            {gap.toString(), "FAKEopaqueAfterLongGap0123456789"},
            {"\u001B[34m\"refresh_token\"\u001B[0m: \u001B[32m\"FAKEcolouredJsonValue0123456789\"\u001B[0m\n", "FAKEcolouredJsonValue0123456789"},
            {"\u001B[33mGH_TOKEN\u001B[0m=FAKEcolouredEnvValue0123\n", "FAKEcolouredEnvValue0123"},
            {"Authorization: \u001B[1mBearer\u001B[0m FAKEcolouredBearerValue0123\n", "FAKEcolouredBearerValue0123"},
        };
        boolean round4Splits = true;
        for (String[] item : round4) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            if (containsWindow(Redactor.redact(item[0]), item[1], 12)) { round4Splits = false; failedAt = "whole: " + item[1]; }
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), item[1], 12)) { round4Splits = false; failedAt = cut + " paused: " + item[1]; }
                if (containsWindow(new String(stream(in, new int[] {cut}), StandardCharsets.ISO_8859_1), item[1], 12)) { round4Splits = false; failedAt = cut + ": " + item[1]; }
            }
        }
        check("long gaps and coloured fields " + failedAt, round4Splits);

        // A forced release cut inside a value that goes on with a colon (R4-3).
        StringBuilder colonFiller = new StringBuilder();
        for (int i = 0; i < Redactor.HOLD_LIMIT + 10; i++) colonFiller.append(i % 50 == 49 ? ' ' : 'f');
        byte[] colonFirst = (colonFiller + " api_key=opaquePrefixPart0123456789").getBytes(StandardCharsets.ISO_8859_1);
        byte[] colonSecond = ":opaqueSuffixPart9876543210 after\n".getBytes(StandardCharsets.ISO_8859_1);
        Redactor.Stream colonStream = new Redactor.Stream();
        ByteArrayOutputStream colonOut = new ByteArrayOutputStream();
        byte[] c1 = colonStream.feed(colonFirst, colonFirst.length), c2 = colonStream.feed(colonSecond, colonSecond.length), c3 = colonStream.finish();
        colonOut.write(c1, 0, c1.length);
        colonOut.write(c2, 0, c2.length);
        colonOut.write(c3, 0, c3.length);
        String colonStored = new String(colonOut.toByteArray(), StandardCharsets.ISO_8859_1);
        check("forced release continues through a colon", !colonStored.contains("opaquePrefixPart") && !colonStored.contains("opaqueSuffixPart")
            && colonStored.endsWith(" after\n"));

        // The preview changes without anything stored, and the change counter says so (R4-4).
        Redactor.Stream counter = new Redactor.Stream();
        byte[] half = "Open https://example.invalid/dev".getBytes(StandardCharsets.ISO_8859_1);
        int before = counter.changes();
        counter.feed(half, half.length);
        check("feeds counted for the preview refresh", counter.changes() == before + 1 && counter.holding());

        // PR #22 review round 5. Long gaps after a field name must not overflow the regex stack (R5-2): on a thread
        // with a 256 KB stack, about what an Android thread has.
        final boolean[] gapsOk = {false};
        Thread small = new Thread(null, new Runnable() { public void run() {
            StringBuilder spaces = new StringBuilder("x token"), crlf = new StringBuilder("token"), ansi = new StringBuilder("Bearer");
            for (int i = 0; i < 100_000; i++) spaces.append(' ');
            for (int i = 0; i < 50_000; i++) crlf.append("\r\n");
            for (int i = 0; i < 20_000; i++) ansi.append("\u001B[0m");
            boolean ok = true;
            for (String text : new String[] {spaces + "\n", crlf.toString(), ansi + " FAKEansiGapValue0123\n"}) {
                ok &= !Redactor.redact(text).startsWith(Redactor.WITHHELD);
                String stored = new String(stream(text.getBytes(StandardCharsets.ISO_8859_1), new int[] {text.length() / 2}), StandardCharsets.ISO_8859_1);
                ok &= !stored.contains("FAKEansiGapValue");
                ok &= Redactor.previewOf(text.getBytes(StandardCharsets.ISO_8859_1), false) != null;
            }
            gapsOk[0] = ok;
        } }, "small-stack", 256 * 1024);
        small.start();
        try { small.join(); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
        check("long gaps on a small stack", gapsOk[0]);

        // A token hard-wrapped across lines, a JWT wrapped before its second dot, a \r redraw (R5-3).
        String[][] wrapped = {
            {"key sk-ant-oat01-FAKEw\nrapTailFAKEwrapTailPart0123456789\nnext\n", "FAKEwrapTailPart"},
            {"jwt eyJhbGciOiJub25lIn0.eyJGQUtFIjp\n0cnVlfQ.FAKEsigWrapped0123456789\nnext\n", "FAKEsigWrapped"},
            {"eyJhbGciOiJub25lIn0.eyJGQUtFIjp0cnVlfQ.\reyJhbGciOiJub25lIn0.eyJGQUtFIjp0cnVlfQ.FAKEsigRedraw0123\n", "FAKEsigRedraw"},
        };
        boolean wrapsMasked = true;
        for (String[] item : wrapped) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            for (int cut = 0; cut < in.length; cut++) {
                String stored = new String(stream(in, cut == 0 ? new int[0] : new int[] {cut}), StandardCharsets.ISO_8859_1);
                if (stored.contains(item[1]) || stored.contains("eyJGQUtFIjp0")) { wrapsMasked = false; failedAt = cut + ": " + item[1]; }
            }
        }
        check("wrapped and redrawn tokens " + failedAt, wrapsMasked);
        // Consecutive lines that each end in a complete token keep their first words (record ids on the tablet).
        String consecutive = "L01 anthropic sk-ant-oat01-FAKEconsecutiveOne01234567\nL02 openai sk-proj-FAKEconsecutiveTwo0123456789\nL03 done\n";
        String consecutiveOut = new String(stream(consecutive.getBytes(StandardCharsets.ISO_8859_1), new int[0]), StandardCharsets.ISO_8859_1);
        check("lines after complete tokens keep their first word",
            consecutiveOut.equals("L01 anthropic <redacted>\nL02 openai <redacted>\nL03 done\n"));
        check("a plain word at a line end is kept", new String(stream("Option A\nthe end\n".getBytes(StandardCharsets.ISO_8859_1), new int[0]),
            StandardCharsets.ISO_8859_1).equals("Option A\nthe end\n"));

        // The stream counts only the masks it adds, not a "<redacted>" already in the output (R5-6).
        Redactor.Stream counting = new Redactor.Stream();
        byte[] typed = "L01 anthropic sk-ant-oat01-<redacted>\n".getBytes(StandardCharsets.ISO_8859_1);
        byte[] real = "L02 openai sk-proj-FAKEcountedToken0123456789\n".getBytes(StandardCharsets.ISO_8859_1);
        counting.feed(typed, typed.length);
        int afterTyped = counting.redactions();
        counting.feed(real, real.length);
        check("mask counter ignores typed masks", afterTyped == 0 && counting.redactions() == 1);

        // Fable analysis 1 (inputs from its Attack and Attack2 harnesses): escapes the redactor did not know, a field
        // name before long padding and an escape, a credential cut off at the end after an escape, markdown, double
        // escaping, Pi's own auth.json. Whole, at every cut with and without a preview, and ended right after every cut.
        String esc = "\u001B";
        StringBuilder pad = new StringBuilder();
        for (int i = 0; i < 300; i++) pad.append(' ');
        StringBuilder erase = new StringBuilder(), hide = new StringBuilder();
        for (int i = 0; i < 100; i++) erase.append(esc).append("[K");
        for (int i = 0; i < 60; i++) hide.append(esc).append("[?25l");
        String[][] fable = {
            {"{\"refresh_token\":" + pad + esc + "[K\n \"FAKEafterPaddingErase0123\"}\n", "FAKEafterPaddingErase0123"},
            {"{\"refresh_token\":" + erase + "\n \"FAKEafterEraseRun01234\"}\n", "FAKEafterEraseRun01234"},
            {"{\"refresh_token\":" + hide + "\n \"FAKEafterCursorHide0123\"}\n", "FAKEafterCursorHide0123"},
            {"Authorization: Bearer" + erase + "\n FAKEbearerAfterErase01234\n", "FAKEbearerAfterErase01234"},
            {"{\"refresh_token\":" + pad + esc + "[K\r\n \"FAKEafterCrlfErase0123\"}\r\n", "FAKEafterCrlfErase0123"},
            {"{\"refresh_token\":\n" + erase + "\n\"FAKEafterBlankErase0123\"}\n", "FAKEafterBlankErase0123"},
            {esc + "[1m\"refresh_token\"" + esc + "(B" + esc + "[m: \"FAKEafterSgr0Value0123\"\n", "FAKEafterSgr0Value0123"},
            {"GH_TOKEN=" + esc + "]0;title\u0007 FAKEafterOscTitle01234\n", "FAKEafterOscTitle01234"},
            {esc + "[1 qsk-proj-FAKEafterCursorShape0123\n", "FAKEafterCursorShape0123"},
            {esc + "(Bsk-proj-FAKEafterCharsetSelect012\n", "FAKEafterCharsetSelect012"},
            {esc + "[4:3m\"refresh_token\"" + esc + "[4:0m: \"FAKEafterUndercurl01234\"\n", "FAKEafterUndercurl01234"},
            {"Authorization: Bearer" + esc + "7" + esc + "8 FAKEafterSaveRestore0123\n", "FAKEafterSaveRestore0123"},
            {"- `refresh_token`: `FAKEmarkdownBackticks0123`\n", "FAKEmarkdownBackticks0123"},
            {"**GH_TOKEN**=FAKEmarkdownBold01234\n", "FAKEmarkdownBold01234"},
            {"Authorization: **Bearer** `FAKEmarkdownBearer01234`\n", "FAKEmarkdownBearer01234"},
            {"{\"body\": \"{\\\\\\\"refresh_token\\\\\\\": \\\\\\\"FAKEdoubleEscaped01234\\\\\\\"}\"}\n", "FAKEdoubleEscaped01234"},
            {"{\"openai-codex\": {\"type\": \"oauth\", \"refresh\": \"rt_FAKEpiRefreshRt0123\", \"access\": \"FAKEpiAccessShape0123\"}}\n", "FAKEpiRefreshRt0123"},
            {esc + "[1msk-ant-FAKEfakeFAKEfak", "FAKEfakeFAKEfak"},
            {"Authorization: " + esc + "[1mBearer FAKEfakeFAKEf", "FAKEfakeFAKEf"},
        };
        boolean fableOk = true;
        for (String[] item : fable) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            String secret = item[1];
            if (containsWindow(new String(stream(in, new int[0]), StandardCharsets.ISO_8859_1), secret, 12)) { fableOk = false; failedAt = "whole: " + secret; }
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), secret, 12)) { fableOk = false; failedAt = cut + " paused: " + secret; }
                if (containsWindow(new String(stream(in, new int[] {cut}), StandardCharsets.ISO_8859_1), secret, 12)) { fableOk = false; failedAt = cut + ": " + secret; }
                Redactor.Stream ended = new Redactor.Stream();
                byte[] a = ended.feed(java.util.Arrays.copyOf(in, cut), cut), b = ended.preview(), e = ended.finish();
                String stored = new String(a, StandardCharsets.ISO_8859_1) + new String(b, StandardCharsets.ISO_8859_1) + new String(e, StandardCharsets.ISO_8859_1);
                if (containsWindow(stored, secret, 12)) { fableOk = false; failedAt = cut + " ended: " + secret; }
            }
        }
        check("Fable analysis 1 inputs " + failedAt, fableOk);

        // PR #22 review round A: a credential in an OSC 8 hyperlink target (A-1), a quoted value with an apostrophe,
        // a backtick or an escaped quote inside (A-2), an alphabetic Basic credential in a header object (A-3).
        String[][] roundA = {
            {esc + "]8;;https://example.invalid/?access_token=FAKEoscTargetToken0123456789" + esc + "\\Open" + esc + "]8;;" + esc + "\\ the link\n", "FAKEoscTargetToken0123456789"},
            {esc + "]8;;https://example.invalid/cb#refresh_token=FAKEoscFragmentToken012345\u0007here" + esc + "]8;;\u0007\n", "FAKEoscFragmentToken012345"},
            {"{\"password\":\"abc'FAKEpasswordSuffix0123456789\"}\n", "FAKEpasswordSuffix0123456789"},
            {"{\"client_secret\": \"x`FAKEbacktickInside0123456789\"}\n", "FAKEbacktickInside0123456789"},
            {"{\"api_key\": \"ab\\\"FAKEescapedQuoteInside01234\"}\n", "FAKEescapedQuoteInside01234"},
            {"{'password': 'it\\'s FAKEpythonEscaped0123456789'}\n", "FAKEpythonEscaped0123456789"},
            {"{\"Authorization\":\"Basic dXNlcjpwYXNzRkFLRWFscGhh\"}\n", "dXNlcjpwYXNzRkFLRWFscGhh"},
            {"Proxy-Authorization: Basic RkFLRWFscGhhYmV0aWNPbmx5\n", "RkFLRWFscGhhYmV0aWNPbmx5"},
        };
        boolean roundAOk = true;
        for (String[] item : roundA) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            String secret = item[1];
            if (containsWindow(Redactor.redact(item[0]), secret, 12)) { roundAOk = false; failedAt = "whole: " + secret; }
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), secret, 12)) { roundAOk = false; failedAt = cut + " paused: " + secret; }
                Redactor.Stream ended = new Redactor.Stream();
                byte[] a = ended.feed(java.util.Arrays.copyOf(in, cut), cut), b = ended.preview(), e = ended.finish();
                if (containsWindow(new String(a, StandardCharsets.ISO_8859_1) + new String(b, StandardCharsets.ISO_8859_1)
                    + new String(e, StandardCharsets.ISO_8859_1), secret, 12)) { roundAOk = false; failedAt = cut + " ended: " + secret; }
            }
        }
        check("round A inputs " + failedAt, roundAOk);

        // PR #22 review round B: quoted values after unquoted names (B-1), basic in any case (B-2), CRLF after an
        // incomplete token (B-3); whole, every cut with a pause, ended after every cut.
        String[][] roundB = {
            {"PASSWORD=\"correct horse battery staple\"\n", "horse battery staple"},
            {"password: \"correct horse battery staple\"\n", "horse battery staple"},
            {"client_secret=\"x'FAKEpasswordSuffix0123456789\"\n", "FAKEpasswordSuffix0123456789"},
            {"  password: 'FAKEsingleQuotedYaml01234'\n", "FAKEsingleQuotedYaml01234"},
            {"Authorization: basic dXNlcjpwYXNzRkFLRWFscGhh\r\n", "dXNlcjpwYXNzRkFLRWFscGhh"},
            {"proxy-authorization: BASIC RkFLRWFscGhhYmV0aWNPbmx5\n", "RkFLRWFscGhhYmV0aWNPbmx5"},
            {"curl sent: basic RkFLRWJhc2ljQXV0aDAxMjM0NQ==\n", "RkFLRWJhc2ljQXV0aDAxMjM0NQ"},
            {"key sk-ant-oat01-FAKEw\r\nrapTailFAKEwrapTailPart0123456789\r\nnext\r\n", "FAKEwrapTailPart0123456789"},
            {"jwt eyJhbGciOiJub25lIn0.eyJGQUtFIjp\r\n0cnVlfQ.FAKEsigWrappedCrlf0123456789\r\n", "FAKEsigWrappedCrlf0123456789"},
        };
        boolean roundBOk = true;
        for (String[] item : roundB) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            String secret = item[1];
            // Whole: through the stream unsplit (only the stream sees across line ends; session output always goes through it).
            if (containsWindow(new String(stream(in, new int[0]), StandardCharsets.ISO_8859_1), secret, 12)) { roundBOk = false; failedAt = "whole: " + secret; }
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), secret, 12)) { roundBOk = false; failedAt = cut + " paused: " + secret; }
                if (containsWindow(new String(stream(in, new int[] {cut}), StandardCharsets.ISO_8859_1), secret, 12)) { roundBOk = false; failedAt = cut + ": " + secret; }
                Redactor.Stream ended = new Redactor.Stream();
                byte[] a = ended.feed(java.util.Arrays.copyOf(in, cut), cut), b = ended.preview(), e = ended.finish();
                if (containsWindow(new String(a, StandardCharsets.ISO_8859_1) + new String(b, StandardCharsets.ISO_8859_1)
                    + new String(e, StandardCharsets.ISO_8859_1), secret, 12)) { roundBOk = false; failedAt = cut + " ended: " + secret; }
            }
        }
        check("round B inputs " + failedAt, roundBOk);
        // Fable analysis 2 (head a9ab670): one input per shape it found missing (secret names ending in _KEY, URL userinfo,
        // command-line flags, XML elements, PEM blocks, other Authorization schemes, => and %3D separators, short quoted
        // values, OMP's api key, Rust Some(...), .netrc, more token prefixes). Whole, every cut with a pause, ended after
        // every cut.
        String[][] fable2 = {
            {"export AWS_SECRET_ACCESS_KEY=FAKEwJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY\n", "FAKEwJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"},
            {"SECRET_KEY=FAKEdjangoSecretKey0123456789abcdef\n", "FAKEdjangoSecretKey0123456789abcdef"},
            {"[default]\naws_access_key_id = AKIAFAKEEXAMPLE12345\naws_secret_access_key = FAKEwJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY\n", "FAKEwJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"},
            {"{\n  \"type\": \"service_account\",\n  \"private_key\": \"-----BEGIN PRIVATE KEY-----\\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCFAKEsaKey0123456789\\n-----END PRIVATE KEY-----\\n\",\n  \"client_email\": \"x@y.iam.gserviceaccount.com\"\n}\n", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCFAKEsaKey0123456789"},
            {"-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZWQy\nNTUxOQAAACBFAKEpemLineTwo0123456789abcdefghijklmnopqrstuvwxyz0123456789\n-----END OPENSSH PRIVATE KEY-----\nnext\n", "NTUxOQAAACBFAKEpemLineTwo0123456789"},
            {"private_key: |\n  -----BEGIN RSA PRIVATE KEY-----\n  MIIEFAKEindentedPem0123456789abcdef\n  FAKEindentedPemLine2_0123456789abcdef\n  -----END RSA PRIVATE KEY-----\nnext: value\n", "FAKEindentedPemLine2_0123456789abcdef"},
            {"DATABASE_URL=postgres://app:FAKEdbPassword0123456@db.example.invalid:5432/app\n", "FAKEdbPassword0123456"},
            {"redis://:FAKEredisPass0123456789@cache.invalid:6379\n", "FAKEredisPass0123456789"},
            {"https://oauth2:glpat-FAKEgitlabClone0123@gitlab.com/o/r.git\n", "FAKEgitlabClone0123"},
            {esc + "]8;;https://bob:FAKEoscUserinfo0123456789@host.invalid/" + esc + "\\open" + esc + "]8;;" + esc + "\\\n", "FAKEoscUserinfo0123456789"},
            {"+ curl -u admin:FAKEcurlPassword0123 https://api.example.invalid/\n", "FAKEcurlPassword0123"},
            {"http -a bob:FAKEhttpieAuth0123456789 GET https://api.example.invalid/\n", "FAKEhttpieAuth0123456789"},
            {"curl --oauth2-bearer FAKEoauth2Bearer0123456789 https://api.example.invalid/\n", "FAKEoauth2Bearer0123456789"},
            {"glab auth login --token FAKEflagSpaceToken0123456789\n", "FAKEflagSpaceToken0123456789"},
            {"mysql --user=root --password FAKEflagPassword0123456789\n", "FAKEflagPassword0123456789"},
            {"<servers>\n  <server>\n    <id>central</id>\n    <username>bob</username>\n    <password>FAKEmavenPassword0123456789</password>\n  </server>\n</servers>\n", "FAKEmavenPassword0123456789"},
            {"Authorization: Token FAKEdrfToken0123456789abcdef\n", "FAKEdrfToken0123456789abcdef"},
            {"Authorization: Bot FAKEdiscordBot0123456789.abcdef.FAKEdiscordSig0123\n", "FAKEdiscordBot0123456789"},
            {"{\"access_token\"=>\"FAKErubyRocket0123456789\", \"expires_in\"=>3600}\n", "FAKErubyRocket0123456789"},
            {"['password' => 'FAKEphpArrow0123456789']\n", "FAKEphpArrow0123456789"},
            {"redirect_uri=https%3A%2F%2Fx.invalid%2Fcb%3Faccess_token%3DFAKEencodedToken0123456789%26x%3D1\n", "FAKEencodedToken0123456789"},
            {"{\"password\": \"short1\"}\n", "short1"},
            {"{'password': 'hunter2'}\n", "hunter2"},
            {"{\"openai\":{\"type\":\"api\",\"key\":\"FAKEompOpaqueKey0123456789\"}}\n", "FAKEompOpaqueKey0123456789"},
            {"Config { token: Some(\"FAKErustSomeOpaque0123456789\") }\n", "FAKErustSomeOpaque0123456789"},
            {"machine api.example.invalid login bob password FAKEnetrcPassword0123456789\n", "FAKEnetrcPassword0123456789"},
            {"$ npm config get //registry.npmjs.org/:_authToken\nnpm_FAKEnpmBare0123456789abcdefghijklmn\n", "FAKEnpmBare0123456789"},
            {"glpat-FAKEglpatBare0123456 xoxb-0123456789012-0123456789012-FAKExoxbBare0123456789ab hf_FAKEhfBare0123456789abcdefghijkl\n", "FAKExoxbBare0123456789ab"},
            {"token                hvs.FAKEvaultToken0123456789abcdef\n", "FAKEvaultToken0123456789"},
            {"exec\n    bash -lc 'export AWS_SECRET_ACCESS_KEY=FAKEcodexEcho0123456789 && aws s3 ls' in /work\n", "FAKEcodexEcho0123456789"},
        };
        boolean fable2Ok = true;
        for (String[] item : fable2) {
            byte[] in = item[0].getBytes(StandardCharsets.ISO_8859_1);
            String secret = item[1];
            if (containsWindow(new String(stream(in, new int[0]), StandardCharsets.ISO_8859_1), secret, 12)) { fable2Ok = false; failedAt = "whole: " + secret; }
            for (int cut = 1; cut < in.length; cut++) {
                if (containsWindow(streamWithPause(in, cut), secret, 12)) { fable2Ok = false; failedAt = cut + " paused: " + secret; }
                Redactor.Stream ended = new Redactor.Stream();
                byte[] a = ended.feed(java.util.Arrays.copyOf(in, cut), cut), b = ended.preview(), e = ended.finish();
                if (containsWindow(new String(a, StandardCharsets.ISO_8859_1) + new String(b, StandardCharsets.ISO_8859_1)
                    + new String(e, StandardCharsets.ISO_8859_1), secret, 12)) { fable2Ok = false; failedAt = cut + " ended: " + secret; }
            }
        }
        check("Fable analysis 2 inputs " + failedAt, fable2Ok);
        // PR #22 review round C: multi-line XML and .netrc (C-1), quoted values after space-separated flags (C-2). Whole,
        // every cut with a pause, ended after every cut; with LF and with CRLF.
        String[][] roundC = {
            {"<server>\n  <password>\n    FAKEmultilineXml0123456789\n  </password>\n</server>\n", "FAKEmultilineXml0123456789"},
            {"<SessionToken>\nFAKEstsTokenNextLine0123456789\n</SessionToken>\n", "FAKEstsTokenNextLine0123456789"},
            {"machine api.example.invalid\nlogin bob\npassword FAKEnetrcMultiline0123456789\n", "FAKEnetrcMultiline0123456789"},
            {"machine api.example.invalid login bob\n  password FAKEnetrcIndented0123456789\n", "FAKEnetrcIndented0123456789"},
            {"mysql --password 'correct horse battery staple'\n", "horse battery staple"},
            {"tool --token \"FAKEquotedFlagToken0123456789\" run\n", "FAKEquotedFlagToken0123456789"},
            {"curl -u 'bob:FAKEquotedCurlUser0123456789' https://example.invalid/\n", "FAKEquotedCurlUser0123456789"},
            {"http --auth=\"alice:FAKEquotedHttpie0123456789\" GET x\n", "FAKEquotedHttpie0123456789"},
        };
        boolean roundCOk = true;
        for (String[] item : roundC) {
            for (String text : new String[] {item[0], item[0].replace("\n", "\r\n")}) {
                byte[] in = text.getBytes(StandardCharsets.ISO_8859_1);
                String secret = item[1];
                if (containsWindow(new String(stream(in, new int[0]), StandardCharsets.ISO_8859_1), secret, 12)) { roundCOk = false; failedAt = "whole: " + secret; }
                for (int cut = 1; cut < in.length; cut++) {
                    if (containsWindow(streamWithPause(in, cut), secret, 12)) { roundCOk = false; failedAt = cut + " paused: " + secret; }
                    Redactor.Stream ended = new Redactor.Stream();
                    byte[] a = ended.feed(java.util.Arrays.copyOf(in, cut), cut), b = ended.preview(), e = ended.finish();
                    if (containsWindow(new String(a, StandardCharsets.ISO_8859_1) + new String(b, StandardCharsets.ISO_8859_1)
                        + new String(e, StandardCharsets.ISO_8859_1), secret, 12)) { roundCOk = false; failedAt = cut + " ended: " + secret; }
                }
            }
        }
        check("round C inputs " + failedAt, roundCOk);
        check("CRLF lines keep their text", new String(stream("one\r\ntwo\r\n".getBytes(StandardCharsets.ISO_8859_1), new int[] {4}),
            StandardCharsets.ISO_8859_1).equals("one\r\ntwo\r\n"));
        check("Basic in prose stays", Redactor.redact("Basic configuration is enough here").equals("Basic configuration is enough here"));
        check("an OSC link without a credential stays",
            Redactor.redact(esc + "]8;;https://example.invalid/docs" + esc + "\\docs" + esc + "]8;;" + esc + "\\").contains("https://example.invalid/docs"));

        // finish() counts as a change, so a preview cached before it is not shown again (A-4).
        Redactor.Stream ready = new Redactor.Stream();
        byte[] readyBytes = "Ready".getBytes(StandardCharsets.ISO_8859_1);
        ready.feed(readyBytes, readyBytes.length);
        int beforeFinish = ready.changes();
        ready.finish();
        check("finish invalidates the preview", ready.changes() != beforeFinish && ready.preview().length == 0);

        // The app renders screen.txt with the redactor's escape grammar: the same escapes, stripped the same way.
        check("one escape grammar", Redactor.ESCAPES.matcher(esc + "(B" + esc + "[m" + esc + "]0;t\u0007" + esc + "7").replaceAll("").isEmpty());

        // \r ends a line too: a progress redraw is released at once (R1-5).
        Redactor.Stream redraw = new Redactor.Stream();
        byte[] progress = "downloading 42%\r".getBytes(StandardCharsets.ISO_8859_1);
        check("carriage return releases", redraw.feed(progress, progress.length).length == progress.length && !redraw.holding());

        // A device code at the end of a prompt is not held back as a possible token.
        Redactor.Stream device = new Redactor.Stream();
        byte[] codeLine = "Enter the code ABCD-12345".getBytes(StandardCharsets.ISO_8859_1);
        device.feed(codeLine, codeLine.length);
        check("device code shown while held", new String(device.preview(), StandardCharsets.ISO_8859_1).equals("Enter the code ABCD-12345"));

        // A partial line is held (not stored), and shown by preview (a sign-in prompt must appear).
        Redactor.Stream prompt = new Redactor.Stream();
        byte[] code = "Paste the code here: ".getBytes(StandardCharsets.ISO_8859_1);
        check("partial line held", prompt.feed(code, code.length).length == 0 && prompt.holding());
        check("partial line shown while held", new String(prompt.preview(), StandardCharsets.ISO_8859_1).equals("Paste the code here: ")
            && prompt.holding());

        // A line longer than the hold limit is released without waiting for its newline.
        Redactor.Stream longLine = new Redactor.Stream();
        byte[] big = new byte[Redactor.HOLD_LIMIT + 10];
        java.util.Arrays.fill(big, (byte) 'x');
        String released = new String(longLine.feed(big, big.length), StandardCharsets.ISO_8859_1);
        check("long line released, its last word masked", released.equals("<redacted>") && !longLine.holding());

        // PR #22 Opus check, P2-1: long runs of base64url, dashes or a markdown table separator, and <password with no >,
        // each through redact() and the stream (16 KiB reads like the pump, a preview after each), within a budget of
        // 2 s of the redactor's own CPU time on the workstation, 5 s on the device. CPU time, not wall time: a backtracking
        // regex burns CPU in proportion to the work, while a loaded machine only stretches the wall clock (ten copies of
        // this check on 12 busy CPUs took up to 6.2 s of wall time for 0.4 s of work). CPU time still grows a little under
        // load (a starved JIT keeps the code interpreted longer, hyperthreads share a core): the worst of those ten runs
        // was 0.78 s, so 2 s is a ceiling that the regressions this check was written for (1.6 s and 3.3 s before the name
        // cap, minutes for the XML scan) still cross. Times are kept for the device report.
        java.util.Random runFill = new java.util.Random(7);
        String b64url = alphabet + "-_";
        StringBuilder dataUri = new StringBuilder("img data:image/png;base64,");
        for (int i = 0; i < 256 * 1024; i++) dataUri.append(b64url.charAt(runFill.nextInt(b64url.length())));
        String[][] runs = {
            {"base64url data URI 256 KiB", dataUri + " done\n"},
            {"dashes 64 KiB", repeat("-", 64 * 1024) + "\n"},
            {"markdown table separator 64 KiB", "| a | b |\n" + repeat("|---", 16 * 1024) + "|\n"},
            {"<password with no > 64 KiB", repeat("<password ", 6554) + "\n"},
        };
        double budget = "Dalvik".equals(System.getProperty("java.vm.name")) ? 5.0 : 2.0;
        for (String[] run : runs) {
            long started = cpuNanos();
            String runWhole = Redactor.redact(run[1]);
            double redactSeconds = (cpuNanos() - started) / 1e9;
            started = cpuNanos();
            byte[] in = run[1].getBytes(StandardCharsets.ISO_8859_1);
            Redactor.Stream runStream = new Redactor.Stream();
            ByteArrayOutputStream runOut = new ByteArrayOutputStream();
            long previewNanos = 0;
            for (int from = 0; from < in.length; from += 16384) {
                int n = Math.min(16384, in.length - from);
                byte[] part = runStream.feed(java.util.Arrays.copyOfRange(in, from, from + n), n);
                runOut.write(part, 0, part.length);
                long previewStarted = cpuNanos();
                runStream.preview();
                previewNanos += cpuNanos() - previewStarted;
            }
            byte[] runRest = runStream.finish();
            runOut.write(runRest, 0, runRest.length);
            double streamSeconds = (cpuNanos() - started) / 1e9;
            TIMINGS.add(String.format(java.util.Locale.ROOT, "%s: redact %.2f s, stream %.2f s (previews %.2f s), CPU time", run[0], redactSeconds,
                streamSeconds, previewNanos / 1e9));
            check("fast on " + run[0] + String.format(java.util.Locale.ROOT, " (redact %.2f s, stream %.2f s of CPU time)", redactSeconds, streamSeconds),
                redactSeconds < budget && streamSeconds < budget && !runWhole.startsWith(Redactor.WITHHELD) && runOut.size() > 0);
        }

    }

    private static byte[] stream(byte[] input, int[] cuts) {
        Redactor.Stream stream = new Redactor.Stream();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        int from = 0;
        for (int cut : cuts) {
            byte[] ready = stream.feed(java.util.Arrays.copyOfRange(input, from, cut), cut - from);
            out.write(ready, 0, ready.length);
            from = cut;
        }
        byte[] ready = stream.feed(java.util.Arrays.copyOfRange(input, from, input.length), input.length - from);
        out.write(ready, 0, ready.length);
        byte[] rest = stream.finish();
        out.write(rest, 0, rest.length);
        return out.toByteArray();
    }

    /**
     * Feeds input in two parts with a pause between them, and returns everything stored plus the preview shown during
     * the pause (both must be free of secrets).
     */
    private static String streamWithPause(byte[] input, int cut) {
        Redactor.Stream stream = new Redactor.Stream();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] part = stream.feed(java.util.Arrays.copyOf(input, cut), cut);
        out.write(part, 0, part.length);
        part = stream.preview();
        out.write(part, 0, part.length);
        out.write('\n');
        part = stream.feed(java.util.Arrays.copyOfRange(input, cut, input.length), input.length - cut);
        out.write(part, 0, part.length);
        part = stream.finish();
        out.write(part, 0, part.length);
        return new String(out.toByteArray(), StandardCharsets.ISO_8859_1);
    }

    /** Feeds input in reads of size bytes, then finishes; returns everything stored. */
    private static String streamInReads(byte[] input, int size) {
        Redactor.Stream stream = new Redactor.Stream();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int from = 0; from < input.length; from += size) {
            int n = Math.min(size, input.length - from);
            byte[] part = stream.feed(java.util.Arrays.copyOfRange(input, from, from + n), n);
            out.write(part, 0, part.length);
        }
        byte[] rest = stream.finish();
        out.write(rest, 0, rest.length);
        return new String(out.toByteArray(), StandardCharsets.ISO_8859_1);
    }

    /** True if text contains any run of size characters from secret (the whole secret if it is shorter). */
    private static boolean containsWindow(String text, String secret, int size) {
        if (secret.length() < size) return text.contains(secret);
        for (int i = 0; i + size <= secret.length(); i++) if (text.contains(secret.substring(i, i + size))) return true;
        return false;
    }

    private static void check(String name, boolean pass) {
        checks++;
        if (!pass) { failures++; FAILED.add(name); }
    }
}
