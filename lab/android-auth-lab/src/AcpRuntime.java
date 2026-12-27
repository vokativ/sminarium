package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Locale;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Puts the ACP adapters' npm packages (the APK asset acp-runtime.zip) where Node can read them: files/acp-runtime/&lt;sha256&gt;/ with
 * node_modules/&lt;package&gt; at its root. Plain Java so tests/HarnessLaunchCheck.java can run it on a JVM against fake zips; the app
 * calls it from HarnessDevice.prepareAcpRuntime.
 *
 * The directory is named by the zip's SHA-256 from build-provenance.json and written like Pi's runtime: extracted next to its
 * place, renamed into it, and only then marked with ".complete", so an interrupted extraction is redone and a half-written tree
 * is never used. Unlike Pi's, the digest is also checked against the bytes actually read (the whole stream, to its end), so a
 * wrong or damaged asset is refused with a plain sentence instead of running unknown code; and every other directory under
 * the root (an older runtime, a failed extraction) is removed, so the tens of megabytes of one build do not pile up.
 */
final class AcpRuntime {
    private AcpRuntime() { }

    interface Source {
        /** A new stream over the zip's bytes. */
        InputStream open() throws IOException;
    }

    static File prepare(File root, String digest, Source source) throws IOException {
        if (digest == null || !digest.matches("[0-9a-f]{64}")) throw new IOException("Invalid ACP runtime digest");
        if (!root.isDirectory() && !root.mkdirs()) throw new IOException("Cannot create " + root);
        File target = new File(root, digest), marker = new File(target, ".complete");
        if (!marker.isFile()) {
            deleteTree(target);
            File temporary = new File(root, ".extract-" + System.nanoTime());
            if (!temporary.mkdirs()) throw new IOException("Cannot create " + temporary);
            try {
                String actual = extract(source, temporary);
                if (!digest.equals(actual)) throw new IOException("The ACP runtime in this build does not match its digest");
                if (!temporary.renameTo(target)) throw new IOException("Cannot publish the ACP runtime");
            } finally {
                deleteTree(temporary); // after a successful rename it is gone already
            }
            try (OutputStream out = new FileOutputStream(marker)) { out.write(digest.getBytes(StandardCharsets.US_ASCII)); }
        }
        File[] others = root.listFiles();
        if (others != null) for (File other : others) if (!other.getName().equals(digest)) deleteTree(other);
        return target;
    }

    /** Extracts the zip into dir, refusing entries that escape it; returns the SHA-256 of every byte of the stream. */
    private static String extract(Source source, File dir) throws IOException {
        MessageDigest sha;
        try { sha = MessageDigest.getInstance("SHA-256"); } catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
        String root = dir.getCanonicalPath() + File.separator;
        byte[] buffer = new byte[65536];
        try (InputStream raw = source.open(); DigestInputStream in = new DigestInputStream(raw, sha)) {
            ZipInputStream zip = new ZipInputStream(in);
            ZipEntry entry;
            while ((entry = zip.getNextEntry()) != null) {
                File output = new File(dir, entry.getName());
                if (!output.getCanonicalPath().startsWith(root)) throw new IOException("Escaping zip entry " + entry.getName());
                if (entry.isDirectory()) {
                    if (!output.isDirectory() && !output.mkdirs()) throw new IOException("Cannot create " + output);
                    continue;
                }
                File parent = output.getParentFile();
                if (!parent.isDirectory() && !parent.mkdirs()) throw new IOException("Cannot create " + parent);
                try (OutputStream out = new FileOutputStream(output)) {
                    int n;
                    while ((n = zip.read(buffer)) > 0) out.write(buffer, 0, n);
                }
            }
            while (in.read(buffer) >= 0) { } // the central directory at the end is part of the file the digest names
        }
        StringBuilder hex = new StringBuilder();
        for (byte b : sha.digest()) hex.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return hex.toString();
    }

    static void deleteTree(File file) {
        File[] children = file.isDirectory() && !java.nio.file.Files.isSymbolicLink(file.toPath()) ? file.listFiles() : null;
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }
}
