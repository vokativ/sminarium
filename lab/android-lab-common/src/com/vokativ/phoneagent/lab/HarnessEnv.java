package com.vokativ.phoneagent.lab;

import android.content.Context;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * The packaged toolset (lab/android-tools-lab) and the one environment every harness and tool run gets, used by both
 * labs so the two cannot drift apart again (PR #3 review F09). Harness-specific variables (CODEX_HOME, the musl loader,
 * the OMP add-on directory) and TERM stay with the caller.
 */
public final class HarnessEnv {
    public final File files, nativeDir, ldpath, usr, bin, caBundle;

    private HarnessEnv(File files, File nativeDir, File ldpath, File usr, File caBundle) {
        this.files = files; this.nativeDir = nativeDir; this.ldpath = ldpath; this.usr = usr; this.bin = new File(usr, "bin");
        this.caBundle = caBundle;
    }

    /**
     * files/usr from the tree zip plus symlinks to every packaged tool ELF under its real name; soname links in
     * files/ldpath; a PEM bundle of Android's CA store. mapAsset/treeAsset: tools-map.json/tools-tree.zip in the auth
     * lab, native-map.json/tree.zip in the tools lab (the same build output under two names).
     */
    public static HarnessEnv prepare(Context context, String mapAsset, String treeAsset) throws Exception {
        File files = context.getFilesDir(), nativeDir = nativeDir(context);
        File ldpath = LabFiles.directory(new File(files, "ldpath"));
        File usr = prepareTools(context, files, nativeDir, ldpath, mapAsset, treeAsset);
        return new HarnessEnv(files, nativeDir, ldpath, usr, caBundle(files));
    }

    public File nativeFile(String name) { return new File(nativeDir, name); }

    /**
     * The library folder as the package manager has it now. Google Play can add a module to a running app, which moves the folder; the app's own
     * ApplicationInfo may still name the old one.
     */
    public static File nativeDir(Context context) {
        try {
            return new File(context.getPackageManager().getApplicationInfo(context.getPackageName(), 0).nativeLibraryDir);
        } catch (android.content.pm.PackageManager.NameNotFoundException | RuntimeException unavailable) {
            return new File(context.getApplicationInfo().nativeLibraryDir);
        }
    }

    /**
     * The name a large archive has in the library folder of the Google Play build, where it arrives with a module (bundle.py archive_file, the same rule);
     * every other build keeps it as the asset {@code asset}.
     */
    public static String archiveFile(String asset) { return "libpba_" + asset.replaceAll("[^a-z0-9]+", "_") + ".so"; }

    public static java.io.InputStream openArchive(Context context, String asset) throws IOException {
        File delivered = new File(nativeDir(context), archiveFile(asset));
        return delivered.isFile() ? new java.io.FileInputStream(delivered) : context.getAssets().open(asset);
    }

    public static boolean hasArchive(Context context, String asset) {
        try { openArchive(context, asset).close(); return true; } catch (IOException missing) { return false; }
    }

    /** The tool environment. Callers add TERM, their own variables and any harness-specific ones. */
    public Map<String, String> toolEnv(File home, File tmp) throws IOException {
        Map<String, String> env = new LinkedHashMap<>();
        env.put("PATH", bin.getAbsolutePath() + ":/system/bin"); env.put("HOME", home.getAbsolutePath()); env.put("TMPDIR", tmp.getAbsolutePath());
        env.put("LANG", "C.UTF-8"); env.put("SHELL", new File(bin, "bash").getAbsolutePath());
        env.put("LD_LIBRARY_PATH", ldpath.getAbsolutePath() + ":" + nativeDir.getAbsolutePath());
        env.put("ANDROID_DATA", "/data"); env.put("ANDROID_ROOT", "/system");
        env.put("SSL_CERT_DIR", "/system/etc/security/cacerts");
        // Termux-built curl/git default to Termux's CA file; point them at Android's trust store instead.
        env.put("SSL_CERT_FILE", caBundle.getAbsolutePath()); env.put("CURL_CA_BUNDLE", caBundle.getAbsolutePath());
        env.put("GIT_SSL_CAINFO", caBundle.getAbsolutePath()); env.put("GIT_EXEC_PATH", new File(usr, "libexec/git-core").getAbsolutePath());
        env.put("GIT_TEMPLATE_DIR", new File(usr, "share/git-core/templates").getAbsolutePath());
        env.put("GIT_CONFIG_NOSYSTEM", "1"); env.put("GIT_TERMINAL_PROMPT", "0"); env.put("GIT_PAGER", "cat"); env.put("PAGER", "cat");
        // No bytecode written into files/usr: the tree is shared by every harness and must stay as extracted (backlog §7).
        env.put("PYTHONHOME", usr.getAbsolutePath()); env.put("PYTHONDONTWRITEBYTECODE", "1");
        env.put("MAGIC", new File(usr, "share/misc/magic.mgc").getAbsolutePath());
        env.put("MAGICK_CONFIGURE_PATH", new File(usr, "etc/ImageMagick-7").getAbsolutePath() + ":" + new File(usr, "share/ImageMagick-7").getAbsolutePath());
        // OpenSSL's compiled-in module directory is under the Termux prefix (cryptography loads the legacy provider).
        env.put("OPENSSL_MODULES", new File(usr, "lib/ossl-modules").getAbsolutePath());
        // matplotlib: no GUI toolkit on Android; its font cache and config live in app storage.
        env.put("MPLBACKEND", "Agg");
        env.put("MPLCONFIGDIR", LabFiles.directory(new File(files, "mplconfig")).getAbsolutePath());
        // Scripts, downloaded binaries and Termux-compiled paths: see lab/android-tools-lab/native/exec-compat/exec_compat.c.
        env.put("LD_PRELOAD", nativeFile("libexec_compat.so").getAbsolutePath());
        env.put("EXEC_COMPAT_PREFIX", usr.getAbsolutePath());
        return env;
    }

    /** Anything an agent left in files/usr/bin that the map does not name is removed on every prepare. */
    private static File prepareTools(Context context, File files, File nativeDir, File ldpath, String mapAsset, String treeAsset) throws Exception {
        JSONObject map = new JSONObject(new String(LabFiles.readAsset(context, mapAsset), StandardCharsets.UTF_8));
        JSONObject libs = map.getJSONObject("lib");
        for (Iterator<String> it = libs.keys(); it.hasNext(); ) {
            String soname = it.next();
            LabFiles.symlink(new File(nativeDir, libs.getString(soname)), new File(ldpath, soname));
        }
        File usr = new File(files, "usr"), marker = new File(files, "usr.complete");
        String digest = map.getString("tree_zip_sha256");
        String current = marker.isFile() ? new String(LabFiles.readLimited(marker, 128), StandardCharsets.UTF_8) : "";
        if (!digest.equals(current)) {
            LabFiles.deleteTree(usr);
            LabFiles.directory(usr);
            LabFiles.unzip(openArchive(context, treeAsset), usr, true);
            LabFiles.write(marker, digest.getBytes(StandardCharsets.UTF_8));
        }
        JSONObject tree = map.getJSONObject("tree");
        for (Iterator<String> it = tree.keys(); it.hasNext(); ) {
            String path = it.next();
            File link = new File(usr, path);
            LabFiles.directory(link.getParentFile());
            LabFiles.symlink(new File(nativeDir, tree.getString(path)), link);
        }
        File bin = LabFiles.directory(new File(usr, "bin"));
        Set<String> ours = new HashSet<>();
        for (String kind : new String[] {"exec", "alias"}) {
            JSONObject names = map.getJSONObject(kind);
            for (Iterator<String> it = names.keys(); it.hasNext(); ) {
                String name = it.next();
                ours.add(name);
                LabFiles.symlink(new File(nativeDir, names.getString(name)), new File(bin, name));
            }
        }
        JSONArray scripts = map.getJSONArray("scripts");
        for (int i = 0; i < scripts.length(); i++) ours.add(scripts.getString(i));
        // Termux tools run $PREFIX/bin/sh (git aliases, tar's compressor, Python's shell=True); bash serves as sh.
        JSONObject exec = map.getJSONObject("exec");
        LabFiles.symlink(new File(nativeDir, exec.getString("bash")), new File(bin, "sh"));
        ours.add("sh");
        File[] stray = bin.listFiles();
        if (stray != null) for (File entry : stray) if (!ours.contains(entry.getName())) LabFiles.deleteTree(entry);
        File gitCore = LabFiles.directory(new File(usr, "libexec/git-core"));
        LabFiles.symlink(new File(nativeDir, exec.getString("git")), new File(gitCore, "git"));
        String httpTarget = tree.optString("libexec/git-core/git-remote-http", null);
        if (httpTarget != null) LabFiles.symlink(new File(nativeDir, httpTarget), new File(gitCore, "git-remote-https"));
        // bin/python3 links into the APK's library directory, so CPython looks for its standard library there and then
        // at Termux's compiled-in prefix, and only PYTHONHOME helps, which `python3 -I` and `-E` ignore. CPython reads
        // pyvenv.cfg in the parent of the executable's directory in any mode; `home` names the real bin (backlog §20).
        // Rewritten on every prepare: a job runs with this UID and could change it. Anything there that does not read
        // back as exactly this content (a directory, an unreadable, oversized or changed file) is removed first (PR #31
        // review R1-1). If it still cannot be written, prepare goes on: only -I and -E need it (review R2-4).
        byte[] venv = ("home = " + bin.getAbsolutePath() + "\ninclude-system-site-packages = true\n").getBytes(StandardCharsets.UTF_8);
        File config = new File(usr, "pyvenv.cfg");
        byte[] written = null;
        try { if (config.isFile()) written = LabFiles.readLimited(config, 4096); } catch (IOException unreadable) { }
        if (!Arrays.equals(written, venv)) {
            try {
                LabFiles.deleteTree(config);
                LabFiles.write(config, venv);
            } catch (IOException ignored) { }
        }
        // -I and -E also ignore PYTHONDONTWRITEBYTECODE. An empty file named __pycache__ in each package directory makes
        // Python skip writing bytecode there (it cannot create the cache directory), so the shared tree stays as
        // extracted (as PYTHONDONTWRITEBYTECODE intends; review R2-2). Once per tree, removing bytecode a run left
        // before; on failure prepare goes on and the next one tries again.
        File noBytecode = new File(files, "usr.nopyc");
        try {
            String blocked = noBytecode.isFile() ? new String(LabFiles.readLimited(noBytecode, 128), StandardCharsets.UTF_8) : "";
            if (!digest.equals(blocked)) {
                blockBytecode(new File(usr, "lib"));
                LabFiles.write(noBytecode, digest.getBytes(StandardCharsets.UTF_8));
            }
        } catch (IOException retryNextTime) { }
        return usr;
    }

    /** Throws if a directory cannot be listed, so the marker is not written and the next prepare tries again (review R3-4). */
    private static void blockBytecode(File dir) throws IOException {
        File[] entries = dir.listFiles();
        if (entries == null) throw new IOException("Cannot list " + dir);
        boolean python = false;
        for (File entry : entries) {
            if (java.nio.file.Files.isSymbolicLink(entry.toPath()) || entry.getName().equals("__pycache__")) continue;
            if (entry.isDirectory()) blockBytecode(entry);
            else python |= entry.getName().endsWith(".py");
        }
        File cache = new File(dir, "__pycache__");
        if (python && !cache.isFile()) {
            LabFiles.deleteTree(cache);
            if (!cache.createNewFile()) throw new IOException("Cannot create " + cache);
        }
    }

    /** PEM bundle of Android's system CA certificates (each file in cacerts is one PEM certificate), rebuilt daily. */
    private static File caBundle(File files) throws Exception {
        File bundle = new File(files, "cacert.pem");
        File[] certs = new File("/system/etc/security/cacerts").listFiles();
        if (certs == null) throw new IOException("No system CA store");
        // An empty bundle (an interrupted write by an older build) is rebuilt, whatever its age (PR #6 review R2-01).
        if (bundle.isFile() && bundle.length() > 0 && bundle.lastModified() > System.currentTimeMillis() - 86_400_000L) return bundle;
        ByteArrayOutputStream pem = new ByteArrayOutputStream();
        Arrays.sort(certs);
        for (File cert : certs) {
            String text = new String(LabFiles.readLimited(cert, 65536), StandardCharsets.US_ASCII);
            int start = text.indexOf("-----BEGIN CERTIFICATE-----"), end = text.indexOf("-----END CERTIFICATE-----");
            if (start >= 0 && end > start) pem.write((text.substring(start, end + 25) + "\n").getBytes(StandardCharsets.US_ASCII));
        }
        LabFiles.write(bundle, pem.toByteArray());
        return bundle;
    }
}
