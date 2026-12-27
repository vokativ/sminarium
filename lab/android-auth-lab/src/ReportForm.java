package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.io.UnsupportedEncodingException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/**
 * The in-app report as one HTTPS POST to the developer's Google Form (owner, 12 December 2026; Play's
 * AI-generated-content rule asks for a report "without needing to exit the app"). Pure Java, no Android classes, so the workstation check
 * ({@code tests/AcpClientCoreCheck.java}) reads exactly what is sent: five fields and nothing else; never a message, a file name or a file.
 * The form's question ids and option strings are fixed by the published form (docs/PLAY_CONSOLE.md §4): renaming one there breaks older app
 * versions, so new ones are added instead.
 */
final class ReportForm {
    private ReportForm() { }

    static final String URL = "https://docs.google.com/forms/d/e/1FAIpQLScmVIe_TeZ1oDw8gUjHpbw4h7eMjiqnQXUFfxxn-gWQ-YdNoA/formResponse";
    static final String FIELD_REASON = "entry.181695022", FIELD_NOTE = "entry.2046970725", FIELD_AGENT = "entry.982561560",
        FIELD_SESSION = "entry.105601369", FIELD_VERSION = "entry.2115606247";
    /** The four reasons, exactly as the form's options read (the user sees the same words). */
    static final List<String> REASONS = Collections.unmodifiableList(Arrays.asList(
        "Offensive or harmful output", "Sexual content", "Illegal or dangerous content", "A bug or other feedback"));
    static final int NOTE_LIMIT = 2000;
    static final int CONNECT_TIMEOUT_MS = 10_000, READ_TIMEOUT_MS = 10_000;

    /** The form-urlencoded body: reason, note, agent, session or task id, app version, in that order; a blank agent, id or version is "unknown". */
    static String body(String reason, String note, String agent, String sessionId, String appVersion) {
        if (reason == null || !REASONS.contains(reason)) throw new IllegalArgumentException("not one of the form's reasons");
        String typed = note == null ? "" : note.trim();
        if (typed.length() > NOTE_LIMIT) typed = typed.substring(0, NOTE_LIMIT);
        return FIELD_REASON + "=" + enc(reason)
            + "&" + FIELD_NOTE + "=" + enc(typed)
            + "&" + FIELD_AGENT + "=" + enc(orUnknown(agent))
            + "&" + FIELD_SESSION + "=" + enc(orUnknown(sessionId))
            + "&" + FIELD_VERSION + "=" + enc(orUnknown(appVersion));
    }

    /** "1.2.3 (45)" from the package's versionName and versionCode; "unknown" when neither is known. */
    static String version(String versionName, long versionCode) {
        String name = versionName == null || versionName.trim().isEmpty() ? null : versionName.trim();
        if (name == null && versionCode <= 0) return "unknown";
        if (versionCode <= 0) return name;
        return (name == null ? "unknown" : name) + " (" + versionCode + ")";
    }

    static String orUnknown(String value) { return value == null || value.trim().isEmpty() ? "unknown" : value.trim(); }

    /**
     * POSTs {@code body} to {@code url} and returns true only on HTTP 200, Google's answer to a response it took. Blocks: call it off the UI
     * thread. Redirects are not followed (a sign-in page answers 302, which is a failure here). Any network error is an IOException.
     */
    static boolean send(String url, String body, int connectTimeoutMs, int readTimeoutMs) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setConnectTimeout(connectTimeoutMs);
            connection.setReadTimeout(readTimeoutMs);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setFixedLengthStreamingMode(bytes.length);
            connection.setRequestProperty("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8");
            try (OutputStream out = connection.getOutputStream()) { out.write(bytes); }
            int code = connection.getResponseCode(); // the page Google answers with is not read: only the status matters
            return code == 200;
        } finally {
            connection.disconnect();
        }
    }

    private static String enc(String value) {
        try {
            return URLEncoder.encode(value, "UTF-8");
        } catch (UnsupportedEncodingException impossible) {
            throw new IllegalStateException(impossible);
        }
    }
}
