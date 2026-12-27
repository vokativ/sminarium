package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * The words of the Files screen and of the "Changed this turn" line (owner-approved mock-up of 24 November 2026, docs/PHONE_CLIENT.md "The Files
 * screen"). Plain Java so the workstation can check the sentences that hold numbers and times. The older words of this screen (the tar listing's
 * fallback) stay in AcpWording.
 */
final class AcpFilesWording {
    private AcpFilesWording() { }

    static final String TITLE = "Files from this task";
    static final String ROOT = "This task";
    static final String ROOT_ICON = "\u2302";
    static final String CRUMB_SEPARATOR = "\u203a";
    static final String SEARCH_HINT = "Search this task";
    static final String SEARCH_SCOPE = "search covers all folders";
    static final String CLEAR_SEARCH = "Clear search";
    static final String SEARCH_ALL_TYPES = "Search all types";

    static final String POINTED = "The agent pointed you to these";
    static final String POINTED_OPEN = "\u2605 Open";
    static final String CHANGED = "Changed this turn";
    static final String CHANGED_TAG = "changed";
    static final String BROWSE = "Browse \u00b7 this task";
    static final String IN_FOLDER = "In this folder";
    static final String ORDER_NOTE = "folders, then files by time";
    static final String ORDER_NEWEST = "newest first";
    static final String SECRET = "May hold a password or key";
    static final String ROW_MENU = "More about this file";
    static final String OTHER_APP = "Other app \u2197";

    static final String MENU_OPEN = "Open";
    static final String MENU_SAVE = "Save to phone";
    static final String MENU_SHARE = "Share";
    static final String MENU_MENTION = "Mention in next message";
    static final String MENU_COPY_NAME = "Copy name";
    static final String NAME_COPIED = "Name copied.";

    static final String SHOW_GENERATED = "Show generated/cache folders";
    static final String HIDE_GENERATED = "Hide generated/cache folders";
    static final String GENERATED_LOADING = "Loading the generated and cache folders\u2026";

    static final String EMPTY_TASK = "No files in this task yet";
    static final String EMPTY_TASK_HELP = "When the agent makes a file in this task's folder, it appears here.";
    static final String EMPTY_FOLDER = "This folder is empty";
    static final String TRUNCATED = "Only the first files are listed.";

    static final String CHANGED_LINE_LABEL = "Changed this turn:";
    static final String CHANGED_ALL = "All files";

    /** Chip labels in the order of AcpFolders.ALL .. OTHER. */
    private static final String[] GROUP = {"All", "Pictures", "Documents", "Code & text", "Media", "Other"};
    /** The kind of file a no-match sentence names ("No documents match ..."), lower case. */
    private static final String[] GROUP_NOUN = {"files", "pictures", "documents", "code and text files", "audio and video files", "other files"};

    static String group(int group) { return GROUP[group]; }

    static String groupNoun(int group) { return GROUP_NOUN[group]; }

    static String count(int files) { return files + (files == 1 ? " file" : " files"); }

    /** The line under the title: the where-words and the number of files. */
    static String subtitle(String where, int files) { return where + " \u00b7 " + count(files); }

    static String matches(int n, int group) {
        String head = n == 1 ? "1 match" : n + " matches";
        return group == AcpFolders.ALL ? head : head + " \u00b7 " + GROUP[group];
    }

    static String noMatch(String query, int group) {
        return "No " + (group == AcpFolders.ALL ? "files" : groupNoun(group)) + " match \u201c" + query.trim() + "\u201d";
    }

    static String noMatchHelp(int files) { return "Searched all " + count(files) + " in this task, in every folder."; }

    static String upTo(String folder) { return "Up to " + folder; }

    static String more(int n) { return n + " more"; }

    static String showMore(int n) { return "Show more (" + n + " left)"; }

    /** A filter with nothing in this folder: "No pictures here". */
    static String noneOfType(int group) { return "No " + groupNoun(group) + " here"; }

    static final String GENERATED_NOT_SEARCHED = "Hidden generated/cache folders are not searched unless they are shown.";

    static String generatedNotSearched() { return GENERATED_NOT_SEARCHED; }

    /** The parent folder under a search result: "This task (top level)" for a file at the top. */
    static String parentLine(String parent) { return parent.isEmpty() ? ROOT + " (top level)" : parent; }

    /** The row's second line: size and age ("18 KB \u00b7 2 min ago"). */
    static String meta(long bytes, double now, double mtime) { return size(bytes) + " \u00b7 " + ago(now, mtime); }

    static String metaInSearch(String parent, long bytes, double now, double mtime) { return "\uD83D\uDCC1 " + parentLine(parent) + " \u00b7 " + meta(bytes, now, mtime); }

    /** "2 hidden: node_modules, __pycache__": the names, each once, at most three. */
    static String generatedNames(List<AcpFolders.Hidden> hidden) {
        List<String> names = new ArrayList<>();
        for (AcpFolders.Hidden one : hidden) {
            String name = AcpFolders.nameOf(one.path);
            if (!names.contains(name)) names.add(name);
        }
        StringBuilder out = new StringBuilder(hidden.size() + " hidden: ");
        for (int i = 0; i < names.size() && i < 3; i++) out.append(i == 0 ? "" : ", ").append(names.get(i));
        if (names.size() > 3) out.append(", \u2026");
        return out.toString();
    }

    static String onlyGenerated(int hidden) { return "Only generated/cache folders are here (" + hidden + " hidden)."; }

    static String gone(String device) { return "The files of this task are no longer on " + Wording.spare(device) + "."; }

    static String bigNote(long bytes) { return bytes > (50L << 20) ? " \u00b7 big" : ""; }

    /** A size as a person says it: "640 KB", "1.4 MB", with " \u00b7 big" above 50 MiB. */
    static String size(long bytes) {
        String text;
        if (bytes < 1024) text = bytes + " B";
        else if (bytes < 1024 * 1024) text = Math.round(bytes / 1024.0) + " KB";
        else if (bytes < 1024L * 1024 * 1024) text = oneDecimal(bytes / 1048576.0, 100) + " MB";
        else text = oneDecimal(bytes / 1073741824.0, 100) + " GB";
        return text + bigNote(bytes);
    }

    private static String oneDecimal(double value, int roundAbove) {
        return value >= roundAbove ? String.valueOf(Math.round(value)) : String.format(Locale.ROOT, "%.1f", value);
    }

    /** The age of a file on the host's clock: "just now", "2 min ago", "3 h ago", "yesterday", "6 days ago", "3 weeks ago", "5 months ago". */
    static String ago(double now, double mtime) {
        double seconds = now - mtime;
        if (!(seconds >= 60)) return "just now";
        if (seconds < 3600) return (int) (seconds / 60) + " min ago";
        if (seconds < 86400) return (int) (seconds / 3600) + " h ago";
        long days = (long) (seconds / 86400);
        if (days < 2) return "yesterday";
        if (days < 14) return days + " days ago";
        if (days < 60) return days / 7 + " weeks ago";
        return days / 30 + " months ago";
    }

    /** What a screen reader says for a file row. */
    static String rowDescription(String name, long bytes, double now, double mtime, boolean secret, boolean changed) {
        return name + ", " + meta(bytes, now, mtime) + (changed ? ", " + CHANGED_TAG : "") + (secret ? ", " + SECRET : "");
    }

    static String folderDescription(String name, int files) { return "Folder " + name + ", " + count(files); }

    static String crumbDescription(String name) { return "Go to " + name; }

    static String chipDescription(String name, long bytes) { return name + ", " + size(bytes) + ". Open"; }

    /** "+3" at the end of the Changed line, as a button. */
    static String changedMore(int n) { return "+" + n + " more"; }
}
