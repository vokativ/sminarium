package com.vokativ.phoneagent.authlab;

import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;

/** URIs and query values the way the host writes and reads them: UTF-8, percent-encoded. */
final class AcpUri {
    private AcpUri() { }

    private static final String HEX = "0123456789ABCDEF";

    /** {@code file://} URIs the way the host writes them (RFC 8089: the path with everything but unreserved characters and "/" percent-encoded as UTF-8). */
    static String file(String path) {
        StringBuilder out = new StringBuilder("file://");
        for (byte b : path.getBytes(StandardCharsets.UTF_8)) {
            int c = b & 0xff;
            if (unreserved(c) || c == '/') out.append((char) c);
            else out.append('%').append(HEX.charAt(c >> 4)).append(HEX.charAt(c & 15));
        }
        return out.toString();
    }

    /**
     * A query value for the file routes (docs/ACP.md section 4): strict UTF-8, every byte but the RFC 3986 unreserved characters (letters, digits, "-", ".", "_", "~")
     * as "%XX", so "/" is "%2F" and a space is "%20". That is the one grammar the phone's front door takes for such a value (PhoneListener.FILE_PATH) and the one
     * JobServer.decodeQuery reads back. IllegalArgumentException for text that is not valid UTF-16 (a lone surrogate).
     */
    static String query(String value) {
        ByteBuffer bytes;
        try {
            bytes = StandardCharsets.UTF_8.newEncoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
                .encode(java.nio.CharBuffer.wrap(value));
        } catch (CharacterCodingException bad) {
            throw new IllegalArgumentException("the text is not valid Unicode");
        }
        StringBuilder out = new StringBuilder(bytes.remaining() * 3);
        while (bytes.hasRemaining()) {
            int c = bytes.get() & 0xff;
            if (unreserved(c)) out.append((char) c);
            else out.append('%').append(HEX.charAt(c >> 4)).append(HEX.charAt(c & 15));
        }
        return out.toString();
    }

    /**
     * The one validated relative path of a file in a task's folder, from a name that is already decoded (a link's path is decoded once, where it is read, and never again): "./" and
     * "//" are dropped ("./dist//app.bin" is "dist/app.bin"), and a path is refused (null) that is empty, absolute, longer than 1,024 UTF-8 bytes, holds a backslash, a control character
     * or a lone surrogate, or has a segment that starts with a dot (".." and the hidden names), which is exactly what the host's file route refuses (AcpWorkFiles.segments). The lookup
     * in the list, the one-at-a-time key and the request of the file all use this string, so they can never name different files.
     */
    static String relativePath(String decoded) {
        if (decoded == null || decoded.isEmpty() || decoded.charAt(0) == '/') return null;
        for (int i = 0; i < decoded.length(); i++) {
            char c = decoded.charAt(i);
            if (c == '\\' || Character.isISOControl(c)) return null;
            if (Character.isSurrogate(c)) {
                if (Character.isHighSurrogate(c) && i + 1 < decoded.length() && Character.isLowSurrogate(decoded.charAt(i + 1))) i++;
                else return null;
            }
        }
        StringBuilder out = new StringBuilder();
        for (String part : decoded.split("/", -1)) {
            if (part.isEmpty() || part.equals(".")) continue;
            if (part.charAt(0) == '.') return null;
            if (out.length() > 0) out.append('/');
            out.append(part);
        }
        if (out.length() == 0 || out.toString().getBytes(StandardCharsets.UTF_8).length > 1024) return null;
        return out.toString();
    }

    private static boolean unreserved(int c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '.' || c == '_' || c == '~';
    }
}
