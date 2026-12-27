package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.system.Os;
import com.vokativ.phoneagent.lab.HarnessEnv;
import com.vokativ.phoneagent.lab.LabFiles;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Map;

import static com.vokativ.phoneagent.lab.LabFiles.*;

/**
 * The app's side of HarnessLaunch.Platform: the APK's assets, its native library directory, the toolset under files/usr and
 * the network's DNS servers. Used by SessionRunner (jobs, sign-ins, lab tasks) and by the ACP launcher, one instance per
 * session. The code was moved out of SessionRunner unchanged (prepareLdPath, requireModule, preparePiRuntime and the DNS read
 * of muslCommand).
 */
final class HarnessDevice implements HarnessLaunch.Platform {
    private final Context context;
    private HarnessEnv tools;
    private File toolsDir; // the library folder {@link #tools} was made for

    /** The application context: a session must not keep an activity alive. */
    HarnessDevice(Context context) { this.context = context.getApplicationContext(); }

    @Override public File filesDir() { return context.getFilesDir(); }
    @Override public File nativeFile(String name) { return new File(nativeDir(), name); }
    @Override public File directory(File dir) throws IOException { return LabFiles.directory(dir); }
    @Override public void symlink(File target, File link) throws Exception { LabFiles.symlink(target, link); }
    @Override public void deleteTree(File file) { LabFiles.deleteTree(file); }
    @Override public void write(File file, byte[] bytes) throws IOException { LabFiles.write(file, bytes); }

    private File nativeDir() { return HarnessEnv.nativeDir(context); }

    @Override public String packageName() { return context.getPackageName(); }

    /** The packaged toolset (the first call extracts it and makes its links); later calls return the same one. */
    private HarnessEnv tools() throws Exception {
        File now = nativeDir();
        if (tools == null || !now.equals(toolsDir)) { // Google Play added a module meanwhile: the folder moved, and the links with it
            tools = HarnessEnv.prepare(context, "tools-map.json", "tools-tree.zip");
            toolsDir = now;
        }
        return tools;
    }

    @Override public File toolsBin() throws Exception { return tools().bin; }

    @Override public Map<String, String> toolEnv(File home, File tmp) throws Exception { return tools().toolEnv(home, tmp); }

    /** Throws a plain sentence when this harness is a Play feature module that is not installed (HarnessModules.java). */
    private void requireModule(String harness) throws Exception {
        String missing = ModuleStore.missing(context, harness);
        if (missing != null) throw new IOException(missing);
        String[] splits = context.getPackageManager().getPackageInfo(context.getPackageName(), 0).splitNames;
        HarnessModules.require(harness, nativeDir(), splits == null ? null : Arrays.asList(splits));
    }

    @Override public void prepareLdPath(String harness) throws Exception {
        File ldpath = directory(new File(context.getFilesDir(), "ldpath"));
        requireModule(harness); // Play build: a harness shipped as a feature module must be on disk first (docs/PLAY_MODULES.md); no-op in the lab APK
        JSONArray map = new JSONArray(new String(readAsset("native-map.json"), StandardCharsets.UTF_8));
        for (int i = 0; i < map.length(); i++) {
            JSONObject item = map.getJSONObject(i);
            String needed = item.getString("needed_name"), filename = item.getString("extracted_filename");
            if (!needed.matches("lib[A-Za-z0-9_+.-]+") || !filename.matches("lib[A-Za-z0-9_+.-]+\\.so")) throw new IOException("Invalid native map entry");
            if (needed.equals(filename)) continue;
            File link = new File(ldpath, needed);
            String target = nativeFile(filename).getAbsolutePath();
            try { if (target.equals(Os.readlink(link.getAbsolutePath()))) continue; } catch (Exception ignored) { }
            link.delete();
            Os.symlink(target, link.getAbsolutePath());
        }
    }

    @Override public File preparePiRuntime() throws Exception {
        JSONObject provenance = new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8));
        String digest = provenance.getJSONObject("pi_runtime").getJSONObject("zip").getString("sha256");
        if (!digest.matches("[0-9a-f]{64}")) throw new IOException("Invalid runtime digest");
        File root = directory(new File(context.getFilesDir(), "pi-runtime"));
        File target = new File(root, digest), marker = new File(target, ".complete");
        if (!marker.isFile()) {
            deleteTree(target);
            File temporary = directory(new File(root, ".extract-" + System.nanoTime()));
            unzip(HarnessEnv.openArchive(context, "pi-runtime.zip"), temporary, false);
            if (!temporary.renameTo(target)) throw new IOException("Cannot publish Pi runtime");
            write(marker, digest.getBytes(StandardCharsets.UTF_8));
        }
        write(new File(target, "pi-login.mjs"), readAsset("pi-login.mjs"));
        return target;
    }

    /** The adapters' npm packages (docs/ACP.md, milestone 2): files/acp-runtime/&lt;zip sha256 from build-provenance.json&gt;/, see AcpRuntime. */
    @Override public File prepareAcpRuntime() throws Exception {
        JSONObject runtime = acpRuntimeRecord();
        if (runtime == null) throw new IOException("The adapter runtime is not in this build");
        String digest = runtime.getJSONObject("zip").getString("sha256");
        return AcpRuntime.prepare(new File(context.getFilesDir(), "acp-runtime"), digest, new AcpRuntime.Source() {
            @Override public java.io.InputStream open() throws IOException { return HarnessEnv.openArchive(context, "acp-runtime.zip"); }
        });
    }

    /**
     * Unpacks libvibe_runtime.so (a ZIP of every file of the runtime that is not an ELF, and links.json) once per build into
     * files/vibe-runtime/&lt;sha256&gt;/, then links every ELF library back under its place in the runtime: Android only maps code from
     * the packaged library folder, and Python and the loader want the files at their usual paths. The vault checks the tree
     * (Vault.TREES, link texts included) before each session and deletes it if it changed, so it is unpacked again. The links are
     * checked on every call (VibeLinks) and made again when an install has moved the library folder. Moved out of SessionRunner
     * as the Mistral Vibe branch wrote it (prepareVibeRuntime); jobs, sign-ins and ACP sessions all call it.
     */
    @Override public File prepareVibeRuntime() throws Exception {
        JSONObject provenance = new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8));
        String digest = provenance.getJSONObject("vibe_runtime").getJSONObject("runtime_zip").getString("sha256");
        if (!digest.matches("[0-9a-f]{64}")) throw new IOException("Invalid runtime digest");
        File root = directory(new File(context.getFilesDir(), "vibe-runtime"));
        File[] old = root.listFiles();
        if (old != null) for (File entry : old) if (!entry.getName().equals(digest) && !entry.getName().startsWith(".extract-")) deleteTree(entry);
        return VibeLinks.prepare(root, digest, nativeDir(), new VibeLinks.Steps() {
            @Override public void deleteTree(File file) { LabFiles.deleteTree(file); }
            @Override public File directory(File directory) throws IOException { return LabFiles.directory(directory); }
            @Override public void unpack(File temporary) throws Exception {
                try (java.io.InputStream archive = new java.io.FileInputStream(nativeFile("libvibe_runtime.so"))) { unzip(archive, temporary, false); }
            }
            @Override public Map<String, String> links(File runtime) throws Exception {
                JSONObject links = new JSONObject(new String(readLimited(new File(runtime, "links.json"), 1 << 20), StandardCharsets.UTF_8)).getJSONObject("links");
                Map<String, String> wanted = new java.util.LinkedHashMap<>();
                for (java.util.Iterator<String> names = links.keys(); names.hasNext(); ) { String path = names.next(); wanted.put(path, links.getString(path)); }
                return wanted;
            }
            @Override public String readLink(File link) { try { return Os.readlink(link.getAbsolutePath()); } catch (Exception none) { return null; } }
            @Override public void symlink(File target, File link) throws Exception { LabFiles.symlink(target, link); }
            @Override public void marker(File marker) throws IOException { LabFiles.write(marker, digest.getBytes(StandardCharsets.UTF_8)); }
        });
    }

    /** The packaged Mistral Vibe's version (build-provenance.json vibe_runtime.version), or null. */
    String vibeVersion() {
        try {
            String version = new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8)).getJSONObject("vibe_runtime").optString("version", "");
            return version.isEmpty() ? null : version;
        } catch (Exception missing) {
            return null;
        }
    }

    /** The "acp_runtime" object of build-provenance.json, or null if this APK has no adapter runtime (asset or record missing). */
    JSONObject acpRuntimeRecord() {
        try {
            JSONObject runtime = new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8)).optJSONObject("acp_runtime");
            if (runtime == null || runtime.optJSONObject("zip") == null) return null;
            return HarnessEnv.hasArchive(context, "acp-runtime.zip") ? runtime : null;
        } catch (Exception missing) {
            return null;
        }
    }

    /** The version of one adapter package ("@agentclientprotocol/codex-acp") from build-provenance.json, or null. */
    String acpPackageVersion(String packageName) {
        JSONObject runtime = acpRuntimeRecord();
        JSONObject packages = runtime == null ? null : runtime.optJSONObject("packages");
        JSONObject entry = packages == null ? null : packages.optJSONObject(packageName);
        String version = entry == null ? null : entry.optString("version", "");
        return version == null || version.isEmpty() ? null : version;
    }

    /** True if a file of the native library directory exists (the harness's binary is in this build). */
    boolean hasNative(String name) { return nativeFile(name).isFile(); }

    @Override public void writeScript(File file, byte[] bytes) throws IOException {
        LabFiles.write(file, bytes);
        try { Os.chmod(file.getAbsolutePath(), 0700); } catch (Exception ignored) { } // the kernel will refuse to exec it anyway (see HarnessLaunch.acpCommand)
    }

    @Override public String ompVersion() throws Exception {
        return new JSONObject(new String(readAsset("build-provenance.json"), StandardCharsets.UTF_8))
            .getJSONObject("harnesses").getJSONObject("omp").getString("version");
    }

    @Override public String dnsServers() {
        ConnectivityManager cm = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        LinkProperties link = cm.getLinkProperties(cm.getActiveNetwork());
        StringBuilder dns = new StringBuilder();
        if (link != null) for (InetAddress server : link.getDnsServers()) {
            if (dns.length() > 0) dns.append(',');
            dns.append(server.getHostAddress().replaceAll("%.*$", ""));
        }
        return dns.toString();
    }

    @Override public byte[] readAsset(String name) throws IOException { return LabFiles.readAsset(context, name); }
}
