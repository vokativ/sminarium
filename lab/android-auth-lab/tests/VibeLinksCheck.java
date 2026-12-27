package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * src/VibeLinks.java on the workstation, no Android classes: which links of the unpacked Vibe runtime are made again. The case that
 * broke the tablet (2 November 2026): the runtime is complete and unchanged, but the library folder is the one of a new install, so
 * every link reads the old folder. Prints PASS or FAIL per check (tests/test_vibe_links.py reads them).
 */
public final class VibeLinksCheck {
    /** The device's side of VibeLinks.prepare on a temporary directory: the unpacked tree is only links.json's entries, links are a map of texts. */
    static final class Device implements VibeLinks.Steps {
        final File root;
        Map<String, String> links;
        final java.util.List<String> events = new java.util.ArrayList<>();
        final Map<File, String> state = new HashMap<>();
        int failSymlinkAt, symlinks;

        Device(Map<String, String> links) throws IOException {
            this.links = links;
            this.root = java.nio.file.Files.createTempDirectory("vibe-prepare").toFile();
        }

        @Override public void deleteTree(File file) {
            File[] children = file.listFiles();
            if (children != null) for (File child : children) deleteTree(child);
            file.delete();
        }
        @Override public File directory(File directory) throws IOException {
            if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("mkdirs " + directory);
            return directory;
        }
        @Override public void unpack(File temporary) { events.add("unpack"); }
        @Override public Map<String, String> links(File runtime) { events.add("links"); return links; }
        @Override public String readLink(File link) { return state.get(link); }
        @Override public void symlink(File target, File link) throws IOException {
            String place = link.getPath().substring(link.getPath().indexOf("d1/") + 3);
            events.add("symlink " + place);
            if (failSymlinkAt > 0 && ++symlinks == failSymlinkAt) throw new IOException("the link cannot be made");
            state.put(link, target.getAbsolutePath());
        }
        @Override public void marker(File marker) throws IOException {
            events.add("marker");
            java.nio.file.Files.write(marker.toPath(), "d1".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }
    }
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static Map<String, String> links() {
        Map<String, String> links = new LinkedHashMap<>();
        links.put("glibc/lib/libm.so.6", "libvibe_glibc_libm_so_6.so");
        links.put("py/bin/python3", "libvibe_python_exec.so");
        links.put("py/bin/python", "libvibe_python_exec.so");
        return links;
    }

    /** What the runtime's links read after an install whose library folder was {@code lib}. */
    static Map<File, String> made(File runtime, File lib) {
        Map<File, String> state = new HashMap<>();
        for (Map.Entry<String, String> e : links().entrySet()) state.put(new File(runtime, e.getKey()), new File(lib, e.getValue()).getAbsolutePath());
        return state;
    }

    public static void main(String[] args) {
        File runtime = new File("/data/user/0/app/files/vibe-runtime/abc");
        File oldLib = new File("/data/app/~~OLD==/app-1==/lib/arm64"), newLib = new File("/data/app/~~NEW==/app-2==/lib/arm64");
        check("a fresh runtime has every link to make", () -> expect(VibeLinks.stale(links(), runtime, newLib, f -> null).size() == 3, "three"));
        check("links that read the current folder need nothing", () -> {
            Map<File, String> state = made(runtime, newLib);
            expect(VibeLinks.stale(links(), runtime, newLib, state::get).isEmpty(), "none");
        });
        check("after a reinstall (new library folder, same runtime) every link is made again, to the new folder", () -> {
            Map<File, String> state = made(runtime, oldLib);
            Map<File, File> stale = VibeLinks.stale(links(), runtime, newLib, state::get);
            expect(stale.size() == 3, "all stale");
            expect(stale.get(new File(runtime, "glibc/lib/libm.so.6")).equals(new File(newLib, "libvibe_glibc_libm_so_6.so")), "new target");
        });
        check("only the stale link is made again", () -> {
            Map<File, String> state = made(runtime, newLib);
            state.put(new File(runtime, "py/bin/python3"), new File(oldLib, "libvibe_python_exec.so").getAbsolutePath());
            Map<File, File> stale = VibeLinks.stale(links(), runtime, newLib, state::get);
            expect(stale.size() == 1 && stale.containsKey(new File(runtime, "py/bin/python3")), String.valueOf(stale));
        });
        for (String[] bad : new String[][] {{"libm.so", "glibc/lib/x"}, {"libvibe_x.so", "../escape"}, {"libvibe_x.so", "/abs/path"},
                                            {"libvibe_x.so", "a/../b"}, {"libvibe_x.so", "a b"}, {"libvibe_x.so", null}}) {
            check("an entry that is not a library name to a plain relative path is refused: " + bad[0] + " -> " + bad[1], () -> {
                Map<String, String> links = new LinkedHashMap<>();
                links.put(bad[1], bad[0]);
                try {
                    VibeLinks.stale(links, runtime, newLib, f -> null);
                } catch (IOException refused) {
                    return;
                }
                throw new AssertionError("accepted");
            });
        }

        // VibeLinks.prepare: the completeness marker is the last thing written (first-run review: it was written before links.json was read and the links made).
        check("the marker is written last: after the unpack, links.json and every link", () -> {
            Device device = new Device(links());
            File target = VibeLinks.prepare(device.root, "d1", newLib, device);
            expect(new File(target, ".complete").isFile(), "marker");
            expect(device.events.equals(java.util.Arrays.asList("unpack", "links", "symlink glibc/lib/libm.so.6", "symlink py/bin/python3", "symlink py/bin/python", "marker")), device.events.toString());
        });
        check("a links.json with a bad entry leaves no marker, and the next call unpacks again and finishes", () -> {
            Map<String, String> bad = new LinkedHashMap<>();
            bad.put("../escape", "libvibe_python_exec.so");
            Device device = new Device(bad);
            try {
                VibeLinks.prepare(device.root, "d1", newLib, device);
                throw new AssertionError("accepted");
            } catch (IOException refused) {
                // expected
            }
            expect(!new File(device.root, "d1/.complete").exists(), "no marker after a refusal");
            device.links = links();
            device.events.clear();
            VibeLinks.prepare(device.root, "d1", newLib, device);
            expect(new File(device.root, "d1/.complete").isFile() && device.events.get(0).equals("unpack") && device.events.get(device.events.size() - 1).equals("marker"), device.events.toString());
        });
        check("a link that cannot be made leaves no marker, and the next call unpacks again and finishes", () -> {
            Device device = new Device(links());
            device.failSymlinkAt = 2;
            try {
                VibeLinks.prepare(device.root, "d1", newLib, device);
                throw new AssertionError("a failing link was ignored");
            } catch (IOException failed) {
                // expected
            }
            expect(!new File(device.root, "d1/.complete").exists() && !device.events.contains("marker"), "no marker after a failed link: " + device.events);
            device.failSymlinkAt = 0;
            device.events.clear();
            VibeLinks.prepare(device.root, "d1", newLib, device);
            expect(new File(device.root, "d1/.complete").isFile() && device.events.contains("unpack"), device.events.toString());
        });
        check("a complete runtime is not unpacked again: after a reinstall only the links are made again", () -> {
            Device device = new Device(links());
            VibeLinks.prepare(device.root, "d1", oldLib, device);
            device.events.clear();
            VibeLinks.prepare(device.root, "d1", newLib, device);
            expect(!device.events.contains("unpack") && !device.events.contains("marker") && device.events.size() == 4, device.events.toString()); // links, then three symlinks
            expect(device.state.get(new File(device.root, "d1/py/bin/python3")).equals(new File(newLib, "libvibe_python_exec.so").getAbsolutePath()), "the new library folder");
        });
        System.out.println(failures == 0 ? "ALL PASS" : "FAILURES " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
