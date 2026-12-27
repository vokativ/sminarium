package com.vokativ.phoneagent.authlab;

/**
 * Which links in an agent's answer the app opens (D62, the owner's call of 11 November 2026): a web address ({@code http} or {@code https}, with a host) goes to the phone's browser,
 * a {@code file:} link into the session's work folder goes to Files; anything else (another scheme, a file outside the work folder, a relative path)
 * is shown as text and does nothing. Plain Java, the workstation checks it.
 */
final class AcpLinks {
    enum Kind { WEB, WORK_FILE, NONE }

    private AcpLinks() { }

    static Kind kind(String url, String workDir) {
        if (url == null) return Kind.NONE;
        if (web(url)) return Kind.WEB;
        return AcpDocs.relativeToWork(url, workDir) != null ? Kind.WORK_FILE : Kind.NONE;
    }

    /** True for an {@code http://} or {@code https://} address with a host and no space or control character. */
    static boolean web(String url) {
        if (url == null || url.length() > 4096) return false;
        for (int i = 0; i < url.length(); i++) if (url.charAt(i) <= ' ' || url.charAt(i) == 0x7f) return false;
        String lower = url.toLowerCase(java.util.Locale.ROOT);
        int start = lower.startsWith("https://") ? 8 : lower.startsWith("http://") ? 7 : -1;
        if (start < 0) return false;
        try {
            return new java.net.URI(url).getHost() != null;
        } catch (java.net.URISyntaxException odd) {
            return false;
        }
    }
}
