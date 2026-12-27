package com.vokativ.phoneagent.authlab;

import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

/**
 * What a file name says about a file (docs/ACP_CLIENT.md "Opening what the agent made"): its kind, the type to hand to another app, whether the
 * app may "Open" it, the icon, and the name cleaned for the screen and for saving. The type comes from the extension and never from the host
 * (the host's bytes are not believed: the in-app viewers check them too). Plain Java, the workstation checks it.
 */
final class AcpFileTypes {
    static final int PICTURE = 0, PDF = 1, TEXT = 2, OFFICE = 3, AUDIO = 4, VIDEO = 5, SVG = 6, HTML = 7, ARCHIVE = 8, EXECUTABLE = 9, OTHER = 10;
    /** The longest name shown or saved (the extension is kept). */
    static final int MAX_NAME = 100;
    /** The most bytes of text the in-app text view takes (a bigger file goes to the phone's own apps). */
    static final long MAX_TEXT = 2L << 20;
    /** The most bytes of it the text view lays out in one view (one TextView, on the main thread: the Files screen's limit); the rest is cut with a line saying so. */
    static final int VIEW_TEXT = 256 * 1024;

    private static final Map<String, Entry> TABLE = new HashMap<>();

    private static final class Entry {
        final int kind;
        final String mime, icon;

        Entry(int kind, String mime, String icon) { this.kind = kind; this.mime = mime; this.icon = icon; }
    }

    private static void add(int kind, String mime, String icon, String... extensions) {
        for (String extension : extensions) TABLE.put(extension, new Entry(kind, mime, icon));
    }

    static {
        add(PICTURE, "image/png", "photo", "png");
        add(PICTURE, "image/jpeg", "photo", "jpg", "jpeg");
        add(PICTURE, "image/gif", "photo", "gif");
        add(PICTURE, "image/webp", "photo", "webp");
        add(PICTURE, "image/bmp", "photo", "bmp");
        add(PDF, "application/pdf", "pdf", "pdf");
        add(TEXT, "text/plain", "txt", "txt", "log", "rst", "tex", "diff", "patch");
        add(TEXT, "text/markdown", "txt", "md", "markdown");
        add(TEXT, "text/csv", "txt", "csv");
        add(TEXT, "text/tab-separated-values", "txt", "tsv");
        add(TEXT, "application/json", "code", "json", "jsonl", "ndjson");
        add(TEXT, "application/xml", "code", "xml");
        add(TEXT, "application/yaml", "code", "yaml", "yml");
        add(TEXT, "text/x-java-source", "code", "java");
        add(TEXT, "text/javascript", "code", "js", "mjs", "cjs");
        add(TEXT, "text/css", "code", "css");
        add(TEXT, "text/plain", "code", "ts", "kt", "go", "rs", "c", "h", "cpp", "hpp", "cc", "cs", "rb", "php", "swift", "lua", "r", "toml", "ini", "cfg", "conf",
            "properties", "gradle", "sql");
        add(OFFICE, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "docx");
        add(OFFICE, "application/msword", "docx", "doc");
        add(OFFICE, "application/vnd.oasis.opendocument.text", "docx", "odt");
        add(OFFICE, "application/rtf", "docx", "rtf");
        add(OFFICE, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xls", "xlsx");
        add(OFFICE, "application/vnd.ms-excel", "xls", "xls");
        add(OFFICE, "application/vnd.oasis.opendocument.spreadsheet", "xls", "ods");
        add(OFFICE, "application/vnd.openxmlformats-officedocument.presentationml.presentation", "ppt", "pptx");
        add(OFFICE, "application/vnd.ms-powerpoint", "ppt", "ppt");
        add(OFFICE, "application/vnd.oasis.opendocument.presentation", "ppt", "odp");
        add(AUDIO, "audio/mpeg", "music", "mp3");
        add(AUDIO, "audio/mp4", "music", "m4a");
        add(AUDIO, "audio/aac", "music", "aac");
        add(AUDIO, "audio/ogg", "music", "ogg", "oga", "opus");
        add(AUDIO, "audio/wav", "music", "wav", "wave");
        add(AUDIO, "audio/flac", "music", "flac");
        add(AUDIO, "audio/amr", "music", "amr");
        add(AUDIO, "audio/midi", "music", "mid", "midi");
        add(AUDIO, "audio/webm", "music", "weba");
        add(VIDEO, "video/mp4", "video", "mp4", "m4v");
        add(VIDEO, "video/quicktime", "video", "mov");
        add(VIDEO, "video/webm", "video", "webm");
        add(VIDEO, "video/x-matroska", "video", "mkv");
        add(VIDEO, "video/x-msvideo", "video", "avi");
        add(VIDEO, "video/3gpp", "video", "3gp", "3gpp");
        add(VIDEO, "video/ogg", "video", "ogv");
        add(SVG, "image/svg+xml", "svg", "svg");
        add(HTML, "text/html", "html", "html", "htm", "xhtml");
        add(ARCHIVE, "application/zip", "zip", "zip");
        add(ARCHIVE, "application/x-tar", "zip", "tar");
        add(ARCHIVE, "application/gzip", "zip", "gz", "tgz");
        add(ARCHIVE, "application/x-bzip2", "zip", "bz2");
        add(ARCHIVE, "application/x-xz", "zip", "xz");
        add(ARCHIVE, "application/x-7z-compressed", "zip", "7z");
        add(ARCHIVE, "application/vnd.rar", "zip", "rar");
        add(ARCHIVE, "application/zstd", "zip", "zst");
        // Never "Opened" (docs/ACP_CLIENT.md): Save and Share only. The type is still the real one, so a saved file keeps its type.
        add(EXECUTABLE, "application/vnd.android.package-archive", "code", "apk", "xapk", "apks");
        add(EXECUTABLE, "application/x-sh", "code", "sh", "bash", "zsh");
        add(EXECUTABLE, "text/x-python", "code", "py");
        add(EXECUTABLE, "application/java-archive", "code", "jar");
        add(EXECUTABLE, "application/octet-stream", "code", "exe", "bat", "cmd", "msi", "ps1", "scr", "dex", "vbs");
    }

    private AcpFileTypes() { }

    /** The lower-case extension of a name (after the last dot; none for ".hidden" or "name."), or "". */
    static String extension(String name) {
        if (name == null) return "";
        int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        String tail = name.substring(slash + 1);
        int dot = tail.lastIndexOf('.');
        if (dot <= 0 || dot == tail.length() - 1) return "";
        return tail.substring(dot + 1).toLowerCase(Locale.ROOT);
    }

    static int kind(String name) {
        Entry entry = TABLE.get(extension(name));
        return entry == null ? OTHER : entry.kind;
    }

    /** The type of a file by its extension; {@code application/octet-stream} when the extension is not known. */
    static String mime(String name) {
        Entry entry = TABLE.get(extension(name));
        return entry == null ? "application/octet-stream" : entry.mime;
    }

    /** An id for {@link AcpIcons}: photo, pdf, txt, docx, xls, ppt, svg, zip, music, video, html, code or unknown. */
    static String iconId(String name) {
        Entry entry = TABLE.get(extension(name));
        return entry == null ? "unknown" : entry.icon;
    }

    /** Every icon id {@link #iconId} can return (the check that {@link AcpIcons} draws each one). */
    static java.util.Set<String> iconIds() {
        java.util.Set<String> ids = new java.util.TreeSet<>();
        for (Entry entry : TABLE.values()) ids.add(entry.icon);
        ids.add("unknown");
        return ids;
    }

    /** A program or an installable: never "Opened" from the phone (Save and Share only). */
    static boolean isExecutable(String name) { return kind(name) == EXECUTABLE; }

    /** A file the app shows itself: a picture, a PDF or text (an HTML page shows as a picture drawn on the device, its text one tap on; an SVG as a picture drawn the same way). */
    static boolean inApp(String name) {
        int kind = kind(name);
        return kind == PICTURE || kind == PDF || kind == TEXT || kind == HTML || kind == SVG;
    }

    /** A file with a way to open it (in the app, or another app takes it): the filter of the "changed this turn" chips. Not a program, an archive or an unknown type. */
    static boolean isOpenable(String name) {
        int kind = kind(name);
        return kind != EXECUTABLE && kind != ARCHIVE && kind != OTHER;
    }

    /**
     * The type to hand to another app for {@code ACTION_VIEW}, or null when none may be (a program, an archive, an unknown extension: Save or Share
     * only, never a guessed type).
     */
    static String viewMime(String name) {
        int kind = kind(name);
        return kind == EXECUTABLE || kind == ARCHIVE || kind == OTHER ? null : mime(name);
    }

    /** True when the app shows a file of this name and size itself: a picture, a PDF, or text and HTML up to {@link #MAX_TEXT}; anything else goes to the phone's own apps. */
    static boolean opensInApp(String name, long size) {
        int kind = kind(name);
        return kind == PICTURE || kind == PDF || ((kind == TEXT || kind == HTML) && size <= MAX_TEXT);
    }

    /** An HTML page runs scripts and reaches the internet in a browser, and so can an SVG document: neither is handed to another app without the "Open in the browser" question. */
    static boolean browserQuestion(String name) { return kind(name) == HTML || kind(name) == SVG; }

    /** The type to give a saved or shared copy: the real one, or {@code application/octet-stream}. */
    static String shareMime(String name) { return mime(name); }

    /** The names the host marks {@code secret_hint} by name alone (AcpWorkFiles.secretHint): the same list, for a file the listing does not have or cannot be had. */
    static boolean isSecretName(String name) {
        String lower = baseName(name).toLowerCase(Locale.ROOT);
        return lower.endsWith(".pem") || lower.endsWith(".key") || lower.endsWith(".p12") || lower.endsWith(".pfx") || lower.startsWith("id_rsa") || lower.startsWith("id_ed25519")
            || lower.equals("auth.json") || lower.startsWith("credentials") || lower.startsWith(".env");
    }

    private static String baseName(String name) {
        int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        return name.substring(slash + 1);
    }

    /** True for what a name must not show: control characters, line and paragraph separators, zero-width marks, and the bidirectional overrides and isolates. */
    static boolean hidden(int c) {
        return Character.isISOControl(c) || (c >= 0x200b && c <= 0x200f) || (c >= 0x2028 && c <= 0x202e) || (c >= 0x2060 && c <= 0x2064) || (c >= 0x2066 && c <= 0x2069)
            || c == 0x061c || c == 0xfeff || c == 0x180e;
    }

    /**
     * The name to show and to save a file under: no folders, no control or bidirectional-override characters (U+202E makes {@code reportfdp.exe} read
     * as a PDF), no leading dots, at most {@link #MAX_NAME} characters keeping the extension; {@code "file"} when nothing is left.
     */
    static String cleanName(String raw) {
        String text = raw == null ? "" : raw;
        int cut = Math.max(text.lastIndexOf('/'), text.lastIndexOf('\\'));
        StringBuilder out = new StringBuilder();
        String tail = text.substring(cut + 1);
        for (int i = 0; i < tail.length(); ) {
            int c = tail.codePointAt(i);
            i += Character.charCount(c);
            if (!hidden(c)) out.appendCodePoint(c);
        }
        String name = out.toString().trim();
        while (name.startsWith(".")) name = name.substring(1).trim();
        if (name.length() > MAX_NAME) {
            int dot = name.lastIndexOf('.');
            String extension = dot > 0 && name.length() - dot <= 12 ? name.substring(dot) : "";
            int keep = MAX_NAME - extension.length();
            if (keep > 0 && Character.isHighSurrogate(name.charAt(keep - 1))) keep--;
            name = name.substring(0, keep) + extension;
        }
        return name.isEmpty() ? "file" : name;
    }

    /** Whether the first bytes of a file fit the kind its name claims: a picture's signature, "%PDF" in the first kilobyte, text with no NUL byte and valid UTF-8. */
    static boolean bytesFit(int kind, byte[] head) {
        switch (kind) {
            case PICTURE: return pictureSignature(head);
            case PDF: {
                int limit = Math.min(head.length - 4, 1024);
                for (int i = 0; i <= limit; i++) if (head[i] == '%' && head[i + 1] == 'P' && head[i + 2] == 'D' && head[i + 3] == 'F') return true;
                return false;
            }
            case TEXT: case HTML: return head.length == 0 || AcpTar.looksLikeText(head);
            default: return true;
        }
    }

    /** PNG, JPEG, GIF, WebP or BMP by their first bytes (the picture viewer still decodes; this refuses what is plainly something else). */
    static boolean pictureSignature(byte[] b) {
        if (b.length >= 8 && (b[0] & 0xff) == 0x89 && b[1] == 'P' && b[2] == 'N' && b[3] == 'G') return true;
        if (b.length >= 3 && (b[0] & 0xff) == 0xff && (b[1] & 0xff) == 0xd8 && (b[2] & 0xff) == 0xff) return true;
        if (b.length >= 6 && b[0] == 'G' && b[1] == 'I' && b[2] == 'F' && b[3] == '8') return true;
        if (b.length >= 12 && b[0] == 'R' && b[1] == 'I' && b[2] == 'F' && b[3] == 'F' && b[8] == 'W' && b[9] == 'E' && b[10] == 'B' && b[11] == 'P') return true;
        return b.length >= 26 && b[0] == 'B' && b[1] == 'M';
    }
}
