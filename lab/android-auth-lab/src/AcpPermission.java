package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * How a permission request (ACP {@code session/request_permission}) is shown: what the agent wants to do, and the choices it offers in the
 * order and weight the card draws them. The agent's own option names are shown as they are (they are its words); the kind ({@code allow_once},
 * {@code allow_always}, {@code reject_once}, {@code reject_always}) only decides the order, the weight and the plain-words note under a
 * choice that lasts longer than this one action. Nothing here answers anything: an answer is the user's tap on one option.
 */
final class AcpPermission {
    enum Kind { ALLOW_ONCE, ALLOW_ALWAYS, REJECT_ONCE, REJECT_ALWAYS, OTHER }

    /** How strongly the card draws a choice. */
    enum Weight { PRIMARY, SECONDARY, QUIET }

    static final class Option {
        final String id, name;
        final Kind kind;

        Option(String id, String name, Kind kind) { this.id = id; this.name = name; this.kind = kind; }

        boolean allows() { return kind == Kind.ALLOW_ONCE || kind == Kind.ALLOW_ALWAYS; }

        /** True for an "always" that the agent itself words as lasting only for the session (Vibe, Codex: "this file only for the session"). */
        boolean forSession() {
            String text = (id + " " + name).toLowerCase(Locale.ROOT);
            return text.contains("session") || text.contains("task");
        }

        /**
         * The label of the button, in the app's one set of words (R6-34: Vibe said "Allow this file only for the session" about a command): by kind, and for a kind
         * the app does not know the agent's own name. What the agent called it stays in {@link #name}, the spoken description and the answer record.
         */
        String label() { return AcpWording.permissionLabel(kind, forSession(), name); }

        /** Lasts beyond this one action: "always". */
        boolean lasting() { return kind == Kind.ALLOW_ALWAYS || kind == Kind.REJECT_ALWAYS; }

        Weight weight() {
            switch (kind) {
                case ALLOW_ONCE: return Weight.PRIMARY;
                case REJECT_ONCE: return Weight.SECONDARY;
                default: return Weight.QUIET;
            }
        }
    }

    final String toolCallId, title, toolKind, command;
    final List<Option> options;
    final List<AcpTimeline.Content> content;
    final List<AcpTimeline.Location> locations;

    private AcpPermission(String toolCallId, String title, String toolKind, String command, List<Option> options, List<AcpTimeline.Content> content, List<AcpTimeline.Location> locations) {
        this.toolCallId = toolCallId; this.title = title; this.toolKind = toolKind; this.command = command; this.options = options; this.content = content; this.locations = locations;
    }

    // --- what a command is for, in a few plain words (R6-33: "a massive directory tree and a big text of Linux commands, even I'm confused") ---------------------

    /** Program names, grouped by what a person would say they are for; the first match of a command line's programs decides, in the order they appear. */
    private static final String[][] PURPOSES = {
        {"read a PDF", "pdftotext", "pdftohtml", "pdfinfo", "pdftoppm", "pdfimages"},
        {"work on a PDF", "mutool", "qpdf"}, // these also write PDFs
        {"convert a document", "libreoffice", "soffice", "unoconv", "pandoc"},
        {"read a file", "cat", "head", "tail", "less", "more", "nl", "wc", "strings", "xxd", "od", "hexdump"},
        {"look through the folders", "ls", "find", "tree", "du", "df", "stat", "file", "pwd", "realpath", "readlink", "basename", "dirname"},
        {"search through files", "grep", "rg", "ag", "egrep", "fgrep"},
        {"work on text", "sed", "awk", "sort", "uniq", "cut", "tr", "diff", "jq", "column"},
        {"check which tools are installed", "which", "type", "whereis", "hash", "command"},
        {"copy or move files", "cp", "mv", "rename", "install", "rsync", "ln"},
        {"delete files", "rm", "rmdir", "unlink", "shred"},
        {"create files or folders", "mkdir", "touch", "tee", "mktemp"},
        {"change file permissions", "chmod", "chown", "chgrp"},
        {"run a script", "python", "python3", "node", "bun", "deno", "ruby", "perl", "php", "lua", "sh", "bash", "zsh", "java"},
        {"use the internet", "curl", "wget", "http", "aria2c"}, // neutral: the same tool uploads as well as downloads (review of #147)
        {"use the network", "ping", "nc", "ssh", "scp", "nslookup", "dig", "traceroute"},
        {"use git", "git", "gh"},
        {"install software", "pip", "pip3", "npm", "npx", "yarn", "pnpm", "apt", "apt-get", "pkg", "cargo", "gem", "uv"},
        {"build software", "make", "cmake", "gcc", "cc", "g++", "clang", "javac", "gradle", "go", "rustc", "tsc"},
        {"pack or unpack files", "tar", "zip", "unzip", "gzip", "gunzip", "bzip2", "xz", "7z", "zcat"},
        {"use a database", "sqlite3"}, // neutral: the same tool writes (review of #147)
        {"check the system", "date", "uname", "env", "printenv", "whoami", "id", "ps", "top", "uptime", "free", "hostname"},
        {"stop a program", "kill", "pkill", "killall"},
    };
    /** Shell built-ins whose arguments are never a program (cd's folder is not a command). */
    private static final Set<String> BUILTINS = new LinkedHashSet<>(java.util.Arrays.asList("cd", "echo", "printf", "export", "set", "unset", "true", "false", "test", "[", "[[", "sleep", "exit", "source", ".", "alias"));
    /** Programs that decide nothing about what a command is for. */
    private static final Set<String> NEUTRAL = new LinkedHashSet<>(java.util.Arrays.asList("cd", "echo", "printf", "export", "set", "unset", "true", "false", "test", "[", "[[", "sleep", "exit", "source", ".", "alias", "time", "sudo", "nohup", "timeout", "env", "xargs"));
    private static final Pattern QUOTED = Pattern.compile("\"[^\"]*\"|'[^']*'");
    private static final Pattern SEPARATORS = Pattern.compile("&&|\\|\\||[;|\\n&]");

    /**
     * What the command's programs are for, at most {@code limit} phrases, in order of appearance, each once ("read a PDF", "check which tools are installed");
     * empty when any program is not recognised or there are more than {@code limit} purposes (the card never names part of a command), and (the card then says only that a program will run). Text inside quotes is ignored, so a word in an argument is not a program.
     */
    static List<String> purposes(String command, int limit) {
        List<String> out = new ArrayList<>();
        if (command == null || command.trim().isEmpty()) return out;
        String bare = QUOTED.matcher(command).replaceAll("''");
        if (bare.indexOf('>') >= 0) return out; // a redirect writes a file, whatever the program: no summary that names only the read
        if (bare.matches("(?s).*\\s-(delete|exec|execdir|ok|fprint\\w*|fls)\\b.*")) return out; // find's actions change things: its name is not a read
        for (String part : SEPARATORS.split(bare)) {
            String program = programOf(part);
            if (program.isEmpty()) continue;
            String found = null;
            for (String[] row : PURPOSES) for (int i = 1; i < row.length && found == null; i++) if (row[i].equals(program)) found = row[0];
            if (found == null) return new ArrayList<>(); // a program the app does not know: no summary rather than a partial one (review of #147)
            if (!out.contains(found)) out.add(found);
        }
        if (out.size() > limit) return new ArrayList<>(); // more than the card can name: it says only that a program runs, never a part of it (review of #147)
        return out;
    }

    /** The program a command segment starts: its first word that is not a variable assignment or a neutral helper, without its folder. */
    private static String programOf(String segment) {
        for (String word : segment.trim().split("\\s+")) {
            if (word.isEmpty() || word.indexOf('=') > 0 && !word.startsWith("/") || word.startsWith("-") || word.startsWith("(") && word.length() == 1) continue;
            String name = word.replaceAll("^[({]+", "");
            name = name.substring(name.lastIndexOf('/') + 1);
            if (BUILTINS.contains(name)) return ""; // cd, echo, export ...: their words are arguments, not programs
            if (name.isEmpty() || NEUTRAL.contains(name)) continue;
            return name.toLowerCase(Locale.ROOT);
        }
        return "";
    }

    /** The first sentence of the card, in plain words: {@code Run a program to read a PDF}, {@code Read AGENTS.md}. {@code place} is the file's short name or empty. */
    String sentence() {
        boolean runs = !command.isEmpty() || toolKind.equals("execute");
        List<String> why = runs ? purposes(command, 3) : new ArrayList<String>();
        String path = locations.isEmpty() ? "" : locations.get(0).path;
        return AcpWording.permissionSentence(toolKind, runs, why, path.substring(path.lastIndexOf('/') + 1));
    }

    /** True if there is a choice to make: a request with no options cannot be answered by a tap, and the card says so. */
    boolean answerable() { return !options.isEmpty(); }

    static Kind kindOf(String name) {
        switch (name) {
            case "allow_once": return Kind.ALLOW_ONCE;
            case "allow_always": return Kind.ALLOW_ALWAYS;
            case "reject_once": return Kind.REJECT_ONCE;
            case "reject_always": return Kind.REJECT_ALWAYS;
            default: return Kind.OTHER;
        }
    }

    /**
     * The model of a request's {@code params}. {@code toolCall} may carry only an id (Vibe): the host fills the snapshot's copy from the
     * earlier tool call, and {@code known} lets the caller fill the rest from the timeline's own tool call of that id, if it has one.
     */
    static AcpPermission of(Map<String, Object> params, AcpTimeline.Tool known) {
        Map<String, Object> call = AcpValues.map(params, "toolCall");
        String title = AcpValues.str(call, "title");
        String kind = AcpValues.str(call, "kind");
        String command = AcpValues.str(AcpValues.map(call, "rawInput"), "command");
        List<AcpTimeline.Content> content = call.get("content") instanceof List ? AcpTimeline.contents(call.get("content")) : new ArrayList<AcpTimeline.Content>();
        List<AcpTimeline.Location> locations = new ArrayList<>();
        for (Map<String, Object> location : AcpValues.maps(call.get("locations"))) {
            String path = AcpValues.str(location, "path");
            if (!path.isEmpty()) locations.add(new AcpTimeline.Location(path, AcpValues.lng(location, "line", 0)));
        }
        if (known != null) {
            if (title.isEmpty()) title = known.title;
            if (kind.isEmpty()) kind = known.kind;
            if (command.isEmpty()) command = known.command;
            if (content.isEmpty()) content = known.content;
            if (locations.isEmpty()) locations = known.locations;
        }
        List<Option> allowOnce = new ArrayList<>(), allowAlways = new ArrayList<>(), rejectOnce = new ArrayList<>(), rejectAlways = new ArrayList<>(), other = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (Map<String, Object> option : AcpValues.maps(params.get("options"))) {
            String id = AcpValues.str(option, "optionId");
            if (id.isEmpty() || !seen.add(id)) continue;
            String name = AcpValues.str(option, "name");
            Kind k = kindOf(AcpValues.str(option, "kind"));
            Option made = new Option(id, name.isEmpty() ? id : name, k);
            switch (k) {
                case ALLOW_ONCE: allowOnce.add(made); break;
                case ALLOW_ALWAYS: allowAlways.add(made); break;
                case REJECT_ONCE: rejectOnce.add(made); break;
                case REJECT_ALWAYS: rejectAlways.add(made); break;
                default: other.add(made);
            }
        }
        List<Option> ordered = new ArrayList<>();
        ordered.addAll(allowOnce); ordered.addAll(rejectOnce); ordered.addAll(allowAlways); ordered.addAll(rejectAlways); ordered.addAll(other);
        return new AcpPermission(AcpValues.str(call, "toolCallId"), title, kind.isEmpty() ? "other" : kind, command, ordered, content, locations);
    }
}
