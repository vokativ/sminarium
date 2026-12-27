package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * A task's folder as the Files screen browses it (docs/PHONE_CLIENT.md "The Files screen", design 24 November 2026 section 2.2): the host's flat list
 * of relative paths turned into a tree that is never held as a tree. {@link Listing#parse} reads the list route's reply; {@link Listing#view} gives
 * one folder (sub-folders first, with their recursive file counts, then its files newest first) or, for a search, the whole task as one flat list;
 * {@link Listing#crumbs} the breadcrumbs. Files in generated or cache folders (node_modules, build, __pycache__ ...) are in neither the tree nor a
 * search until the screen asks for them ({@code includeGenerated}).
 *
 * <p>Paths use "/" and are relative to the task's folder; the host never lists a dot-name, and a name that would climb out ("..") is dropped here too.
 * Names compare in Unicode NFC, lower case ({@link #fold}), so a file saved on a Mac as "Cafe" + combining accent is found by typing "caf\u00e9".
 * Pure Java, no Android classes: checked on the workstation (tests/AcpFoldersCheck.java).
 */
final class AcpFolders {
    /** The filter chips. {@code ALL} is "no filter". */
    static final int ALL = 0, PICTURES = 1, DOCUMENTS = 2, CODE = 3, MEDIA = 4, OTHER = 5;

    private AcpFolders() { }

    /**
     * The folder names the host keeps out of its normal list (the same names as {@code AcpWorkFiles.NOISE}; tests/test_acp_outputs.py compares the two): a file
     * below one of them is listed only when the list is asked for with {@code generated=1}.
     */
    static final Set<String> NOISE = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(".git", "node_modules", "__pycache__", ".venv", "build", "dist", "target", ".cache")));

    /** True when a folder part of the relative path ({@code path} without its last part, the file's name) is one of {@link #NOISE}: the host lists the file only with {@code generated=1}. */
    static boolean inNoiseFolder(String path) {
        String cleaned = path == null ? null : Listing.clean(path);
        if (cleaned == null) return false;
        String[] parts = cleaned.split("/");
        for (int i = 0; i < parts.length - 1; i++) if (NOISE.contains(parts[i])) return true;
        return false;
    }

    /** One call of the host's list route: the normal list, or (with {@code generated}) the one that also holds what is under node_modules, build and the like. */
    interface Lister { Listing list(boolean generated) throws IOException; }

    /**
     * The host's entry for a file a link of the conversation names, so its size (for display) and its {@code secret_hint} are known: looked up in the normal list and, when it is
     * not there, once more in the list with the generated folders; a path under a {@link #NOISE} folder asks for that list at once. Null when neither has it.
     * An {@link IOException} of the first call is the caller's (an older host, offline); the second is only asked after the first succeeded.
     */
    static Item findLinked(Lister lister, String path) throws IOException {
        if (path == null || Listing.clean(path) == null) return null;
        boolean generated = inNoiseFolder(path);
        Item found = lister.list(generated).findLinked(path);
        if (found != null || generated) return found;
        return lister.list(true).findLinked(path);
    }

    /**
     * The listing's path for a link's file name. The name is already decoded (AcpDocs.relativeToWork decoded the link once): it is never decoded again, so a file literally
     * named {@code report%20final.txt} is that file and not {@code report final.txt}. The path is made canonical the way the file request makes it ({@link AcpUri#relativePath}: empty and "."
     * segments go, so {@code ./notes//report.txt} is {@code notes/report.txt}), so the list lookups, the secret warning and the request name the same file. A path the request would refuse
     * (a dot-leading segment, a backslash, ...) keeps only its leading "./" removed and is refused there.
     */
    static String linkedPath(String decoded) {
        String canonical = AcpUri.relativePath(decoded);
        if (canonical != null) return canonical;
        String path = decoded;
        while (path.startsWith("./")) path = path.substring(2);
        return path;
    }

    /**
     * Whether the Files screen, opened for a link of the conversation, asks once more with the generated folders: the file {@code wanted} (relative) is not in the list shown
     * and that list left some out (it names generated folders it did not enter, or it was cut at the host's bounds), and the generated list was not already asked.
     */
    static boolean askGeneratedForLink(Listing shown, String wanted, boolean generatedLoaded) {
        if (wanted == null || generatedLoaded || shown.find(wanted) != null) return false;
        return !shown.hidden.isEmpty() || shown.truncated;
    }

    /**
     * Whether a refusal of the list route means the host has no such route (an older app, Linux mode): a 404 that is not the host's "this task's folder is gone"
     * ({@code work_dir_exists: false}). The Files screen then shows the tar list; a link of the conversation does the same.
     */
    static boolean routeMissing(int status, Map<String, Object> body) {
        return status == 404 && !(AcpValues.has(body, "work_dir_exists") && !AcpValues.bool(body, "work_dir_exists", true));
    }

    /** Which chip a file name belongs to; one group per name, from {@link AcpFileTypes}. Scripts the app never opens are still code to read. */
    static int group(String name) {
        switch (AcpFileTypes.kind(name)) {
            case AcpFileTypes.PICTURE: case AcpFileTypes.SVG: return PICTURES;
            case AcpFileTypes.PDF: case AcpFileTypes.OFFICE: return DOCUMENTS;
            case AcpFileTypes.TEXT: case AcpFileTypes.HTML: return CODE;
            case AcpFileTypes.AUDIO: case AcpFileTypes.VIDEO: return MEDIA;
            case AcpFileTypes.EXECUTABLE: return isScript(name) ? CODE : OTHER;
            default: return OTHER;
        }
    }

    private static boolean isScript(String name) {
        String ext = AcpFileTypes.extension(name);
        return ext.equals("py") || ext.equals("sh") || ext.equals("bash") || ext.equals("zsh") || ext.equals("bat") || ext.equals("cmd") || ext.equals("ps1");
    }

    /** NFC and lower case, for comparing a typed query with a file name. */
    static String fold(String text) { return Normalizer.normalize(text, Normalizer.Form.NFC).toLowerCase(Locale.ROOT); }

    /** The folder part of a relative path: "" for a file at the top. */
    static String parentOf(String path) {
        int slash = path.lastIndexOf('/');
        return slash < 0 ? "" : path.substring(0, slash);
    }

    static String nameOf(String path) { return path.substring(path.lastIndexOf('/') + 1); }

    /** One file of the list. */
    static final class Item {
        final String path, name, parent;
        final long size;
        final double mtime;
        final boolean secret, changed, generated;
        final int group;

        Item(String path, long size, double mtime, boolean secret, boolean changed, boolean generated) {
            this.path = path;
            this.name = nameOf(path);
            this.parent = parentOf(path);
            this.size = size;
            this.mtime = mtime;
            this.secret = secret;
            this.changed = changed;
            this.generated = generated;
            this.group = AcpFolders.group(this.name);
        }
    }

    /** A sub-folder row: its full relative path, its own name and how many files are in it at any depth (after the filter). */
    static final class Folder {
        final String path, name;
        final int files;

        Folder(String path, int files) { this.path = path; this.name = nameOf(path); this.files = files; }
    }

    /** A folder of generated or cache files the host keeps out of the list: its path and its file count. */
    static final class Hidden {
        final String path;
        final int files;

        Hidden(String path, int files) { this.path = path; this.files = files; }
    }

    /** A breadcrumb: the folder's name ("" for the task root, which the screen words) and its path. */
    static final class Crumb {
        final String name, path;

        Crumb(String name, String path) { this.name = name; this.path = path; }
    }

    /** What the screen draws for one folder or one search. {@code files} is already filtered and ordered. */
    static final class Page {
        final List<Folder> folders;
        final List<Item> files;
        final boolean searching;

        Page(List<Folder> folders, List<Item> files, boolean searching) { this.folders = folders; this.files = files; this.searching = searching; }

        boolean empty() { return folders.isEmpty() && files.isEmpty(); }
    }

    /** The pictures of one folder for the grid: {@code folder} is the folder's path ("" for the task root) and {@code items} its pictures, newest first. */
    static final class PictureGroup {
        final String folder;
        final List<Item> items;

        PictureGroup(String folder, List<Item> items) { this.folder = folder; this.items = items; }
    }

    private static final Comparator<Item> NEWEST = new Comparator<Item>() {
        @Override public int compare(Item a, Item b) {
            int byTime = Double.compare(b.mtime, a.mtime);
            return byTime != 0 ? byTime : compareNames(a.name, b.name, a.path, b.path);
        }
    };

    private static int compareNames(String a, String b, String pathA, String pathB) {
        int byName = fold(a).compareTo(fold(b));
        return byName != 0 ? byName : pathA.compareTo(pathB);
    }

    /** The host's list reply (docs/ACP.md): the clock, whether the folder is there, and every file with its path. */
    static final class Listing {
        final double now;
        final boolean workDirExists, truncated;
        final List<Item> all;
        final List<Hidden> hidden;

        Listing(double now, boolean workDirExists, boolean truncated, List<Item> all, List<Hidden> hidden) {
            this.now = now;
            this.workDirExists = workDirExists;
            this.truncated = truncated;
            this.all = all;
            this.hidden = hidden;
        }

        /**
         * Reads the reply. A file with no usable path, or a path with an empty or ".." part, is dropped; a file under one of {@code generated} counts as
         * generated even when the host did not mark it.
         */
        static Listing parse(Map<String, Object> reply) {
            List<Hidden> hidden = new ArrayList<>();
            for (Map<String, Object> one : AcpValues.maps(reply.get("generated"))) {
                String path = clean(AcpValues.str(one, "path"));
                if (path != null && !path.isEmpty()) hidden.add(new Hidden(path, (int) AcpValues.lng(one, "files", 0)));
            }
            List<Item> files = new ArrayList<>();
            for (Map<String, Object> one : AcpValues.maps(reply.get("entries"))) {
                String path = clean(AcpValues.str(one, "path"));
                if (path == null || path.isEmpty()) continue;
                boolean generated = AcpValues.bool(one, "generated", false);
                for (Hidden h : hidden) if (path.startsWith(h.path + "/")) generated = true;
                files.add(new Item(path, Math.max(0, AcpValues.lng(one, "size", 0)), AcpValues.dbl(one, "mtime", 0), AcpValues.bool(one, "secret_hint", false),
                        AcpValues.bool(one, "changed", false), generated));
            }
            return new Listing(AcpValues.dbl(reply, "now", 0), AcpValues.bool(reply, "work_dir_exists", true), AcpValues.bool(reply, "truncated", false), files, hidden);
        }

        /** A relative path with its empty and "." parts removed; null for one that climbs ("..") or holds a backslash or NUL. */
        static String clean(String raw) {
            if (raw.indexOf('\\') >= 0 || raw.indexOf('\0') >= 0) return null;
            StringBuilder out = new StringBuilder();
            for (String part : raw.split("/")) {
                if (part.isEmpty() || part.equals(".")) continue;
                if (part.equals("..")) return null;
                if (out.length() > 0) out.append('/');
                out.append(part);
            }
            return out.toString();
        }

        /** The listed file at {@code path} (as a link to the work folder spells it), or null when the listing does not have it. */
        Item findLinked(String path) {
            String wanted = path == null ? null : clean(path);
            if (wanted == null) return null;
            for (Item file : all) if (file.path.equals(wanted)) return file;
            return null;
        }

        /** Whether a link to {@code path} asks the secret question: the host's hint for a listed file, and the name's own for any (not listed, or no listing). */
        static boolean secretLink(Item found, String path) { return (found != null && found.secret) || AcpFileTypes.isSecretName(path); }

        private boolean shown(Item file, boolean includeGenerated) { return includeGenerated || !file.generated; }

        /** The files that are in the tree and in a search now. */
        List<Item> visible(boolean includeGenerated) {
            List<Item> out = new ArrayList<>();
            for (Item file : all) if (shown(file, includeGenerated)) out.add(file);
            return out;
        }

        /** How many files the task shows now (the number in the header). */
        int count(boolean includeGenerated) { return visible(includeGenerated).size(); }

        /**
         * One folder ({@code dir} "" for the task root), or, when {@code query} has text, every matching file of the whole task as a flat list, newest
         * first. {@code group} narrows both to one chip; a folder with no matching file is not shown. A query matches the file's name only, in any folder.
         */
        Page view(String dir, int group, String query, boolean includeGenerated) {
            String needle = query == null ? "" : fold(query.trim());
            List<Item> files = new ArrayList<>();
            if (!needle.isEmpty()) {
                for (Item file : all) {
                    if (shown(file, includeGenerated) && (group == ALL || file.group == group) && fold(file.name).contains(needle)) files.add(file);
                }
                Collections.sort(files, NEWEST);
                return new Page(Collections.<Folder>emptyList(), files, true);
            }
            String prefix = dir.isEmpty() ? "" : dir + "/";
            Map<String, Integer> counts = new TreeMap<>(new Comparator<String>() {
                @Override public int compare(String a, String b) { return compareNames(a, b, a, b); }
            });
            for (Item file : all) {
                if (!shown(file, includeGenerated) || (group != ALL && file.group != group) || !file.path.startsWith(prefix)) continue;
                String rest = file.path.substring(prefix.length());
                int slash = rest.indexOf('/');
                if (slash < 0) { files.add(file); continue; }
                String child = rest.substring(0, slash);
                Integer was = counts.get(child);
                counts.put(child, was == null ? 1 : was + 1);
            }
            Collections.sort(files, NEWEST);
            List<Folder> folders = new ArrayList<>();
            for (Map.Entry<String, Integer> one : counts.entrySet()) folders.add(new Folder(prefix + one.getKey(), one.getValue()));
            return new Page(folders, files, false);
        }

        /**
         * Every picture of the whole task (the Pictures chip with no search), grouped by the folder each one is in: the task root first, then the other folders in the order of
         * their paths (as {@link #view} orders folders), the pictures of each newest first. Only files of the {@link #PICTURES} group (a picture or an SVG); a file in a generated
         * folder only with {@code includeGenerated}. No picture: an empty list.
         */
        List<PictureGroup> pictureGroups(boolean includeGenerated) {
            Map<String, List<Item>> byFolder = new TreeMap<>(new Comparator<String>() {
                @Override public int compare(String a, String b) { return compareNames(a, b, a, b); }
            });
            List<Item> top = new ArrayList<>();
            for (Item file : all) {
                if (file.group != PICTURES || !shown(file, includeGenerated)) continue;
                if (file.parent.isEmpty()) { top.add(file); continue; }
                List<Item> one = byFolder.get(file.parent);
                if (one == null) { one = new ArrayList<>(); byFolder.put(file.parent, one); }
                one.add(file);
            }
            List<PictureGroup> out = new ArrayList<>();
            if (!top.isEmpty()) { Collections.sort(top, NEWEST); out.add(new PictureGroup("", top)); }
            for (Map.Entry<String, List<Item>> one : byFolder.entrySet()) {
                Collections.sort(one.getValue(), NEWEST);
                out.add(new PictureGroup(one.getKey(), one.getValue()));
            }
            return out;
        }

        /** The breadcrumbs of a folder: the task root first (name ""), then each part, every one with the path that opens it. */
        static List<Crumb> crumbs(String dir) {
            List<Crumb> out = new ArrayList<>();
            out.add(new Crumb("", ""));
            if (dir.isEmpty()) return out;
            StringBuilder path = new StringBuilder();
            for (String part : dir.split("/")) {
                if (path.length() > 0) path.append('/');
                path.append(part);
                out.add(new Crumb(part, path.toString()));
            }
            return out;
        }

        /** Where Back goes from a folder: the folder above; null at the task root. */
        static String up(String dir) { return dir.isEmpty() ? null : parentOf(dir); }

        /** The hidden folders at or below {@code dir} (all of them for the root and for a search), so a folder offers the row only when it has something to show. */
        List<Hidden> hiddenIn(String dir) {
            List<Hidden> out = new ArrayList<>();
            for (Hidden h : hidden) if (dir.isEmpty() || h.path.startsWith(dir + "/")) out.add(h);
            return out;
        }

        /** How many files the hidden folders at or below {@code dir} hold. */
        int hiddenFiles(String dir) {
            int total = 0;
            for (Hidden h : hiddenIn(dir)) total += h.files;
            return total;
        }

        /** The file at {@code path}, or null. */
        Item find(String path) {
            for (Item file : all) if (file.path.equals(path)) return file;
            return null;
        }
    }
}
