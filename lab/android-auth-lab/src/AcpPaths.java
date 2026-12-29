package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * How a path on the home device reaches the screen (issue #125, R4-07). The owner saw "/data/user/0/com.vokativ.phoneagent.authlab/files/jobserver/acp/
 * sessions/2842ef1762cf337f/work/AGENTS.md" in a conversation and found it confusing: "maybe we don't show the full Android path of the folders, maybe
 * we can do a sub section of that ... almost like a virtual machine within the app so that people are more comfortable with that".
 *
 * <p>So a path inside the app's own storage is shown inside the app's <b>Workspace</b>: {@code Workspace > This task > src/main.c}, another task's
 * folder as {@code Workspace > Another task > ...}, anything else the app keeps as {@code Workspace > App files > ...}. A path that is not the app's
 * own (a system path, a laptop path an imported conversation knew) is left as it is: it is information, not clutter. The real path is never lost: the
 * screen keeps it one tap away ({@link Hit#real}), and the Options menu names the folder.
 *
 * <p>Two forms. {@link #describe} is the full one, for text a person reads. {@link #inTask} is the short one for a single line (a tool's title, a place
 * chip): a path inside this task's folder is just its name relative to the folder, the way a laptop's tool shows it.
 *
 * <p>Pure Java, no Android classes: checked on the workstation (AcpClientCoreCheck).
 */
final class AcpPaths {
    /** The separator of the full form ("Workspace > This task > src/main.c"). */
    static final String ARROW = " \u203a ";
    static final String WORKSPACE = "Workspace", THIS_TASK = "This task", ANOTHER_TASK = "Another task", APP_FILES = "App files";

    /** One path found in a text: where it sits, the path as the device has it, and what the screen shows instead. */
    static final class Hit {
        final int start, end;
        final String real, shown;

        Hit(int start, int end, String real, String shown) { this.start = start; this.end = end; this.real = real; this.shown = shown; }
    }

    private static final String SEG = "[^\\s/\"'`<>()\\[\\]{},;:|*?]+";
    private static final String TAIL = "(?:/[^\\s\"'`<>()\\[\\]{},;:|*?]*)?";
    private static final String END = "(?=$|[/\\s\"'`<>()\\[\\]{},;:|*?]|\\.(?:$|[\\s\"'`<>()\\[\\]{},;:|*?]))";
    /** Anything under an Android app's private files folder: /data/user/0/<package>/files/... or /data/data/<package>/files/... (or parent-traversal ../... equivalents). */
    private static final Pattern APP = Pattern.compile("(?:file://)?(?:/data/(?:user/[0-9]+|data)|(?:\\.\\./)+(?:data/(?:user/[0-9]+|data)|user/[0-9]+))/" + SEG + "/files" + END + TAIL);
    /** A task's folder wherever the device keeps it: .../sessions/<id>/work/... (the app) or .../acp-work/<id>/... (Linux mode), including relative ../... paths. */
    private static final Pattern TASK = Pattern.compile("(?:file://)?(?:(?:\\.\\./)+(?:" + SEG + "/)*|(?:/" + SEG + ")*/)(?:sessions/([A-Za-z0-9_-]+)/work|acp-work/([A-Za-z0-9_-]+))(/[^\\s\"'`<>()\\[\\]{},;:|*?]*)?");

    private AcpPaths() { }

    /** Cheap test before the patterns run: a text with none of these cannot hold a path this class knows. */
    private static boolean maybe(String text, String workDir) {
        if (text == null || text.indexOf('/') < 0) return false;
        return text.contains("/data/") || text.contains("/sessions/") || text.contains("/acp-work/") || text.contains("../user/") || !workDir.isEmpty() && text.contains(workDir);
    }

    private static String clean(String workDir) {
        if (workDir == null) return "";
        String w = workDir;
        while (w.length() > 1 && w.endsWith("/")) w = w.substring(0, w.length() - 1);
        return w.equals("/") ? "" : w;
    }

    private static String withoutScheme(String path) { return path.startsWith("file://") ? path.substring("file://".length()) : path; }

    private static String join(String... parts) {
        StringBuilder out = new StringBuilder();
        for (String part : parts) {
            if (part == null || part.isEmpty()) continue;
            if (out.length() > 0) out.append(ARROW);
            out.append(part);
        }
        return out.toString();
    }

    /** The part of the path below the folder, without a leading slash ("" for the folder itself). */
    private static String below(String tail) {
        if (tail == null) return "";
        String t = tail;
        while (t.startsWith("/")) t = t.substring(1);
        return t;
    }

    /**
     * The path in the screen's full words, or null when it is not a path of the app's storage (it is then shown as it is).
     *
     * @param workDir this task's folder as the device reports it (snapshot {@code work_dir}); "" if not known yet
     * @param taskId  this task's id, to tell it from another task's folder when the folder is not known; "" if not known
     */
    static String describe(String real, String workDir, String taskId) {
        String path = withoutScheme(real);
        String work = clean(workDir);
        if (!work.isEmpty() && (path.equals(work) || path.startsWith(work + "/"))) return join(WORKSPACE, THIS_TASK, below(path.substring(work.length())));
        Matcher task = TASK.matcher(path);
        if (task.matches()) {
            String id = task.group(1) != null ? task.group(1) : task.group(2);
            return join(WORKSPACE, id.equals(taskId) ? THIS_TASK : ANOTHER_TASK, below(task.group(3)));
        }
        Matcher app = APP.matcher(path);
        if (app.matches()) {
            int files = path.indexOf("/files");
            return join(WORKSPACE, APP_FILES, below(path.substring(files + "/files".length())));
        }
        return null;
    }

    /**
     * The path as one short line: inside this task's folder it is the name relative to the folder ("src/main.c"; the folder itself is "This task"), any
     * other path of the app's storage is {@link #describe}d, and a path that is not the app's own is returned unchanged.
     */
    static String inTask(String real, String workDir, String taskId) {
        String path = withoutScheme(real);
        String work = clean(workDir);
        if (!work.isEmpty() && (path.equals(work) || path.startsWith(work + "/"))) {
            String rest = below(path.substring(work.length()));
            return rest.isEmpty() ? THIS_TASK : rest;
        }
        Matcher task = TASK.matcher(path);
        if (task.matches() && (task.group(1) != null ? task.group(1) : task.group(2)).equals(taskId)) {
            String rest = below(task.group(3));
            return rest.isEmpty() ? THIS_TASK : rest;
        }
        String full = describe(real, workDir, taskId);
        return full == null ? real : full;
    }

    /** Every path of the app's storage in the text, in order, with what to show for it. {@code full}: the full form, else the short one. */
    static List<Hit> find(String text, String workDir, String taskId, boolean full) {
        List<Hit> out = new ArrayList<>();
        String work = clean(workDir);
        if (!maybe(text, work)) return out;
        int from = 0;
        while (from < text.length()) {
            int start = -1, end = -1;
            Matcher task = TASK.matcher(text), app = APP.matcher(text);
            if (!work.isEmpty()) {
                int at = text.indexOf(work, from);
                if (at >= 0) { // this task's folder, whatever the layout of the device
                    int stop = tailEnd(text, at + work.length());
                    if (stop >= 0) { start = at; end = stop; }
                }
            }
            if (task.find(from) && (start < 0 || task.start() < start || task.start() == start && task.end() > end)) { start = task.start(); end = task.end(); }
            if (app.find(from) && (start < 0 || app.start() < start || app.start() == start && app.end() > end)) { start = app.start(); end = app.end(); }
            if (start < 0) break;
            // A file: scheme in front belongs to the path; a trailing dot is the end of a sentence, not of a name.
            if (start >= "file://".length() && text.startsWith("file://", start - "file://".length())) start -= "file://".length();
            while (end > start && ".".indexOf(text.charAt(end - 1)) >= 0) end--;
            String real = text.substring(start, end);
            String shown = full ? describe(real, workDir, taskId) : inTask(real, workDir, taskId);
            if (shown != null && !shown.equals(real)) out.add(new Hit(start, end, withoutScheme(real), shown));
            from = Math.max(end, start + 1);
        }
        return out;
    }

    /** The end of a path that continues after {@code at} (a slash and more path characters), or {@code at} itself when the folder ends there; -1 if the name goes on (a longer folder name). */
    private static int tailEnd(String text, int at) {
        if (at >= text.length()) return at;
        char next = text.charAt(at);
        if (next != '/') return Character.isLetterOrDigit(next) || next == '_' || next == '-' || next == '.' ? -1 : at;
        int i = at + 1;
        while (i < text.length() && isPathChar(text.charAt(i))) i++;
        return i;
    }

    private static boolean isPathChar(char c) { return !(Character.isWhitespace(c) || "\"'`<>()[]{},;:|*?".indexOf(c) >= 0); }

    /** The text with every path of the app's storage replaced by what the screen shows for it. */
    static String rewrite(String text, String workDir, String taskId, boolean full) {
        List<Hit> hits = find(text, workDir, taskId, full);
        if (hits.isEmpty()) return text;
        StringBuilder out = new StringBuilder();
        int at = 0;
        for (Hit hit : hits) {
            out.append(text, at, hit.start).append(hit.shown);
            at = hit.end;
        }
        return out.append(text, at, text.length()).toString();
    }
}
