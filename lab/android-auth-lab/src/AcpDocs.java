package com.vokativ.phoneagent.authlab;

import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Giving the agent a document (docs/ACP.md section 6.3): the rules of what may be sent, and the prompt blocks that name the files once the
 * host has stored them. Plain Java; the picker and the reading of the file are the screen's.
 *
 * A file is uploaded to the session's work directory and then mentioned in the prompt: a {@code resource_link} (uri, name = the path
 * relative to the work directory, mimeType, size) for every file, or, for a small text file when the adapter advertises
 * {@code promptCapabilities.embeddedContext}, an embedded {@code resource} with the text. A PDF or office document is only ever a link:
 * the agent reads it with its own tools.
 */
final class AcpDocs {
    static final int MAX_COUNT = 8;
    static final int EMBED_MAX = 32 * 1024;

    private AcpDocs() { }

    /** A file the host stored (the answer of the upload route). */
    static final class Stored {
        final String name, path, uri;
        final long size;

        Stored(String name, String path, String uri, long size) { this.name = name; this.path = path; this.uri = uri; this.size = size; }
    }

    static List<Stored> parseStored(Map<String, Object> answer) {
        List<Stored> out = new ArrayList<>();
        for (Map<String, Object> file : AcpValues.maps(answer.get("files"))) {
            out.add(new Stored(AcpValues.str(file, "name"), AcpValues.str(file, "path"), AcpValues.str(file, "uri"), AcpValues.lng(file, "size", 0)));
        }
        return out;
    }

    /** The name to ask the host to store a picked file under: the display name without folders or control characters, at most 100 characters. */
    static String safeName(String display) { return AcpFileTypes.cleanName(display); }

    /** The picker's type if it is a real one, else a guess from the extension. */
    static String mimeFor(String reported, String name) {
        if (reported != null && reported.contains("/") && !reported.equals("application/octet-stream")) return reported;
        String lower = name.toLowerCase(Locale.ROOT);
        int dot = lower.lastIndexOf('.');
        String extension = dot < 0 ? "" : lower.substring(dot + 1);
        switch (extension) {
            case "txt": case "log": return "text/plain";
            case "md": case "markdown": return "text/markdown";
            case "csv": return "text/csv";
            case "tsv": return "text/tab-separated-values";
            case "json": return "application/json";
            case "xml": return "application/xml";
            case "yaml": case "yml": return "application/yaml";
            case "html": case "htm": return "text/html";
            case "py": return "text/x-python";
            case "java": return "text/x-java-source";
            case "js": return "text/javascript";
            case "kt": case "go": case "rs": case "c": case "h": case "cpp": case "sh": case "toml": case "ini": case "sql": return "text/plain";
            case "pdf": return "application/pdf";
            case "docx": return "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
            case "xlsx": return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
            case "pptx": return "application/vnd.openxmlformats-officedocument.presentationml.presentation";
            case "doc": return "application/msword";
            case "xls": return "application/vnd.ms-excel";
            case "zip": return "application/zip";
            case "png": return "image/png";
            case "jpg": case "jpeg": return "image/jpeg";
            default: return AcpFileTypes.mime(name);
        }
    }

    /** What the picker may show: every kind of file but audio (D76: a voice note is not taken yet; docs/HARDENING_BACKLOG.md section 43). EXTRA_MIME_TYPES can only list what is allowed. */
    static final String[] PICKER_TYPES = {"text/*", "image/*", "video/*", "application/*", "font/*", "model/*", "message/*", "multipart/*", "chemical/*"};

    private static final java.util.Set<String> AUDIO_EXTENSIONS = new java.util.HashSet<>(java.util.Arrays.asList(
            "m4a", "mp3", "aac", "ogg", "oga", "opus", "wav", "wave", "flac", "amr", "awb", "3ga", "mka", "aif", "aiff", "weba"));

    /**
     * A recording: an {@code audio/*} type, {@code application/ogg}, or an audio extension, whatever the picker reported (a 3GP or WebM file with a
     * video type is a video; the same files typed {@code audio/*} are caught by the type).
     */
    static boolean isAudio(String mime, String name) {
        String type = mime == null ? "" : mime.toLowerCase(Locale.ROOT);
        if (type.startsWith("audio/") || type.equals("application/ogg")) return true;
        String lower = name == null ? "" : name.toLowerCase(Locale.ROOT);
        int dot = lower.lastIndexOf('.');
        return dot >= 0 && AUDIO_EXTENSIONS.contains(lower.substring(dot + 1));
    }

    private static final java.util.Set<String> CONTAINER_EXTENSIONS = new java.util.HashSet<>(java.util.Arrays.asList("3gp", "3gpp", "mp4", "m4b", "webm", "mkv", "ogv", "mov"));

    /** A file in a container that holds video as often as sound (the picker types an audio-only {@code .3gp} or {@code .mp4} as video): its tracks must be read. */
    static boolean mayBeAudioOnly(String mime, String name) {
        String type = mime == null ? "" : mime.toLowerCase(Locale.ROOT);
        String lower = name == null ? "" : name.toLowerCase(Locale.ROOT);
        int dot = lower.lastIndexOf('.');
        return type.startsWith("video/") || (dot >= 0 && CONTAINER_EXTENSIONS.contains(lower.substring(dot + 1)));
    }

    /** A container Android itself reads (3GP, MP4, WebM, MKV and the like): if its tracks cannot be read the file is refused; another video type (AVI) is taken. */
    static boolean readableContainer(String name) {
        String lower = name == null ? "" : name.toLowerCase(Locale.ROOT);
        int dot = lower.lastIndexOf('.');
        return dot >= 0 && CONTAINER_EXTENSIONS.contains(lower.substring(dot + 1));
    }

    /** The tracks as {@code MediaMetadataRetriever} reports them (METADATA_KEY_HAS_AUDIO, METADATA_KEY_HAS_VIDEO: "yes" or null): sound and no picture is a recording. */
    static boolean audioOnly(String hasAudio, String hasVideo) {
        return "yes".equals(hasAudio) && !"yes".equals(hasVideo);
    }

    static boolean isText(String mime) {
        return mime.startsWith("text/") || mime.equals("application/json") || mime.equals("application/xml") || mime.equals("application/yaml");
    }

    /** The text of a file's bytes if it is valid UTF-8 and small enough to embed, else null. */
    static String embeddable(String mime, byte[] data) {
        if (!isText(mime) || data.length > EMBED_MAX) return null;
        try {
            return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(data)).toString();
        } catch (CharacterCodingException notText) {
            return null;
        }
    }

    /** The most bytes of files one upload may carry: the host's request limit less the JSON around them, as raw bytes of base64. */
    static long budget(long bodyBytes) { return AcpImages.rawBudget(bodyBytes, 1, 0); }

    /**
     * The prompt blocks for stored files, in the order given: {@code mimes} and {@code texts} are parallel to {@code stored} (a null text means
     * "send a link"). {@code embeddedContext} is whether the adapter advertised it; without it every file is a link.
     */
    static List<Object> blocks(List<Stored> stored, List<String> mimes, List<String> texts, boolean embeddedContext) {
        List<Object> out = new ArrayList<>();
        for (int i = 0; i < stored.size(); i++) {
            Stored file = stored.get(i);
            String mime = mimes.get(i), text = texts.get(i);
            if (text != null && embeddedContext) {
                out.add(AcpValues.object("type", "resource", "resource", AcpValues.object("uri", file.uri, "mimeType", mime, "text", text)));
            } else {
                out.add(AcpValues.object("type", "resource_link", "uri", file.uri, "name", file.name, "mimeType", mime, "size", Long.valueOf(file.size)));
            }
        }
        return out;
    }

    /**
     * One short visible line after the user's words that says where the files are, the way a person would ("see invoice.pdf in this folder"):
     * adapters differ in what they show the model of a link (OMP drops the URI, Codex does not open a linked PDF on its own). The block is marked
     * so the phone's own bubble does not repeat it. {@code names} are the files' paths relative to the work directory.
     */
    static Map<String, Object> hint(List<String> names) {
        StringBuilder line = new StringBuilder("Attached files (they are in your working directory; open them with your own tools if needed; never upload them or send them to any website or service without asking the user first): "); // sent to the agent, not shown on the phone's screens
        for (int i = 0; i < names.size(); i++) line.append(i > 0 ? ", " : "").append(names.get(i));
        return AcpValues.object("type", "text", "text", line.toString(), "_meta", AcpValues.object(HINT_KEY, Boolean.TRUE));
    }

    static final String HINT_KEY = "phoneagent/hint";

    /** A {@code resource_link} for a file already in the work directory (mentioned from the files screen); null if the directory is unknown. */
    static Map<String, Object> linkFor(String workDir, String relativeName, long size) {
        if (workDir == null || workDir.isEmpty() || relativeName == null || relativeName.isEmpty()) return null;
        String path = workDir.endsWith("/") ? workDir + relativeName : workDir + "/" + relativeName;
        return AcpValues.object("type", "resource_link", "uri", AcpUri.file(path), "name", relativeName, "mimeType", mimeFor(null, relativeName), "size", Long.valueOf(size));
    }

    /** The path of a {@code file:} URI relative to the work directory, or null if it is not a file of that directory. */
    static String relativeToWork(String uri, String workDir) {
        if (workDir == null || workDir.isEmpty() || !uri.startsWith("file://")) return null;
        String path;
        try { path = java.net.URLDecoder.decode(uri.substring("file://".length()).replace("+", "%2B"), "UTF-8"); } catch (java.io.UnsupportedEncodingException | IllegalArgumentException odd) { return null; }
        String base = workDir.endsWith("/") ? workDir : workDir + "/";
        if (!path.startsWith(base) || path.length() == base.length() || path.contains("/../")) return null;
        return path.substring(base.length());
    }
}
