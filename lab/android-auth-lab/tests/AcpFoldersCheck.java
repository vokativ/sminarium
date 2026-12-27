package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * The Files screen's folder view on the workstation: src/AcpFolders.java (the host's flat list as one folder at a time, folders first with
 * recursive counts, files newest first, breadcrumbs, type filters, task-wide name search, generated folders kept out), src/AcpPointed.java (which
 * listed files the agent pointed to, and what changed this turn) and src/AcpFilesWording.java (sizes and ages). No Android classes. Prints PASS or
 * FAIL per check (tests/test_acp_folders.py reads them), ALL PASS at the end.
 */
public final class AcpFoldersCheck extends AcpKit {
    static final double NOW = 10000;
    static final String WORK = "/data/user/0/com.vokativ.phoneagent.authlab/files/jobserver/acp/sessions/abc123/work";

    static Map<String, Object> e(String path, long size, double mtime, Object... flags) {
        Map<String, Object> entry = o("path", path, "size", size, "mtime", mtime, "secret_hint", false);
        for (int i = 0; i + 1 < flags.length; i += 2) entry.put((String) flags[i], flags[i + 1]);
        return entry;
    }

    @SafeVarargs
    static AcpFolders.Listing listing(Map<String, Object>... entries) { return listing(list(), entries); }

    @SafeVarargs
    static AcpFolders.Listing listing(List<Object> generated, Map<String, Object>... entries) {
        List<Object> all = new ArrayList<>();
        for (Map<String, Object> entry : entries) all.add(entry);
        return AcpFolders.Listing.parse(o("now", NOW, "work_dir_exists", true, "truncated", false, "entries", all, "generated", generated));
    }

    static String xs(int n) {
        char[] chars = new char[n];
        java.util.Arrays.fill(chars, 'x');
        return new String(chars);
    }

    static Map<String, Object> hidden(String path, long files) { return o("path", path, "files", files); }

    /** The sample task of the mock-up: a root with files, analysis/q4 and analysis/raw, assets, data. */
    static AcpFolders.Listing sample() {
        return listing(list(hidden("node_modules", 3000L), hidden("analysis/__pycache__", 2L)),
            e("report.html", 18211, 9880, "changed", true),
            e("price-chart.png", 640000, 9880, "changed", true),
            e("summary.pdf", 96000, 9700, "changed", true),
            e("brief.docx", 41000, 9600, "changed", true),
            e("prices.csv", 2000, 9500, "changed", true),
            e("notes.md", 3000, 6400),
            e("analysis/q4/q4-model.xlsx", 212000, 9760, "changed", true),
            e("analysis/q4/q4-memo.docx", 38000, 9760, "changed", true),
            e("analysis/q4/todo.txt", 1000, 5000),
            e("analysis/q4/charts/a.png", 5000, 4000),
            e("analysis/q4/charts/b.png", 5000, 4100),
            e("analysis/raw/data.csv", 6000, 3000),
            e("assets/archive/2025/price-list-2025.pdf", 310000, 8000),
            e("assets/archive/2025/old-price-notes.md", 3000, 2000),
            e("data/x.json", 100, 7000));
    }

    static String names(List<AcpFolders.Item> items) {
        StringBuilder out = new StringBuilder();
        for (AcpFolders.Item item : items) out.append(out.length() == 0 ? "" : ",").append(item.path);
        return out.toString();
    }

    static String folders(AcpFolders.Page page) {
        StringBuilder out = new StringBuilder();
        for (AcpFolders.Folder folder : page.folders) out.append(out.length() == 0 ? "" : ",").append(folder.path).append(':').append(folder.files);
        return out.toString();
    }

    /** The grid's groups as "folder:path,path;folder:path" ("" is the task root). */
    static String groups(AcpFolders.Listing listing, boolean generated) {
        StringBuilder out = new StringBuilder();
        for (AcpFolders.PictureGroup group : listing.pictureGroups(generated)) out.append(out.length() == 0 ? "" : ";").append(group.folder).append(':').append(names(group.items));
        return out.toString();
    }

    static String pointedNames(AcpFolders.Listing listing, String text, boolean requireChanged, String... links) {
        return names(AcpPointed.pointed(listing, WORK, text, Arrays.asList(links), requireChanged));
    }

    public static void main(String[] args) {
        // --- parsing -------------------------------------------------------------------------------------------------------------------

        check("the reply is read: the host's clock, the flags and every file with its flags", () -> {
            AcpFolders.Listing l = AcpFolders.Listing.parse(o("now", 12.5, "work_dir_exists", true, "truncated", true,
                "entries", list(e("a/b.txt", 7, 3.5, "changed", true, "secret_hint", true, "generated", false))));
            eq(12.5, l.now, "now");
            expect(l.workDirExists && l.truncated, "flags");
            eq(1, l.all.size(), "one file");
            AcpFolders.Item item = l.all.get(0);
            expect(item.path.equals("a/b.txt") && item.name.equals("b.txt") && item.parent.equals("a"), "path parts");
            expect(item.size == 7 && item.mtime == 3.5 && item.changed && item.secret && !item.generated, "fields");
        });

        check("a link to a file of the work folder: the listing's size and hint, else the name's own", () -> {
            AcpFolders.Listing l = AcpFolders.Listing.parse(o("now", 1.0, "entries", list(
                e("deploy/id_rsa", 3400, 1.0, "secret_hint", true), e("notes/a.png", 90_000_000, 1.0), e("conf/app.txt", 12, 1.0, "secret_hint", true), e("data/blob.bin", 5, 1.0))));
            AcpFolders.Item key = l.findLinked("deploy/id_rsa"), big = l.findLinked("./notes//a.png");
            expect(key != null && key.size == 3400, "found by its path");
            expect(big != null && big.size == 90_000_000, "found by a path as a link spells it (./ and //)");
            expect(l.findLinked("nothing.txt") == null && l.findLinked("../x") == null && l.findLinked(null) == null, "not listed, climbing, null");
            expect(AcpFolders.Listing.secretLink(key, "deploy/id_rsa"), "the host says secret");
            expect(AcpFolders.Listing.secretLink(l.findLinked("conf/app.txt"), "conf/app.txt"), "the host's hint on a plain name");
            expect(!AcpFolders.Listing.secretLink(l.findLinked("data/blob.bin"), "data/blob.bin"), "a plain file, listed");
            expect(AcpFolders.Listing.secretLink(null, "id_rsa") && AcpFolders.Listing.secretLink(null, "x/server.pem") && AcpFolders.Listing.secretLink(null, "cert.p12"), "no listing: by name");
            expect(!AcpFolders.Listing.secretLink(null, "report.png"), "no listing, plain name");
        });

        check("a link into a generated folder: the list with the generated folders is asked, once, so its size and secret hint are known", () -> {
            AcpFolders.Listing plain = AcpFolders.Listing.parse(o("now", 1.0, "entries", list(e("src/a.txt", 5, 1.0), e("docs/b.md", 7, 1.0)), "generated", list(o("path", "dist", "files", 2))));
            AcpFolders.Listing full = AcpFolders.Listing.parse(o("now", 1.0, "entries", list(e("src/a.txt", 5, 1.0), e("dist/app.bin", 90_000_000, 1.0), e("dist/id_rsa", 3, 1.0, "secret_hint", true), e("pkg/node_modules/x/k.pem", 9, 1.0, "secret_hint", true))));
            List<Boolean> asked = new ArrayList<>();
            AcpFolders.Lister lister = generated -> { asked.add(generated); return generated ? full : plain; };
            AcpFolders.Item normal = AcpFolders.findLinked(lister, "src/a.txt");
            expect(normal != null && normal.size == 5, "a file of the normal list");
            eq(Arrays.asList(false), asked, "found at once: one call, without the generated folders");
            asked.clear();
            AcpFolders.Item built = AcpFolders.findLinked(lister, "./dist//app.bin");
            expect(built != null && built.size == 90_000_000, "a file under dist/: its size is known, so the 50 MB question is asked");
            eq(Arrays.asList(true), asked, "its first segment is a noise folder: the list with the generated folders at once");
            asked.clear();
            AcpFolders.Item key = AcpFolders.findLinked(lister, "pkg/node_modules/x/k.pem");
            expect(key != null && key.secret, "the host's secret hint for a file below a nested node_modules");
            eq(Arrays.asList(true), asked, "a noise folder anywhere above the file");
            asked.clear();
            AcpFolders.Item late = AcpFolders.findLinked(lister, "out/a.txt");
            eq(null, late, "in neither list");
            eq(Arrays.asList(false, true), asked, "not in the normal list: once more with the generated folders, and no more");
            asked.clear();
            AcpFolders.Item odd = AcpFolders.findLinked(generated -> { asked.add(generated); return generated ? full : plain; }, "reports/dist.bin");
            eq(null, odd, "a name that only looks like a noise folder is no noise folder");
            eq(Arrays.asList(false, true), asked, "so it is found in the normal list or not at all");
            asked.clear();
            eq(null, AcpFolders.findLinked(lister, "../etc/passwd"), "a path that climbs");
            eq(null, AcpFolders.findLinked(lister, null), "no path");
            eq(0, asked.size(), "neither asks the host");
            boolean thrown = false;
            try { AcpFolders.findLinked(generated -> { asked.add(generated); throw new IOException("offline"); }, "src/a.txt"); } catch (IOException offline) { thrown = true; }
            expect(thrown && asked.size() == 1, "the first call failing is the caller's, and no second call follows");
            expect(AcpFolders.inNoiseFolder("node_modules/a/b.js") && AcpFolders.inNoiseFolder("a/.git/config") && AcpFolders.inNoiseFolder("x/__pycache__/m.pyc") && AcpFolders.inNoiseFolder("./build/o.bin"), "noise folders");
            expect(!AcpFolders.inNoiseFolder("build") && !AcpFolders.inNoiseFolder("src/build.txt") && !AcpFolders.inNoiseFolder("a/targets/b") && !AcpFolders.inNoiseFolder("../dist/x") && !AcpFolders.inNoiseFolder(null),
                "a file named like one, a longer name, a path that climbs");
        });

        check("a transfer with its own limit (the Pictures grid's previews, the SVG original) declines a longer or undeclared body before it is read", () -> {
            AcpTransfer preview = new AcpTransfer(false, 8L << 20);
            expect(preview.declared(0) && preview.declared(8L << 20), "up to the limit goes on");
            expect(!preview.declared((8L << 20) + 1) && preview.declined && preview.declaredLength == (8L << 20) + 1, "a bigger file is declined, though under 50 MiB");
            AcpTransfer unknown = new AcpTransfer(false, 8L << 20);
            expect(!unknown.declared(-1) && unknown.declined, "no declared length is declined");
            expect(new AcpTransfer(true, 8L << 20).declared(90L << 20), "a confirmed transfer is the user's");
            expect(new AcpTransfer(false).declared(50L << 20) && !new AcpTransfer(false).declared((50L << 20) + 1), "the default limit is still 50 MiB");
        });

        check("a linked file's size from a list is for display only: the gate is the reply's Content-Length, for every transfer the user has not confirmed", () -> {
            expect(AcpTransfer.withinLimit(0) && AcpTransfer.withinLimit(5) && AcpTransfer.withinLimit(50L << 20), "up to 50 MiB passes");
            expect(!AcpTransfer.withinLimit((50L << 20) + 1) && !AcpTransfer.withinLimit(90L << 20), "over 50 MiB asks");
            expect(!AcpTransfer.withinLimit(-1), "no Content-Length asks");
            AcpTransfer unconfirmed = new AcpTransfer(false); // a file the list said was 5 bytes and that has grown to 90 MiB since
            expect(!unconfirmed.declared(90L << 20) && unconfirmed.declined && unconfirmed.declaredLength == 90L << 20, "a grown file is declined whatever the list said");
            AcpTransfer none = new AcpTransfer(false);
            expect(!none.declared(-1) && none.declined && none.declaredLength == -1, "no declared length is declined");
            AcpTransfer small = new AcpTransfer(false);
            expect(small.declared(1234) && !small.declined, "a small body goes on");
            expect(AcpTransfer.unattended(-1) && AcpTransfer.unattended(0) && AcpTransfer.unattended(90L << 20) && AcpTransfer.unattended(PhoneLink.MAX_DOWNLOAD), "a picture fetch with no transfer: absent length, or up to MAX_DOWNLOAD, no question");
            expect(!AcpTransfer.unattended(PhoneLink.MAX_DOWNLOAD + 1), "over the phone's own limit it is declined");
            AcpTransfer confirmed = new AcpTransfer(true);
            expect(confirmed.declared(900L << 20) && confirmed.declared(-1) && !confirmed.declined, "the user's yes to this transfer lets any body pass");
        });

        check("Cancel closes the transfer's connection, a connection that arrives later is closed at once, and a result is dispatched only while the live state says not cancelled", () -> {
            AcpTransfer transfer = new AcpTransfer(false);
            boolean[] closed = {false};
            transfer.attach(() -> closed[0] = true);
            expect(transfer.mayDispatch(), "running: results may be shown");
            transfer.cancel(); // tapped after the transfer ended and before the screen was told
            expect(closed[0] && transfer.cancelled && !transfer.mayDispatch(), "closed; nothing may be opened, saved, shared or asked");
            boolean[] late = {false};
            boolean refused = false;
            try { transfer.attach(() -> late[0] = true); } catch (IOException cancelled) { refused = true; }
            expect(refused && late[0], "a connection made after Cancel is closed at once and the exchange fails");
            transfer.attach(null);
            transfer.cancel(); // twice: harmless
        });

        check("a link to report%20final.txt opens that file, not report final.txt: the name the link gave is already decoded and is not decoded again", () -> {
            AcpFolders.Listing both = listing(e("report%20final.txt", 11, 1.0), e("report final.txt", 22, 2.0), e("sub/a%2Fb.txt", 3, 1.0));
            eq(11L, both.find(AcpFolders.linkedPath("report%20final.txt")).size, "the literal name");
            eq(22L, both.find(AcpFolders.linkedPath("./report final.txt")).size, "the spaced name, with a leading ./");
            expect(both.find(AcpFolders.linkedPath("sub/a%2Fb.txt")) != null, "a literal escape inside a folder name");
            eq("x/y.txt", AcpFolders.linkedPath("./././x/y.txt"), "leading ./ goes");
        });

        check("a link written ./notes//report.txt is looked up as notes/report.txt in both lists, with the host's secret_hint, and requested under the same path", () -> {
            AcpFolders.Listing shown = listing(e("notes/report.txt", 5, 1.0, "secret_hint", true), e("other.txt", 1, 1.0));
            String path = AcpFolders.linkedPath("./notes//report.txt");
            eq("notes/report.txt", path, "canonical");
            eq(path, AcpUri.relativePath(path), "what the request will send is the same string");
            expect(shown.find(path) != null, "the list lookup finds it");
            expect(AcpFolders.Listing.secretLink(shown.find(path), path), "and the host's secret_hint is applied (the name alone, report.txt, would not warn)");
            expect(AcpFolders.askGeneratedForLink(shown, path, false) == (!shown.hidden.isEmpty() || shown.truncated), "the generated-folders question is asked about the found path");
            eq("a/b.txt", AcpFolders.linkedPath("a/./b.txt"), "a dot segment inside");
            eq("a/b.txt", AcpFolders.linkedPath(".//a///b.txt"), "doubled slashes");
            eq("../x", AcpFolders.linkedPath("../x"), "a path the request refuses is left for it to refuse");
        });

        check("Markdown link extraction is one linear, bounded pass: long text with unfinished links costs its length once, and the targets are the same as before", () -> {
            List<String> got = new ArrayList<>();
            AcpPointed.markdownTargets("see [a](out/a.md) and [b](<out/b c.md> \"t\") and [x]( ) and [c](out/c.md#top)", got);
            eq(Arrays.asList("out/a.md", "out/b c.md", "out/c.md#top"), got, "targets, without brackets or titles; an empty one is skipped");
            StringBuilder evil = new StringBuilder();
            for (int i = 0; i < 40_000; i++) evil.append("[x](  \t");   // an opening with no closing parenthesis: the shape that made a regex retry for every opening
            String malformed = evil.toString();
            long start = System.nanoTime();
            got.clear();
            AcpPointed.markdownTargets(malformed, got);
            AcpPointed.pointed(listing(e("out/a.md", 5, 1.0)), "/w", malformed, null, false);
            expect((System.nanoTime() - start) / 1_000_000L < 1500, "300 KB of unfinished links took " + (System.nanoTime() - start) / 1_000_000L + " ms");
            eq(0, got.size(), "none finished");
            StringBuilder spaced = new StringBuilder("[a](");
            for (int i = 0; i < 100_000; i++) spaced.append(' ');
            spaced.append("x) and [b](out/a.md)");
            got.clear();
            AcpPointed.markdownTargets(spaced.toString(), got);
            eq(Arrays.asList("out/a.md"), got, "a target over the bound is skipped; the next link still counts");
            StringBuilder many = new StringBuilder();
            for (int i = 0; i < 20_000; i++) many.append("](a ");
            many.append(")");
            start = System.nanoTime();
            got.clear();
            AcpPointed.markdownTargets(many.toString(), got);
            expect((System.nanoTime() - start) / 1_000_000L < 1500, "many openings before one closing parenthesis: linear");
        });

        check("the turn the Files screen reads in-process is bounded: text to 64 K characters, 200 links, no link over the bound", () -> {
            StringBuilder big = new StringBuilder();
            for (int i = 0; i < 300_000; i++) big.append(i % 2 == 0 ? 'a' : '\uD83D');
            List<String[]> links = new ArrayList<>();
            for (int i = 0; i < 500; i++) links.add(new String[] {"n" + i, "file:///w/f" + i + ".txt"});
            links.add(new String[] {"huge", xs(AcpPointed.TURN_TEXT_MAX + 1)});
            AcpPointed.Turn turn = AcpPointed.turn(big, links);
            expect(turn.text.length() <= AcpPointed.TURN_TEXT_MAX, "text " + turn.text.length());
            expect(!Character.isHighSurrogate(turn.text.charAt(turn.text.length() - 1)) || turn.text.length() < AcpPointed.TURN_TEXT_MAX, "never cut inside a surrogate pair");
            eq(AcpPointed.TURN_LINKS_MAX, turn.links.size(), "links");
            AcpPointed.Turn none = AcpPointed.turn(null, null);
            expect(none.text.isEmpty() && none.links.isEmpty(), "nothing in, nothing out");
            List<String[]> one = new ArrayList<>();
            one.add(new String[] {"huge", xs(AcpPointed.TURN_TEXT_MAX + 1)});
            one.add(new String[] {"ok", "out/a.md"});
            eq(Arrays.asList("out/a.md"), AcpPointed.turn("t", one).links, "an over-long address is dropped");
        });

        check("a text link from the conversation: the Files screen asks once more with the generated folders when the first list lacks the file and left some out", () -> {
            AcpFolders.Listing hiddenOnes = listing(list(hidden("build", 4L)), e("src/a.txt", 5, 1.0));
            expect(AcpFolders.askGeneratedForLink(hiddenOnes, "build/notes.txt", false), "not in the list, and build/ was left out of it");
            expect(!AcpFolders.askGeneratedForLink(hiddenOnes, "src/a.txt", false), "found: nothing more to ask");
            expect(!AcpFolders.askGeneratedForLink(hiddenOnes, "build/notes.txt", true), "the generated list was already asked");
            expect(!AcpFolders.askGeneratedForLink(listing(e("src/a.txt", 5, 1.0)), "nope.txt", false), "a complete list with no generated folder in it cannot hold it");
            AcpFolders.Listing cutList = AcpFolders.Listing.parse(o("now", 1.0, "work_dir_exists", true, "truncated", true, "entries", list(e("src/a.txt", 5, 1.0))));
            expect(AcpFolders.askGeneratedForLink(cutList, "z/notes.txt", false), "a cut list may lack it too");
            expect(!AcpFolders.askGeneratedForLink(hiddenOnes, null, false), "no link, no question");
            AcpFolders.Listing full = listing(e("src/a.txt", 5, 1.0), e("build/notes.txt", 7, 1.0, "generated", true));
            expect(full.find("build/notes.txt") != null, "after the second list the file is there for the screen to open");
        });

        check("a refused list is the host without the route (an older app) unless it says the folder is gone", () -> {
            expect(AcpFolders.routeMissing(404, null) && AcpFolders.routeMissing(404, o()) && AcpFolders.routeMissing(404, o("error", "not found")), "a plain 404");
            expect(AcpFolders.routeMissing(404, o("work_dir_exists", true)), "a 404 that does not say the folder is gone");
            expect(!AcpFolders.routeMissing(404, o("work_dir_exists", false)), "the host's own 404: the folder is gone");
            expect(!AcpFolders.routeMissing(503, null) && !AcpFolders.routeMissing(500, o()) && !AcpFolders.routeMissing(200, o()), "any other status is a failure of its own");
        });

        check("a reply without entries is an empty task; a missing folder is reported", () -> {
            AcpFolders.Listing none = AcpFolders.Listing.parse(o("now", 1.0, "work_dir_exists", false));
            expect(!none.workDirExists && none.all.isEmpty(), "gone");
            expect(AcpFolders.Listing.parse(o()).all.isEmpty(), "nothing");
        });

        check("paths are cleaned and a path that climbs out or holds a backslash is dropped", () -> {
            AcpFolders.Listing l = listing(e("./a//b.txt", 1, 1), e("../etc/passwd", 1, 1), e("x/../y", 1, 1), e("c\\d.txt", 1, 1), e("", 1, 1), e("ok.txt", 1, 1));
            eq("a/b.txt,ok.txt", names(l.all), "kept");
        });

        // --- the tree --------------------------------------------------------------------------------------------------------------------

        check("the root lists folders first with recursive counts, then files newest first", () -> {
            AcpFolders.Page page = sample().view("", AcpFolders.ALL, "", false);
            eq("analysis:6,assets:2,data:1", folders(page), "folders");
            eq("price-chart.png,report.html,summary.pdf,brief.docx,prices.csv,notes.md", names(page.files), "files, the two of one time by name");
            expect(!page.searching && !page.empty(), "not a search");
        });

        check("a folder lists its own sub-folders and files; its counts go all the way down", () -> {
            AcpFolders.Listing l = sample();
            eq("analysis/q4:5,analysis/raw:1", folders(l.view("analysis", AcpFolders.ALL, "", false)), "analysis");
            AcpFolders.Page q4 = l.view("analysis/q4", AcpFolders.ALL, "", false);
            eq("analysis/q4/charts:2", folders(q4), "q4 folders");
            eq("analysis/q4/q4-memo.docx,analysis/q4/q4-model.xlsx,analysis/q4/todo.txt", names(q4.files), "q4 files, same time by name");
        });

        check("folder names sort without regard to case, and a folder is not mistaken for one with the same prefix", () -> {
            AcpFolders.Listing l = listing(e("b/x.txt", 1, 1), e("A/x.txt", 1, 1), e("\u00c9t\u00e9/x.txt", 1, 1), e("a-b/x.txt", 1, 1), e("a/y.txt", 1, 1));
            eq("A:1,a:1,a-b:1,b:1,\u00c9t\u00e9:1", folders(l.view("", AcpFolders.ALL, "", false)), "order");
            eq("a/y.txt", names(l.view("a", AcpFolders.ALL, "", false).files), "'a' holds a/, not a-b/ or A/");
        });

        check("files with the same time are ordered by name, case-insensitively", () -> {
            AcpFolders.Listing l = listing(e("b.txt", 1, 5), e("B2.txt", 1, 5), e("a.txt", 1, 5), e("new.txt", 1, 9));
            eq("new.txt,a.txt,b.txt,B2.txt", names(l.view("", AcpFolders.ALL, "", false).files), "order");
        });

        check("the Pictures grid is the whole task by folder: the root first, then folders by name, each newest first, with only pictures and SVG", () -> {
            eq(":price-chart.png;analysis/q4/charts:analysis/q4/charts/b.png,analysis/q4/charts/a.png", groups(sample(), false), "the sample: the root's chart, then the q4 charts, b is newer");
            AcpFolders.Listing l = listing(e("top-old.svg", 1, 1), e("top-new.webp", 1, 8), e("b/x.png", 1, 5), e("A/y.bmp", 1, 5), e("\u00c9t\u00e9/z.jpg", 1, 5), e("a-b/w.gif", 1, 5),
                e("a/old.png", 1, 1), e("a/new.jpeg", 1, 9), e("a/mid.png", 1, 5), e("a/notes.txt", 1, 20), e("a/doc.pdf", 1, 20), e("b/clip.mp4", 1, 20));
            eq(":top-new.webp,top-old.svg;A:A/y.bmp;a:a/new.jpeg,a/mid.png,a/old.png;a-b:a-b/w.gif;b:b/x.png;\u00c9t\u00e9:\u00c9t\u00e9/z.jpg", groups(l, false), "root first, folders as the tree orders them, newest first, no text, PDF or video");
        });

        check("the Pictures grid ignores the folder you are in, keeps one group per folder at any depth, and an SVG is a picture", () -> {
            AcpFolders.Listing l = listing(e("x/1.png", 1, 1), e("x/y/2.svg", 1, 2), e("x/y/z/3.png", 1, 3), e("x/y/z/4.png", 1, 4));
            eq("x:x/1.png;x/y:x/y/2.svg;x/y/z:x/y/z/4.png,x/y/z/3.png", groups(l, false), "every folder holds its own group");
            int pictures = 0;
            for (AcpFolders.PictureGroup group : l.pictureGroups(false)) pictures += group.items.size();
            eq(4, pictures, "all four, whichever folder the screen has open");
        });

        check("the Pictures grid keeps pictures of generated folders out until they are asked for", () -> {
            AcpFolders.Listing l = listing(list(hidden("node_modules", 2L)), e("a.png", 1, 5), e("node_modules/pkg/logo.png", 1, 9), e("build/out.png", 1, 8, "generated", true), e("src/b.png", 1, 4));
            eq(":a.png;src:src/b.png", groups(l, false), "hidden");
            eq(":a.png;build:build/out.png;node_modules/pkg:node_modules/pkg/logo.png;src:src/b.png", groups(l, true), "shown");
        });

        check("the Pictures grid is empty when the task has no picture, or only in generated folders that are not shown", () -> {
            eq("", groups(listing(e("a.txt", 1, 1), e("b/c.pdf", 1, 1)), true), "no picture");
            eq("", groups(listing(), true), "no file");
            eq("", groups(listing(list(hidden("build", 1L)), e("build/x.png", 1, 1)), false), "only under a hidden folder");
        });

        check("the count of the header is the files shown now", () -> {
            AcpFolders.Listing l = sample();
            eq(15, l.count(false), "all");
            eq(15, l.count(true), "generated none in the sample list");
        });

        // --- breadcrumbs -------------------------------------------------------------------------------------------------------------------

        check("breadcrumbs: the task root, then each part with the path that opens it", () -> {
            List<AcpFolders.Crumb> root = AcpFolders.Listing.crumbs("");
            eq(1, root.size(), "root only");
            expect(root.get(0).name.isEmpty() && root.get(0).path.isEmpty(), "root crumb");
            List<AcpFolders.Crumb> deep = AcpFolders.Listing.crumbs("analysis/q4/charts");
            eq(4, deep.size(), "four crumbs");
            eq("analysis", deep.get(1).name, "first part");
            eq("analysis/q4", deep.get(2).path, "second path");
            eq("analysis/q4/charts", deep.get(3).path, "last path");
        });

        check("Back goes up one folder and is not handled at the root", () -> {
            eq("analysis/q4", AcpFolders.Listing.up("analysis/q4/charts"), "one up");
            eq("", AcpFolders.Listing.up("analysis"), "to the root");
            expect(AcpFolders.Listing.up("") == null, "the root leaves the screen");
        });

        // --- filters -----------------------------------------------------------------------------------------------------------------------

        check("every file belongs to exactly one filter group", () -> {
            eq(AcpFolders.PICTURES, AcpFolders.group("a.PNG"), "png");
            eq(AcpFolders.PICTURES, AcpFolders.group("logo.svg"), "svg");
            eq(AcpFolders.DOCUMENTS, AcpFolders.group("r.pdf"), "pdf");
            eq(AcpFolders.DOCUMENTS, AcpFolders.group("r.docx"), "docx");
            eq(AcpFolders.DOCUMENTS, AcpFolders.group("r.xlsx"), "xlsx");
            eq(AcpFolders.DOCUMENTS, AcpFolders.group("r.pptx"), "pptx");
            eq(AcpFolders.CODE, AcpFolders.group("notes.md"), "md");
            eq(AcpFolders.CODE, AcpFolders.group("data.csv"), "csv");
            eq(AcpFolders.CODE, AcpFolders.group("page.html"), "html");
            eq(AcpFolders.CODE, AcpFolders.group("main.py"), "a script is code to read");
            eq(AcpFolders.MEDIA, AcpFolders.group("a.mp3"), "audio");
            eq(AcpFolders.MEDIA, AcpFolders.group("a.mp4"), "video");
            eq(AcpFolders.OTHER, AcpFolders.group("a.zip"), "archive");
            eq(AcpFolders.OTHER, AcpFolders.group("app.apk"), "apk");
            eq(AcpFolders.OTHER, AcpFolders.group("README"), "no extension");
        });

        check("a filter narrows the files and drops folders with nothing of that type, recounting the rest", () -> {
            AcpFolders.Page page = sample().view("", AcpFolders.DOCUMENTS, "", false);
            eq("analysis:2,assets:1", folders(page), "folders with documents");
            eq("summary.pdf,brief.docx", names(page.files), "documents at the top");
            AcpFolders.Page pictures = sample().view("", AcpFolders.PICTURES, "", false);
            eq("analysis:2", folders(pictures), "pictures only under analysis");
            eq("price-chart.png", names(pictures.files), "the picture");
            expect(sample().view("", AcpFolders.MEDIA, "", false).empty(), "no media at all");
        });

        // --- search -------------------------------------------------------------------------------------------------------------------------

        check("search is task-wide, flat, newest first, ignores the folder you are in and any case", () -> {
            AcpFolders.Page page = sample().view("data", AcpFolders.ALL, "PRIC", false);
            expect(page.searching && page.folders.isEmpty(), "flat");
            eq("price-chart.png,prices.csv,assets/archive/2025/price-list-2025.pdf,assets/archive/2025/old-price-notes.md", names(page.files), "matches");
            eq("assets/archive/2025", page.files.get(2).parent, "the parent folder is known for the grey line");
            eq("", page.files.get(0).parent, "a file at the top has no parent");
        });

        check("search matches the file name, not the folder it is in", () -> {
            eq("", names(sample().view("", AcpFolders.ALL, "archive", false).files), "folder name only");
            eq("analysis/q4/q4-memo.docx", names(sample().view("", AcpFolders.ALL, "memo", false).files), "name");
        });

        check("search takes a type filter; blanks around the query are ignored; an empty query is no search", () -> {
            eq("assets/archive/2025/price-list-2025.pdf", names(sample().view("", AcpFolders.DOCUMENTS, "  price-list ", false).files), "documents only");
            eq("prices.csv", names(sample().view("", AcpFolders.CODE, "pric", false).files).split(",")[0], "code and text only, newest first");
            expect(!sample().view("", AcpFolders.ALL, "   ", false).searching, "blank is browsing");
            expect(sample().view("", AcpFolders.PICTURES, "zzz", false).empty(), "no match is an empty page");
        });

        check("search finds non-ASCII names, in any Unicode form and case", () -> {
            String decomposed = Normalizer.normalize("Caf\u00e9 menu.pdf", Normalizer.Form.NFD);
            AcpFolders.Listing l = listing(e(decomposed, 1, 5), e("\u0411\u044e\u0434\u0436\u0435\u0442/\u041e\u0442\u0447\u0451\u0442 2026.docx", 1, 4), e("\u5831\u544a/\u5831\u544a\u66f8.pdf", 1, 3),
                e("Stra\u00dfe.txt", 1, 2), e("plain.txt", 1, 1));
            eq(1, l.view("", AcpFolders.ALL, "caf\u00e9", false).files.size(), "typed with a composed accent, stored decomposed");
            eq(1, l.view("", AcpFolders.ALL, "CAFE\u0301", false).files.size(), "typed decomposed and in capitals");
            eq(1, l.view("", AcpFolders.ALL, "\u043e\u0442\u0447\u0451\u0442", false).files.size(), "Cyrillic, any case");
            eq("\u0411\u044e\u0434\u0436\u0435\u0442", l.view("", AcpFolders.ALL, "\u041e\u0422\u0427\u0401\u0422", false).files.get(0).parent, "its parent folder");
            eq(1, l.view("", AcpFolders.ALL, "\u5831\u544a\u66f8", false).files.size(), "Chinese");
            eq(1, l.view("", AcpFolders.ALL, "stra\u00dfe", false).files.size(), "sharp s");
            eq(1, l.view("", AcpFolders.ALL, "\u5831\u544a", false).files.size(), "a part of a name, not of its folder");
            eq(2, l.view("", AcpFolders.ALL, "", false).folders.size(), "non-ASCII folders");
        });

        // --- generated and cache folders -------------------------------------------------------------------------------------------------

        AcpFolders.Listing withGenerated = listing(list(hidden("node_modules", 2L), hidden("web/build", 1L)),
            e("index.html", 1, 9),
            e("web/app.js", 1, 8),
            e("web/build/app.min.js", 1, 7, "generated", true),
            e("node_modules/left-pad/left-pad.js", 1, 6, "generated", true),
            e("node_modules/pricer/pricer.js", 1, 5));

        check("generated folders are in neither the tree nor the search nor the count until they are shown", () -> {
            AcpFolders.Listing l = withGenerated;
            eq("web:1", folders(l.view("", AcpFolders.ALL, "", false)), "tree");
            eq("web/app.js", names(l.view("web", AcpFolders.ALL, "", false).files), "web");
            eq("", names(l.view("", AcpFolders.ALL, "pricer", false).files), "search skips them");
            eq(2, l.count(false), "count");
        });

        check("shown, they are in the tree, the search and the count", () -> {
            AcpFolders.Listing l = withGenerated;
            eq("node_modules:2,web:2", folders(l.view("", AcpFolders.ALL, "", true)), "tree");
            eq("node_modules/pricer/pricer.js", names(l.view("", AcpFolders.ALL, "pricer", true).files), "search");
            eq(5, l.count(true), "count");
        });

        check("a file under a generated folder counts as generated even when the host did not mark it", () -> {
            for (AcpFolders.Item item : withGenerated.all) if (item.path.startsWith("node_modules/")) expect(item.generated, item.path);
            expect(!withGenerated.find("web/app.js").generated, "web/app.js is ordinary");
        });

        check("the hidden folders of a folder: all at the root, the ones inside it deeper down, with their file counts", () -> {
            AcpFolders.Listing l = withGenerated;
            eq(2, l.hiddenIn("").size(), "root");
            eq(3, l.hiddenFiles(""), "files hidden at the root");
            eq(1, l.hiddenIn("web").size(), "web");
            eq("web/build", l.hiddenIn("web").get(0).path, "its path");
            eq(0, l.hiddenIn("node_modules").size(), "none inside node_modules itself");
            eq(0, l.hiddenIn("web/build").size(), "nor below it");
        });

        check("the row's line names the hidden folders: each name once, at most three", () -> {
            eq("2 hidden: node_modules, __pycache__", AcpFilesWording.generatedNames(sample().hidden), "mock-up wording");
            List<AcpFolders.Hidden> many = new ArrayList<>();
            for (String name : new String[] {"a/build", "b/build", "dist", "cache", ".x"}) many.add(new AcpFolders.Hidden(name, 1));
            eq("5 hidden: build, dist, cache, \u2026", AcpFilesWording.generatedNames(many), "capped");
        });

        // --- wording ---------------------------------------------------------------------------------------------------------------------

        check("ages are counted on the host's clock the way the mock-up reads", () -> {
            eq("just now", AcpFilesWording.ago(100, 100), "now");
            eq("just now", AcpFilesWording.ago(100, 130), "a file from the host's future is not negative");
            eq("2 min ago", AcpFilesWording.ago(1000, 1000 - 125), "two minutes");
            eq("20 min ago", AcpFilesWording.ago(10000, 10000 - 1200), "twenty");
            eq("1 h ago", AcpFilesWording.ago(10000, 10000 - 3600), "an hour");
            eq("2 h ago", AcpFilesWording.ago(100000, 100000 - 7300), "two hours");
            eq("yesterday", AcpFilesWording.ago(1000000, 1000000 - 90000), "yesterday");
            eq("3 days ago", AcpFilesWording.ago(1000000, 1000000 - 3 * 86400 - 5), "three days");
            eq("3 weeks ago", AcpFilesWording.ago(10000000, 10000000 - 21 * 86400), "weeks");
            eq("4 months ago", AcpFilesWording.ago(100000000, 100000000 - 130L * 86400), "months");
        });

        check("sizes are short, and a big file says so", () -> {
            eq("512 B", AcpFilesWording.size(512), "bytes");
            eq("18 KB", AcpFilesWording.size(18211), "kilobytes");
            eq("640 KB", AcpFilesWording.size(655360), "rounded");
            eq("1.4 MB", AcpFilesWording.size(1468006), "megabytes");
            eq("120 MB \u00b7 big", AcpFilesWording.size(120L << 20), "big");
            eq("212 MB \u00b7 big", AcpFilesWording.size(212L << 20), "mock-up example");
            eq("1 file", AcpFilesWording.count(1), "one");
            eq("12 files", AcpFilesWording.count(12), "many");
        });

        check("the sentences of the empty and no-match states name what was searched", () -> {
            eq("No documents match \u201cpricing-2027\u201d", AcpFilesWording.noMatch(" pricing-2027 ", AcpFolders.DOCUMENTS), "documents");
            eq("No files match \u201cx\u201d", AcpFilesWording.noMatch("x", AcpFolders.ALL), "all");
            eq("Searched all 31 files in this task, in every folder.", AcpFilesWording.noMatchHelp(31), "help");
            eq("The files of this task are no longer on Pixel Tablet.", AcpFilesWording.gone("Pixel Tablet"), "gone");
            eq("5 matches \u00b7 Documents", AcpFilesWording.matches(5, AcpFolders.DOCUMENTS), "matches");
            eq("Only generated/cache folders are here (1 hidden).", AcpFilesWording.onlyGenerated(1), "only generated");
            eq("This task (top level)", AcpFilesWording.parentLine(""), "top");
        });

        // --- pointed ---------------------------------------------------------------------------------------------------------------------

        check("a Markdown link or picture into the folder points at that file, in the order of the links", () -> {
            eq("report.html,price-chart.png", pointedNames(sample(), "See [the report](report.html) and ![chart](./price-chart.png \"Chart\").", true), "links");
        });

        check("a resource_link and a Codex view_image path point at files of the folder, by file: address or absolute path", () -> {
            eq("summary.pdf,analysis/q4/q4-model.xlsx", pointedNames(sample(), "", true, "file://" + WORK + "/summary.pdf", WORK + "/analysis/q4/q4-model.xlsx"), "absolute");
            eq("price-chart.png", pointedNames(sample(), "", true, "price-chart.png#page=2"), "relative with a fragment");
        });

        check("links to other places point at nothing: another folder, the web, a path that climbs, a file that is not listed", () -> {
            eq("", pointedNames(sample(), "[x](https://example.com/report.html) [y](mailto:a@b.c) [z](/etc/report.html) [w](../report.html) [v](missing.pdf)", false,
                "/data/user/0/com.vokativ.phoneagent.authlab/files/jobserver/acp/sessions/other/work/report.html", "http://host/summary.pdf", "data:text/plain,x"), "none");
        });

        check("a percent-encoded link to a name with spaces and non-ASCII letters points at the file", () -> {
            AcpFolders.Listing l = listing(e("Q4 \u00dcbersicht.pdf", 1, 5, "changed", true), e("\u5831\u544a/\u5831\u544a\u66f8.pdf", 1, 4, "changed", true));
            eq("Q4 \u00dcbersicht.pdf,\u5831\u544a/\u5831\u544a\u66f8.pdf", pointedNames(l, "[a](Q4%20%C3%9Cbersicht.pdf) [b](%E5%A0%B1%E5%91%8A/%E5%A0%B1%E5%91%8A%E6%9B%B8.pdf)", true), "decoded");
            eq("Q4 \u00dcbersicht.pdf", pointedNames(l, "Saved as Q4 \u00dcbersicht.pdf for you.", true), "a name with a space in plain words");
        });

        check("a name or path in inline code or plain words points at a listed file: its path, or a base name that is unique", () -> {
            eq("report.html", pointedNames(sample(), "I wrote `report.html` for you.", true), "code");
            eq("analysis/q4/q4-model.xlsx", pointedNames(sample(), "The model is in analysis/q4/q4-model.xlsx now.", true), "path in words");
            eq("analysis/q4/q4-model.xlsx", pointedNames(sample(), "Open q4-model.xlsx first.", true), "a unique base name");
            eq("summary.pdf", pointedNames(sample(), "Done: summary.pdf.", true), "a full stop after the name");
            eq("summary.pdf", pointedNames(sample(), "(see **summary.pdf**)", true), "markdown around the name");
        });

        check("the text points in the order it names the files, each file once", () -> {
            eq("summary.pdf,report.html", pointedNames(sample(), "First `summary.pdf`, then report.html, and again summary.pdf.", true), "order");
        });

        check("a base name that two files share points at nothing unless the path is given", () -> {
            AcpFolders.Listing l = listing(e("a/report.md", 1, 5, "changed", true), e("b/report.md", 1, 4, "changed", true), e("other.txt", 1, 1, "changed", true));
            eq("", pointedNames(l, "I updated report.md.", true), "ambiguous");
            eq("b/report.md", pointedNames(l, "I updated b/report.md.", true), "by path");
            eq("a/report.md", pointedNames(l, "I updated ./a/report.md.", true), "relative with ./");
            eq("a/report.md", pointedNames(l, "[r](a/report.md)", true), "by link");
        });

        check("a name inside a longer name or another folder's path is not a mention", () -> {
            AcpFolders.Listing l = listing(e("report.html", 1, 5, "changed", true), e("sub/data.csv", 1, 5, "changed", true));
            eq("", pointedNames(l, "old-report.html, my_report.html, report.html.bak, xreport.html, report.htmlx, report.html/more", true), "inside others");
            eq("", pointedNames(l, "see /tmp/elsewhere/data.csv or other/data.csv", true), "somebody else's folder");
            eq("sub/data.csv", pointedNames(l, "see sub/data.csv", true), "its own folder");
        });

        check("an absolute path of the task's folder in the message points at the file; one outside it does not", () -> {
            eq("summary.pdf", pointedNames(sample(), "Saved to " + WORK + "/summary.pdf.", true), "inside");
            eq("", pointedNames(sample(), "Saved to /home/user/elsewhere/summary.pdf and /tmp/report.html.", true), "outside");
            eq("report.html", pointedNames(sample(), "Saved to file://" + WORK + "/report.html.", true), "file address in words");
        });

        check("a name without an extension points only when it is alone in inline code", () -> {
            AcpFolders.Listing l = listing(e("Makefile", 1, 5, "changed", true), e("LICENSE", 1, 4, "changed", true));
            eq("Makefile", pointedNames(l, "I added a `Makefile` and a license for you.", true), "code only");
            eq("", pointedNames(l, "I added a Makefile and a LICENSE for you.", true), "plain words are not enough");
        });

        check("with the turn's start known only files that changed since count; without it every listed file counts", () -> {
            eq("report.html", pointedNames(sample(), "`report.html` and `notes.md`", true), "notes.md did not change");
            eq("report.html,notes.md", pointedNames(sample(), "`report.html` and `notes.md`", false), "no turn start");
            eq("", pointedNames(sample(), "[n](notes.md)", true), "a link to an unchanged file");
        });

        check("generated files and names that are not listed are never pointed at", () -> {
            eq("", pointedNames(withGenerated, "`web/build/app.min.js` and node_modules/pricer/pricer.js and nothing.txt", false), "none");
            eq("index.html", pointedNames(withGenerated, "`index.html`, `ghost.html`", false), "only the listed one");
        });

        check("no message and no links point at nothing", () -> {
            eq("", names(AcpPointed.pointed(sample(), WORK, null, null, true)), "null");
            eq("", names(AcpPointed.pointed(sample(), "", "", new ArrayList<String>(), false)), "empty");
        });

        check("an unknown task folder still resolves relative names", () -> {
            eq("report.html", names(AcpPointed.pointed(sample(), "", "`report.html`", Arrays.asList("./report.html"), true)), "relative");
            eq("", names(AcpPointed.pointed(sample(), "", "x", Arrays.asList("/anywhere/report.html"), true)), "absolute is unknown");
        });

        // --- changed this turn -----------------------------------------------------------------------------------------------------------

        check("changed this turn: the files the host marked, that can be opened, newest first", () -> {
            AcpPointed.Changed changed = AcpPointed.changed(sample(), null, 8);
            eq("price-chart.png,report.html,analysis/q4/q4-memo.docx,analysis/q4/q4-model.xlsx,summary.pdf,brief.docx,prices.csv", names(changed.shown), "list");
            eq(0, changed.more, "nothing more");
        });

        check("changed this turn holds at most eight and says how many more; what is shown elsewhere is skipped", () -> {
            List<Map<String, Object>> entries = new ArrayList<>();
            for (int i = 0; i < 11; i++) entries.add(e("f" + i + ".png", 1, 100 + i, "changed", true));
            @SuppressWarnings("unchecked") AcpFolders.Listing l = listing(entries.toArray(new Map[0]));
            AcpPointed.Changed changed = AcpPointed.changed(l, null, AcpPointed.CHANGED_LINE);
            eq(8, changed.shown.size(), "eight");
            eq(3, changed.more, "three more");
            eq("f10.png", changed.shown.get(0).path, "newest first");
            AcpPointed.Changed skipped = AcpPointed.changed(l, Arrays.asList(l.find("f10.png"), l.find("f9.png"), l.find("f8.png")), AcpPointed.CHANGED_LINE);
            eq(8, skipped.shown.size(), "still eight");
            eq(0, skipped.more, "the pointed ones are not counted");
            expect(!names(skipped.shown).contains("f10.png"), "skipped");
        });

        check("changed this turn leaves out scripts, archives, unknown types and generated folders", () -> {
            AcpFolders.Listing l = listing(list(hidden("build", 1L)),
                e("run.sh", 1, 9, "changed", true), e("app.apk", 1, 9, "changed", true), e("data.zip", 1, 9, "changed", true), e("blob.bin", 1, 9, "changed", true),
                e("build/out.pdf", 1, 9, "changed", true), e("ok.pdf", 1, 8, "changed", true), e("same.pdf", 1, 7));
            eq("ok.pdf", names(AcpPointed.changed(l, null, 8).shown), "only the openable, changed, ordinary file");
        });

        check("percent-decoding keeps what is not valid coding", () -> {
            eq("a b.txt", AcpPointed.decode("a%20b.txt"), "space");
            eq("100%.txt", AcpPointed.decode("100%.txt"), "a bare percent");
            eq("50%2.txt", AcpPointed.decode("50%2.txt"), "a short one");
            eq("\u00e9", AcpPointed.decode("%C3%A9"), "utf-8");
            eq("\uD83D\uDE00.png", AcpPointed.decode("\uD83D\uDE00.png"), "an emoji that is already text");
        });

        finish();
    }
}
