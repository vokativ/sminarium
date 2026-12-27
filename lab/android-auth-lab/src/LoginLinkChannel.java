package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.net.URI;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * A structured channel for a sign-in link that the app's redaction would damage (Mistral Vibe, D45). The Redactor masks
 * `token=<value>` in everything a harness prints, and Mistral's link carries a one-time `complete_token=...`, so the link cannot
 * travel as text. For the `vibe` login action SessionRunner names a private file in the environment variable ENV; vibe-login.py
 * writes ONE line of JSON there, {"sign_in_url": "<the whole https link>"}, by writing a sibling `.tmp` file and renaming it (a
 * reader never sees half a line), and prints no link. SessionRunner takes the link out of the file (take): the file is deleted
 * at once, whatever it held, and the link is kept in memory only, never in status.json, screen.txt, output.log or any log. The file
 * is deleted again when the session ends (clear). Plain Java: the workstation tests run it (tests/StubLogins.java uses it too).
 */
final class LoginLinkChannel {
    private LoginLinkChannel() { }

    /** The environment variable that names the file; set only for a login that uses the channel. */
    static final String ENV = "PHONEAGENT_LOGIN_LINK_FILE";
    /** The directory under files/ that holds the channel files of the sessions. */
    static final String DIR = "login-link";
    /** The file's largest size in bytes. */
    static final int LIMIT = 4096;
    private static final Pattern LINK = Pattern.compile("https://[^\\s\\x00-\\x1f\\x7f]+");

    /** The channel file of a session: dir/&lt;session id&gt;. */
    static File file(File dir, String sessionId) { return new File(dir, sessionId); }

    /** Deletes the channel file and the temporary file next to it, if they exist. */
    static void clear(File file) {
        if (file == null) return;
        file.delete();
        new File(file.getPath() + ".tmp").delete();
    }

    /**
     * Deletes every file in the channel directory, the temporary siblings included: what a session that was killed with the app left (the link in
     * it is a one-time sign-in token, and the next harness runs under the same UID). True when nothing is left; false when a file stayed, or the
     * directory could not be read. A missing directory counts as clean.
     */
    static boolean clearOrphans(File dir) {
        if (dir == null || !dir.exists()) return true;
        File[] files = dir.listFiles();
        if (files == null) return false;
        boolean clean = true;
        for (File file : files) if (!file.delete() && file.exists()) clean = false;
        return clean;
    }

    /**
     * The link in the file, or null if there is no file yet or what it holds is not exactly one JSON line with one https link
     * (wrong scheme, no host, bigger than LIMIT, two lines, not JSON, other keys). The file is deleted as soon as it was read,
     * valid or not: a file that is wrong now is not waited on.
     */
    static String take(File file) {
        if (file == null || !file.isFile()) return null;
        byte[] bytes;
        try {
            if (file.length() > LIMIT) return null;
            bytes = Files.readAllBytes(file.toPath());
        } catch (IOException unreadable) {
            return null;
        } finally {
            file.delete();
        }
        if (bytes.length > LIMIT) return null;
        String text;
        try {
            text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(java.nio.ByteBuffer.wrap(bytes)).toString();
        } catch (CharacterCodingException notText) {
            return null;
        }
        if (text.endsWith("\n")) text = text.substring(0, text.length() - 1);
        if (text.isEmpty() || text.indexOf('\n') >= 0 || text.indexOf('\r') >= 0) return null;
        Object parsed;
        try { parsed = Json.parse(text); } catch (RuntimeException notJson) { return null; }
        if (!(parsed instanceof Map)) return null;
        Map<?, ?> object = (Map<?, ?>) parsed;
        Object link = object.get("sign_in_url");
        if (object.size() != 1 || !(link instanceof String)) return null;
        String url = (String) link;
        if (url.length() > LIMIT || !LINK.matcher(url).matches()) return null;
        try {
            URI uri = new URI(url);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null || uri.getHost().isEmpty()) return null;
        } catch (java.net.URISyntaxException badLink) {
            return null;
        }
        return url;
    }
}
