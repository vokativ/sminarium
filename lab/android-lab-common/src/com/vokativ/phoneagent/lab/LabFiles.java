package com.vokativ.phoneagent.lab;

import android.content.Context;
import android.system.Os;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** File helpers shared by both labs. Everything stays under app-private storage with owner-only permissions. */
public final class LabFiles {
    private LabFiles() { }

    public static File directory(File dir) throws IOException {
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Cannot create " + dir);
        try { Os.chmod(dir.getAbsolutePath(), 0700); } catch (Exception ignored) { }
        return dir;
    }

    /** Writes a temporary file, syncs it and renames it over the target, so readers never see a partial file. */
    public static void write(File file, byte[] bytes) throws IOException {
        File temporary = new File(file.getParentFile(), "." + file.getName() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(temporary)) { out.write(bytes); out.getFD().sync(); }
        try { Os.chmod(temporary.getAbsolutePath(), 0600); } catch (Exception ignored) { }
        if (!temporary.renameTo(file)) throw new IOException("Cannot write " + file);
    }

    public static byte[] readLimited(File file, int limit) throws IOException {
        try (InputStream in = new FileInputStream(file)) { return readAll(in, limit); }
    }

    public static byte[] readAsset(Context context, String name) throws IOException {
        try (InputStream in = context.getAssets().open(name)) { return readAll(in, 64 * 1024 * 1024); }
    }

    public static byte[] readAll(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream(); byte[] buffer = new byte[65536]; int n;
        while ((n = in.read(buffer)) > 0) { out.write(buffer, 0, n); if (out.size() > limit) throw new IOException("Input too large"); }
        return out.toByteArray();
    }

    /** Points link at target, replacing whatever was there unless it already points there. */
    public static void symlink(File target, File link) throws Exception {
        try { if (target.getAbsolutePath().equals(Os.readlink(link.getAbsolutePath()))) return; } catch (Exception ignored) { }
        link.delete();
        Os.symlink(target.getAbsolutePath(), link.getAbsolutePath());
    }

    /** Deletes a tree without following symlinks. */
    public static void deleteTree(File file) {
        if (!file.exists() && !isSymlink(file)) return;
        File[] children = file.isDirectory() && !isSymlink(file) ? file.listFiles() : null;
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }

    private static boolean isSymlink(File file) {
        try { return android.system.OsConstants.S_ISLNK(Os.lstat(file.getAbsolutePath()).st_mode); } catch (Exception e) { return false; }
    }

    /** Extracts a zip into into (which must exist), refusing entries that escape it; bin/ entries become executable if asked. */
    public static void unzip(InputStream source, File into, boolean executableBin) throws IOException {
        String root = into.getCanonicalPath() + File.separator;
        try (ZipInputStream zip = new ZipInputStream(source)) {
            ZipEntry entry; byte[] buffer = new byte[65536];
            while ((entry = zip.getNextEntry()) != null) {
                File output = new File(into, entry.getName());
                if (!output.getCanonicalPath().startsWith(root)) throw new IOException("Escaping zip entry " + entry.getName());
                if (entry.isDirectory()) { directory(output); continue; }
                directory(output.getParentFile());
                try (OutputStream out = new FileOutputStream(output)) { int n; while ((n = zip.read(buffer)) > 0) out.write(buffer, 0, n); }
                if (executableBin && entry.getName().startsWith("bin/")) output.setExecutable(true, true);
            }
        }
    }
}
