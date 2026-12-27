package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.function.Function;
import java.util.regex.Pattern;

/**
 * Which links of the unpacked Mistral Vibe runtime (files/vibe-runtime/&lt;sha256&gt;/, links.json) must be made again. Each link points
 * at a file of the app's native library folder by absolute path, and Android gives every install a new random folder
 * (/data/app/~~&lt;random&gt;/...), so after `adb install -r` or an update the links of an earlier install are dangling although the
 * unpacked runtime (named by the digest of its ZIP, which did not change) is complete. HarnessDevice.prepareVibeRuntime therefore checks the links on
 * every prepare, like the musl library folder's. No Android classes: the workstation runs it (tests/VibeLinksCheck.java).
 */
final class VibeLinks {
    private static final Pattern NAME = Pattern.compile("libvibe_[A-Za-z0-9_.-]+\\.so");
    private static final Pattern PATH = Pattern.compile("[A-Za-z0-9_+.-]+(/[A-Za-z0-9_+.-]+)*");

    private VibeLinks() { }

    /**
     * {link file in the runtime -> its target in libDir} for every entry (links.json is keyed by the link's place in the runtime: one library can have several) of links.json whose link is missing or reads another text than
     * the target now wanted. {@code current} gives a link's text (null when there is none). An entry that is not a plain library name
     * to a plain relative path inside the runtime is refused for the whole file.
     */
    static Map<File, File> stale(Map<String, String> links, File runtime, File libDir, Function<File, String> current) throws IOException {
        Map<File, File> result = new LinkedHashMap<>();
        for (Map.Entry<String, String> entry : links.entrySet()) {
            String path = entry.getKey(), name = entry.getValue();
            if (!NAME.matcher(name).matches() || path == null || !PATH.matcher(path).matches() || path.contains("..") || path.startsWith("/"))
                throw new IOException("Invalid Vibe runtime link");
            File link = new File(runtime, path), target = new File(libDir, name);
            if (!target.getAbsolutePath().equals(current.apply(link))) result.put(link, target);
        }
        return result;
    }

    /** What prepare needs from the device: files, the archive, links.json and symlinks. HarnessDevice implements it; the workstation test uses a stub. */
    interface Steps {
        void deleteTree(File file) throws Exception;
        File directory(File directory) throws Exception;
        /** Unpacks the runtime ZIP (links.json included) into the temporary directory. */
        void unpack(File temporary) throws Exception;
        /** links.json of the unpacked runtime: {link's place in the runtime -> library name}. */
        Map<String, String> links(File runtime) throws Exception;
        /** A link's text, or null when there is none. */
        String readLink(File link);
        void symlink(File target, File link) throws Exception;
        /** Writes the completeness marker (the runtime's digest). */
        void marker(File marker) throws Exception;
    }

    /**
     * The unpacked runtime for this digest under root, complete: unpacked once (the marker ".complete" decides), and its links checked and made on every call.
     * The marker is written last, after links.json is validated and every link is made: a failure on the way leaves no marker, so the next call unpacks again
     * instead of trusting a half-linked tree.
     */
    static File prepare(File root, String digest, File libDir, Steps steps) throws Exception {
        File target = new File(root, digest), marker = new File(target, ".complete");
        boolean unpack = !marker.isFile();
        if (unpack) {
            steps.deleteTree(target);
            File temporary = steps.directory(new File(root, ".extract-" + System.nanoTime()));
            steps.unpack(temporary);
            if (!temporary.renameTo(target)) throw new IOException("Cannot publish Vibe runtime");
        }
        // Every call, not only after the unpack: the links name the library folder of one install, and Android gives each install a new one.
        for (Map.Entry<File, File> stale : stale(steps.links(target), target, libDir, new Function<File, String>() {
            @Override public String apply(File link) { return steps.readLink(link); }
        }).entrySet()) {
            steps.directory(stale.getKey().getParentFile());
            steps.symlink(stale.getValue(), stale.getKey());
        }
        if (unpack) steps.marker(marker);
        return target;
    }
}
