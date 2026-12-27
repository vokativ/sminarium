package com.vokativ.phoneagent.authlab;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Reads the device's 409 on POST /v1/logins (issue #118, R3-02). The body says who holds the device: {@code "busy":"login"} with that sign-in's
 * {@code "login"} id (a sign-in the phone can stop with POST /v1/logins/&lt;id&gt;/cancel), or {@code "busy":"job"} (a task: nothing to stop from
 * here). The id is the 16-hex route id of the sign-in and nothing else: no link, code or text of the harness is in the body. Plain Java so the
 * workstation runs it (tests/LoginRulesCheck.java).
 */
final class LoginBusy {
    private LoginBusy() { }

    private static final Pattern BUSY_LOGIN = Pattern.compile("\"busy\"\\s*:\\s*\"login\"");
    private static final Pattern ID = Pattern.compile("\"login\"\\s*:\\s*\"([0-9a-f]{16})\"");

    private static final Pattern HARNESS = Pattern.compile("\"harness\"\\s*:\\s*\"([a-z]{1,16})\"");

    /** The agent (harness id) of the sign-in that holds the device, or null (a task, an older device, anything not a plain id). */
    static String harness(String body) {
        if (signIn(body) == null) return null;
        Matcher harness = HARNESS.matcher(body);
        return harness.find() ? harness.group(1) : null;
    }

    /**
     * What the device said to POST /v1/logins/&lt;id&gt;/cancel: TRUE when that sign-in's processes are gone (or it is unknown: 404), FALSE while
     * they are still stopping ({@code "stopped": false}), null when there was no usable answer. An older device that does not send
     * {@code stopped} is taken at its word (TRUE), as before.
     */
    static Boolean stopped(int status, String body) {
        if (status == 404) return Boolean.TRUE;
        if (status != 200) return null;
        return body != null && STILL_STOPPING.matcher(body).find() ? Boolean.FALSE : Boolean.TRUE;
    }

    private static final Pattern STILL_STOPPING = Pattern.compile("\"stopped\"\\s*:\\s*false");

    /** The id of the sign-in that holds the device, or null when the body names no sign-in (a task holds it, or the body is not the device's). */
    static String signIn(String body) {
        if (body == null || !BUSY_LOGIN.matcher(body).find()) return null;
        Matcher id = ID.matcher(body);
        return id.find() ? id.group(1) : null;
    }
}
