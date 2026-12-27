package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The pure parts of opening what the agent made (docs/ACP_CLIENT.md "Opening what the agent made"), on the workstation with no Android classes: the file-type
 * table (src/AcpFileTypes.java), name cleaning, the byte checks, the SVG path reader that draws the icons (src/AcpSvgPath.java, with the path data of
 * src/AcpIcons.java read from its source), and the token, expiry, cap and purge rules of the cache the content provider serves from (src/AcpOutputsCache.java).
 * Prints PASS or FAIL per check (tests/test_acp_outputs.py reads them), ALL PASS at the end. Argument 0: the src/ folder.
 */
public final class AcpOutputsCheck extends AcpKit {
    /** The device pin of the pairing the test copies are fetched under. */
    static final String PIN = "pin-of-the-live-pairing";

    static final class FakeClock implements AcpOutputsCache.Clock {
        long now = System.currentTimeMillis();

        @Override public long now() { return now; }
    }

    /** Records the segments an SVG path makes. */
    static final class Recorder implements AcpSvgPath.Sink {
        final List<float[]> curves = new ArrayList<>();
        final List<String> ops = new ArrayList<>();
        float x, y;

        @Override public void moveTo(float px, float py) { ops.add("M"); x = px; y = py; }

        @Override public void lineTo(float px, float py) { ops.add("L"); x = px; y = py; }

        @Override public void cubicTo(float x1, float y1, float x2, float y2, float px, float py) {
            ops.add("C");
            curves.add(new float[] {x, y, x1, y1, x2, y2, px, py});
            x = px; y = py;
        }

        @Override public void close() { ops.add("Z"); }
    }

    static Recorder parse(String data) {
        Recorder recorder = new Recorder();
        AcpSvgPath.parse(data, recorder);
        return recorder;
    }

    static double[] at(float[] c, double t) {
        double u = 1 - t;
        return new double[] {u * u * u * c[0] + 3 * u * u * t * c[2] + 3 * u * t * t * c[4] + t * t * t * c[6], u * u * u * c[1] + 3 * u * u * t * c[3] + 3 * u * t * t * c[5] + t * t * t * c[7]};
    }

    static File temp() throws IOException {
        File dir = Files.createTempDirectory("outputs-check").toFile();
        dir.deleteOnExit();
        return dir;
    }

    static AcpOutputsCache.Copy put(AcpOutputsCache cache, String backend, String session, String key, String name, byte[] bytes) throws IOException {
        AcpOutputsCache.Pending pending = cache.begin(backend, session, key, name, PIN);
        Files.write(pending.part.toPath(), bytes);
        return cache.commit(pending);
    }

    static AcpOutputsCache.Copy putSparse(AcpOutputsCache cache, String key, long size) throws IOException {
        AcpOutputsCache.Pending pending = cache.begin("app", "s1", key, "big.bin", PIN);
        try (RandomAccessFile file = new RandomAccessFile(pending.part, "rw")) { file.setLength(size); }
        return cache.commit(pending);
    }

    static byte[] bytes(String text) { return text.getBytes(StandardCharsets.ISO_8859_1); }

    static org.w3c.dom.Document manifest(File src) throws Exception {
        javax.xml.parsers.DocumentBuilderFactory factory = javax.xml.parsers.DocumentBuilderFactory.newInstance();
        factory.setNamespaceAware(true);
        return factory.newDocumentBuilder().parse(new File(src, "../AndroidManifest.xml"));
    }

    /** The one {@code <tag android:name="name">} of the manifest. */
    static org.w3c.dom.Element declared(org.w3c.dom.Document manifest, String tag, String name) {
        org.w3c.dom.NodeList all = manifest.getElementsByTagName(tag);
        org.w3c.dom.Element found = null;
        for (int i = 0; i < all.getLength(); i++) {
            org.w3c.dom.Element one = (org.w3c.dom.Element) all.item(i);
            if (name.equals(one.getAttributeNS("http://schemas.android.com/apk/res/android", "name"))) { expect(found == null, name + " declared twice"); found = one; }
        }
        expect(found != null, name + " is declared as <" + tag + ">");
        return found;
    }

    public static void main(String[] args) throws Exception {
        final File src = new File(args.length > 0 ? args[0] : "lab/android-auth-lab/src");

        // --- the file-type table --------------------------------------------------------------------------------------------------

        check("types: the kind, type and icon of the names the agents make", () -> {
            eq(AcpFileTypes.PICTURE, AcpFileTypes.kind("chart.PNG"), "png");
            eq("image/png", AcpFileTypes.mime("chart.PNG"), "png type");
            eq("image/jpeg", AcpFileTypes.mime("a.jpeg"), "jpeg type");
            eq(AcpFileTypes.PDF, AcpFileTypes.kind("out/report.pdf"), "pdf");
            eq(AcpFileTypes.TEXT, AcpFileTypes.kind("notes.md"), "md");
            eq("text/markdown", AcpFileTypes.mime("notes.md"), "md type");
            eq(AcpFileTypes.TEXT, AcpFileTypes.kind("data.csv"), "csv");
            for (String office : new String[] {"a.docx", "a.xlsx", "a.pptx", "a.odt", "a.ods", "a.odp", "a.doc", "a.xls", "a.ppt", "a.rtf"}) eq(AcpFileTypes.OFFICE, AcpFileTypes.kind(office), office);
            eq("docx", AcpFileTypes.iconId("a.odt"), "odt shares the Word icon");
            eq("xls", AcpFileTypes.iconId("a.ods"), "ods shares the Excel icon");
            eq("ppt", AcpFileTypes.iconId("a.odp"), "odp shares the PowerPoint icon");
            eq(AcpFileTypes.AUDIO, AcpFileTypes.kind("a.mp3"), "mp3");
            eq("music", AcpFileTypes.iconId("a.m4a"), "audio icon");
            eq(AcpFileTypes.VIDEO, AcpFileTypes.kind("a.mp4"), "mp4");
            eq("video", AcpFileTypes.iconId("a.webm"), "video icon");
            eq(AcpFileTypes.SVG, AcpFileTypes.kind("logo.svg"), "svg");
            eq(AcpFileTypes.HTML, AcpFileTypes.kind("index.html"), "html");
            eq(AcpFileTypes.ARCHIVE, AcpFileTypes.kind("a.tar"), "tar");
            eq("zip", AcpFileTypes.iconId("a.7z"), "archive icon");
            eq(AcpFileTypes.OTHER, AcpFileTypes.kind("a.unknownext"), "other");
            eq("unknown", AcpFileTypes.iconId("noextension"), "unknown icon");
            eq("application/octet-stream", AcpFileTypes.mime("noextension"), "unknown type");
            eq(AcpFileTypes.OTHER, AcpFileTypes.kind(".png"), "a hidden name has no extension");
            eq(AcpFileTypes.OTHER, AcpFileTypes.kind("name."), "a trailing dot has no extension");
            eq(AcpFileTypes.PICTURE, AcpFileTypes.kind("dir.zip/x.png"), "the extension is the name's, not a folder's");
        });

        check("types: programs are never opened, and never given a guessed view type", () -> {
            for (String name : new String[] {"a.apk", "a.sh", "a.exe", "a.bat", "a.jar", "a.dex", "a.py", "A.APK", "x/y.Sh"}) {
                expect(AcpFileTypes.isExecutable(name), name + " is a program");
                expect(!AcpFileTypes.isOpenable(name), name + " is not openable");
                expect(!AcpFileTypes.inApp(name), name + " is not shown in the app");
                eq(null, AcpFileTypes.viewMime(name), name + " has no view type");
            }
            eq(null, AcpFileTypes.viewMime("a.zip"), "an archive has no view type");
            eq(null, AcpFileTypes.viewMime("a.xyz"), "an unknown type has no view type");
            eq("application/pdf", AcpFileTypes.viewMime("a.pdf"), "pdf view type");
            eq("application/vnd.openxmlformats-officedocument.wordprocessingml.document", AcpFileTypes.viewMime("a.docx"), "docx view type");
            eq("application/vnd.android.package-archive", AcpFileTypes.shareMime("a.apk"), "a saved program keeps its type");
        });

        check("types: what the app shows itself and what the chips offer", () -> {
            for (String name : new String[] {"a.png", "a.pdf", "a.txt", "a.md", "a.csv", "a.json", "a.html", "a.java", "a.svg"}) expect(AcpFileTypes.inApp(name), name + " shows in the app");
            for (String name : new String[] {"a.docx", "a.mp3", "a.mp4", "a.zip", "a.xyz"}) expect(!AcpFileTypes.inApp(name), name + " does not");
            for (String name : new String[] {"a.png", "a.pdf", "a.docx", "a.xlsx", "a.pptx", "a.csv", "a.md", "a.html", "a.mp3", "a.mp4", "a.txt"}) expect(AcpFileTypes.isOpenable(name), name + " is openable");
            for (String name : new String[] {"a.zip", "a.xyz", "a.exe"}) expect(!AcpFileTypes.isOpenable(name), name + " is not");
        });

        check("types: an svg is drawn on the device and shown as a picture, never a text view; another app gets it only when the device could not draw it", () -> {
            expect(AcpFileTypes.inApp("logo.svg"), "in the app");
            eq("image/svg+xml", AcpFileTypes.viewMime("logo.svg"), "the fallback hands it to another app");
            eq(AcpFileTypes.SVG, AcpFileTypes.kind("logo.svg"), "kind");
        });

        check("types: the extension the agent writes in capitals or after dots", () -> {
            eq("pdf", AcpFileTypes.extension("a.b.PDF"), "last dot, lower case");
            eq("", AcpFileTypes.extension("dir.d/file"), "a dot in a folder is not an extension");
            eq("", AcpFileTypes.extension(null), "null");
        });

        check("types: a secret-looking name (the host's own list: *.pem, id_rsa*, id_ed25519*, auth.json, credentials*, *.key, .env*, .p12, .pfx)", () -> {
            for (String name : new String[] {"id_rsa", "id_rsa.pub", "id_ed25519", "id_ed25519.pub", "server.pem", "x/auth.json", "credentials.txt", "credentials", "a.key", "ID_RSA", "cert.p12", "cert.PFX",
                "app/.env", ".env.local", "UPPER.PEM"}) expect(AcpFileTypes.isSecretName(name), name);
            for (String name : new String[] {"report.pdf", "keys.txt", "environment.md", "id_dsa_notes.txt", "authors.json", "x/pem"}) expect(!AcpFileTypes.isSecretName(name), name);
        });

        check("types: a bigger text or HTML file never opens in the app, and an HTML page never goes to another app without the browser question", () -> {
            long over = AcpFileTypes.MAX_TEXT + 1, three = 3L << 20;
            expect(AcpFileTypes.opensInApp("a.html", 1000) && AcpFileTypes.opensInApp("a.txt", AcpFileTypes.MAX_TEXT), "up to 2 MB in the app");
            expect(!AcpFileTypes.opensInApp("a.html", three) && !AcpFileTypes.opensInApp("a.csv", over), "over 2 MB: the phone's own apps");
            expect(AcpFileTypes.opensInApp("a.png", three) && AcpFileTypes.opensInApp("a.pdf", three), "pictures and PDFs have their own limits");
            for (String name : new String[] {"a.html", "a.HTM", "dir/a.xhtml", "a.svg", "A.SVG"}) expect(AcpFileTypes.browserQuestion(name), name + " asks before the browser");
            for (String name : new String[] {"a.txt", "a.pdf", "a.docx", "a.xyz"}) expect(!AcpFileTypes.browserQuestion(name), name);
            expect(AcpFileTypes.VIEW_TEXT == 256 * 1024 && AcpFileTypes.VIEW_TEXT < AcpFileTypes.MAX_TEXT, "one text view shows at most 256 KiB");
        });

        check("pictures of the conversation: a 503 is asked again, a second answer is the answer, and at most two fetches run at once", () -> {
            int[] calls = {0};
            long[] waited = {0};
            AcpMediaFetch.Pause pause = millis -> waited[0] += millis;
            eq(200, AcpMediaFetch.fetching(() -> ++calls[0] == 1 ? 503 : 200, pause), "the card loads after one 503");
            eq(2, calls[0], "two tries");
            eq(AcpMediaFetch.RETRY_MILLIS, waited[0], "one wait between them");
            calls[0] = 0;
            eq(503, AcpMediaFetch.fetching(() -> { calls[0]++; return 503; }, pause), "a host that stays busy is a failure after the last try");
            eq(AcpMediaFetch.TRIES, calls[0], "a few tries, not for ever");
            calls[0] = 0;
            eq(404, AcpMediaFetch.fetching(() -> { calls[0]++; return 404; }, pause), "a 404 is not retried");
            eq(1, calls[0], "once");
            java.util.concurrent.ExecutorService pool = AcpMediaFetch.pool();
            java.util.concurrent.atomic.AtomicInteger running = new java.util.concurrent.atomic.AtomicInteger(), most = new java.util.concurrent.atomic.AtomicInteger();
            java.util.concurrent.CountDownLatch done = new java.util.concurrent.CountDownLatch(8);
            for (int i = 0; i < 8; i++) pool.submit(() -> {
                int now = running.incrementAndGet();
                most.accumulateAndGet(now, Math::max);
                try { Thread.sleep(40); } catch (InterruptedException ignored) { }
                running.decrementAndGet();
                done.countDown();
            });
            try { expect(done.await(10, java.util.concurrent.TimeUnit.SECONDS), "all eight ran"); } finally { pool.shutdownNow(); }
            eq(AcpMediaFetch.MAX_PARALLEL, most.get(), "never more than two at a time (and two do run together)");
        });

        // --- names ---------------------------------------------------------------------------------------------------------------------

        check("names: control and bidirectional-override characters never reach the screen", () -> {
            eq("reportfdp.exe", AcpFileTypes.cleanName("report\u202efdp.exe"), "U+202E");
            eq("ab", AcpFileTypes.cleanName("a\u0000b"), "NUL");
            eq("ab", AcpFileTypes.cleanName("a\u0007\u001bb"), "controls");
            eq("ab", AcpFileTypes.cleanName("a\u200bb\u2066\u2069"), "zero-width and isolates");
            eq("ab", AcpFileTypes.cleanName("a\u2028b"), "line separator");
            eq("a b.txt", AcpFileTypes.cleanName("a b.txt"), "a space stays");
            eq("\u5831\u544a.pdf", AcpFileTypes.cleanName("\u5831\u544a.pdf"), "non-ASCII stays");
        });

        check("names: no folders, no leading dots, never empty", () -> {
            eq("c.txt", AcpFileTypes.cleanName("a/b/c.txt"), "slashes");
            eq("c.txt", AcpFileTypes.cleanName("a\\b\\c.txt"), "backslashes");
            eq("env", AcpFileTypes.cleanName("..env"), "dots");
            eq("file", AcpFileTypes.cleanName(""), "empty");
            eq("file", AcpFileTypes.cleanName("\u202e\u202e"), "only overrides");
            eq("file", AcpFileTypes.cleanName(null), "null");
            eq("file", AcpFileTypes.cleanName("dir/"), "a folder");
        });

        check("names: at most 100 characters, the extension kept, no split pair", () -> {
            StringBuilder longName = new StringBuilder();
            for (int i = 0; i < 300; i++) longName.append('x');
            String cut = AcpFileTypes.cleanName(longName + ".pdf");
            eq(100, cut.length(), "length");
            expect(cut.endsWith(".pdf"), "extension kept");
            StringBuilder emoji = new StringBuilder();
            for (int i = 0; i < 120; i++) emoji.append("\ud83d\ude00");
            String cutEmoji = AcpFileTypes.cleanName(emoji + ".png");
            expect(cutEmoji.length() <= 100 && cutEmoji.endsWith(".png"), "emoji name cut");
            for (int i = 0; i < cutEmoji.length(); i++) {
                char c = cutEmoji.charAt(i);
                if (Character.isHighSurrogate(c)) expect(i + 1 < cutEmoji.length() && Character.isLowSurrogate(cutEmoji.charAt(i + 1)), "a pair was split at " + i);
            }
            String noExtension = AcpFileTypes.cleanName(longName.toString());
            eq(100, noExtension.length(), "no extension");
        });

        check("names: the upload name uses the same cleaning", () -> {
            eq("reportfdp.exe", AcpDocs.safeName("report\u202efdp.exe"), "safeName");
            eq("application/pdf", AcpDocs.mimeFor(null, "x.pdf"), "the old table still wins");
            eq("text/plain", AcpDocs.mimeFor(null, "x.sh"), "an uploaded script stays text");
            eq("audio/mpeg", AcpDocs.mimeFor(null, "x.mp3"), "the new table fills the rest");
        });

        // --- the bytes ----------------------------------------------------------------------------------------------------------------

        check("bytes: a picture, a PDF and text must look like their name", () -> {
            byte[] png = {(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10, 0, 0};
            byte[] jpeg = {(byte) 0xff, (byte) 0xd8, (byte) 0xff, (byte) 0xe0};
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, png), "png");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, jpeg), "jpeg");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, bytes("GIF89a....")), "gif");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, bytes("RIFF\0\0\0\0WEBPVP8 ")), "webp");
            expect(!AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, bytes("<html>not a picture</html>")), "html named .png");
            expect(!AcpFileTypes.bytesFit(AcpFileTypes.PICTURE, new byte[0]), "empty");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PDF, bytes("%PDF-1.7\n...")), "pdf");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.PDF, bytes("\n\n%PDF-1.4")), "pdf after blank lines");
            expect(!AcpFileTypes.bytesFit(AcpFileTypes.PDF, bytes("PK\3\4 a docx")), "zip named .pdf");
            expect(!AcpFileTypes.bytesFit(AcpFileTypes.PDF, bytes("%PD")), "too short");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.TEXT, "h\u00e9llo\n".getBytes(StandardCharsets.UTF_8)), "utf-8 text");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.TEXT, new byte[0]), "an empty text file is text");
            expect(!AcpFileTypes.bytesFit(AcpFileTypes.TEXT, new byte[] {'a', 0, 'b'}), "a NUL byte");
            expect(AcpFileTypes.bytesFit(AcpFileTypes.OFFICE, new byte[] {1, 2, 3}), "other kinds are not checked");
        });

        // --- the icon drawing ------------------------------------------------------------------------------------------------------

        check("svg path: relative and absolute lines, closing and the compact number forms", () -> {
            Recorder r = parse("M14 3v4a1 1 0 0 0 1 1h4");
            eq(Arrays.asList("M", "L", "C", "L"), r.ops, "a vertical line, a quarter arc and a horizontal line");
            eq(19f, r.x, "ends at x 19");
            eq(8f, r.y, "ends at y 8");
            Recorder dots = parse("M15 8h.01 M1.5.5l.5.5");
            eq(Arrays.asList("M", "L", "M", "L"), dots.ops, "ops");
            expect(Math.abs(dots.x - 2.0f) < 1e-4 && Math.abs(dots.y - 1.0f) < 1e-4, "1.5.5 is two numbers: " + dots.x + "," + dots.y);
            Recorder closed = parse("M0 0 L4 0 L4 4 Z");
            eq(Arrays.asList("M", "L", "L", "Z"), closed.ops, "closed ops");
            Recorder implicit = parse("M0 0 10 0 10 10");
            eq(Arrays.asList("M", "L", "L"), implicit.ops, "a pair after M is a line");
            Recorder relImplicit = parse("m1 1 2 0 0 2");
            expect(relImplicit.x == 3f && relImplicit.y == 3f, "a relative pair after m is a relative line");
        });

        check("svg path: an arc is a circle of the right radius through both ends", () -> {
            Recorder r = parse("M3 6a3 3 0 0 1 3 -3");
            eq(1, r.curves.size(), "one quarter turn is one curve");
            for (double t = 0; t <= 1.0001; t += 0.125) {
                double[] p = at(r.curves.get(0), t);
                double d = Math.hypot(p[0] - 6, p[1] - 6);
                expect(Math.abs(d - 3) < 0.02, "distance " + d + " at t=" + t);
            }
            expect(r.x == 6f && r.y == 3f, "ends on the given point");
            Recorder circle = parse("M10 16a1 1 0 1 0 2 0a1 1 0 1 0 -2 0");
            eq(4, circle.curves.size(), "two half circles are four curves");
            expect(Math.abs(circle.x - 10f) < 1e-4 && Math.abs(circle.y - 16f) < 1e-4, "back at the start");
            Recorder oversize = parse("M0 0a1 1 0 0 1 10 0");
            expect(oversize.x == 10f, "a radius too small is raised to fit");
            Recorder flat = parse("M0 0a0 5 0 0 1 4 4");
            eq(Arrays.asList("M", "L"), flat.ops, "a zero radius is a line");
        });

        check("svg path: bad data is refused, never half drawn", () -> {
            for (String bad : new String[] {"M1", "L1 2", "M1 2 X 3", "M1 2 a1 1 0 2 1 3 3", "1 2 3"}) {
                boolean refused = false;
                try { parse(bad); } catch (IllegalArgumentException expected) { refused = true; }
                expect(refused, bad + " must be refused");
            }
        });

        check("icons: every icon the table can name is drawn from path data that parses", () -> {
            String text = new String(Files.readAllBytes(new File(src, "AcpIcons.java").toPath()), StandardCharsets.UTF_8);
            Matcher m = Pattern.compile("put\\(\"([a-z]+)\", \"([^\"]+)\"\\);").matcher(text);
            Set<String> drawn = new TreeSet<>();
            while (m.find()) {
                drawn.add(m.group(1));
                Recorder r = parse(m.group(2));
                expect(!r.ops.isEmpty(), m.group(1) + " draws something");
                expect(r.x >= -1 && r.x <= 25 && r.y >= -1 && r.y <= 25, m.group(1) + " stays in the 24 x 24 box");
            }
            eq(AcpFileTypes.iconIds(), drawn, "the icons drawn and the icons the table names");
        });

        // --- the cache ---------------------------------------------------------------------------------------------------------------

        check("cache: a copy is visible only when complete, by its random token", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Pending pending = cache.begin("app", "s1", "file:out/a.pdf", "a.pdf", PIN);
            expect(AcpOutputsCache.validToken(pending.token), "a 32 hex token");
            Files.write(pending.part.toPath(), bytes("%PDF-1.4 half"));
            eq(null, cache.open(pending.token), "a .part is never served");
            eq(0, cache.copies().size(), "and never listed");
            AcpOutputsCache.Copy copy = cache.commit(pending);
            AcpOutputsCache.Copy opened = cache.open(pending.token);
            expect(opened != null && opened.file.equals(copy.file), "served after commit");
            eq("a.pdf", opened.name, "display name");
            eq("app", opened.backend, "bound to the backend");
            eq("s1", opened.session, "bound to the session");
            eq(13L, opened.size(), "size");
            AcpOutputsCache.Pending another = cache.begin("app", "s1", "file:out/a.pdf", "a.pdf", PIN);
            expect(!another.token.equals(pending.token), "a new token each time");
            cache.abort(another);
            eq(null, cache.open(another.token), "an aborted copy is gone");
        });

        check("cache: only well-formed tokens reach the disk", () -> {
            File root = new File(temp(), "outputs");
            AcpOutputsCache cache = new AcpOutputsCache(root, new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("hi"));
            for (String bad : new String[] {"..", "../" + copy.token, copy.token.toUpperCase(Locale.ROOT), copy.token + "/data", copy.token.substring(1), "", null, "data", "meta", copy.token + "\n", "/etc/passwd", "%2e%2e"}) {
                eq(null, cache.open(bad), "token " + bad);
                expect(!AcpOutputsCache.validToken(bad), "validToken " + bad);
            }
            expect(cache.open(copy.token) != null, "the real token still works");
        });

        check("cache: expired copies are swept while the app runs, on the next copy made, opened or looked up, at most every ten minutes", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Copy first = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("a")); // the sweep of this call ran: nothing was due
            AcpOutputsCache.Copy second = put(cache, "app", "s1", "file:b.txt", "b.txt", bytes("b"));
            clock.now += AcpOutputsCache.TTL_MILLIS + 1;
            expect(first.file.exists() && second.file.exists(), "nothing is touched until something asks");
            AcpOutputsCache.Copy third = put(cache, "app", "s1", "file:c.txt", "c.txt", bytes("c")); // a new copy: the sweep removes both expired ones unopened
            expect(!first.file.exists() && !second.file.exists(), "the unopened expired copies went with the next copy");
            expect(third.file.exists(), "the new copy stays");
            AcpOutputsCache.Copy fourth = put(cache, "app", "s1", "file:d.txt", "d.txt", bytes("d"));
            clock.now += AcpOutputsCache.SWEEP_MILLIS - 1;
            File stray = new File(third.file.getParentFile().getParentFile(), "not-a-token");
            expect(stray.mkdir(), "junk");
            cache.find("app", "s1", "file:c.txt");
            expect(stray.exists(), "a second sweep inside ten minutes does not run");
            clock.now += 1;
            cache.find("app", "s1", "file:c.txt");
            expect(!stray.exists() && fourth.file.exists(), "ten minutes later it does");
        });

        check("cache: a copy expires after 24 hours and is deleted when asked for", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("hi"));
            clock.now += AcpOutputsCache.TTL_MILLIS - 1;
            expect(cache.open(copy.token) != null, "still there a millisecond before");
            clock.now += 1;
            eq(null, cache.open(copy.token), "expired at 24 hours");
            expect(!copy.file.exists() && !copy.file.getParentFile().exists(), "the folder is gone");
        });

        check("cache: a clock set far back does not keep a copy for ever", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("hi"));
            clock.now -= 3L * 24 * 3600 * 1000;
            eq(null, cache.open(copy.token), "a copy from the future");
        });

        check("cache: the start-up purge removes the expired and the strays", () -> {
            FakeClock clock = new FakeClock();
            File root = new File(temp(), "outputs");
            AcpOutputsCache cache = new AcpOutputsCache(root, clock);
            AcpOutputsCache.Copy old = put(cache, "app", "s1", "file:old", "old.txt", bytes("old"));
            clock.now += AcpOutputsCache.TTL_MILLIS / 2;
            AcpOutputsCache.Copy fresh = put(cache, "app", "s1", "file:fresh", "fresh.txt", bytes("fresh"));
            File stray = new File(root, "0123456789abcdef0123456789abcdef");
            expect(stray.mkdir(), "stray folder");
            Files.write(new File(stray, "data.part").toPath(), bytes("x"));
            stray.setLastModified(clock.now - 2 * AcpOutputsCache.STRAY_MILLIS);
            File junk = new File(root, "not-a-token");
            expect(junk.mkdir(), "junk folder");
            clock.now += AcpOutputsCache.TTL_MILLIS / 2 + 1000;
            int gone = cache.purgeExpired();
            eq(3, gone, "the expired copy, the stray and the junk");
            expect(cache.open(fresh.token) != null, "the fresh copy stays");
            eq(null, cache.open(old.token), "the old one went");
            expect(!stray.exists() && !junk.exists(), "strays gone");
        });

        check("cache: a download in progress is not purged as a stray", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Pending pending = cache.begin("app", "s1", "file:a", "a.bin", PIN);
            Files.write(pending.part.toPath(), bytes("partial"));
            clock.now += 1000;
            eq(0, cache.purgeExpired(), "nothing purged");
            expect(pending.part.exists(), "the part is still there");
            AcpOutputsCache.Copy done = cache.commit(pending);
            expect(cache.open(done.token) != null, "and it completes");
        });

        check("cache: a copy is bound to the pairing it was fetched under; after a revocation, a restart or another pairing it is never served, whatever grant a receiving app holds", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("a"));
            eq(PIN, copy.pin, "the pin is in the copy");
            PhoneLink.Pairing live = new PhoneLink.Pairing("Pixel", PIN, java.util.Arrays.asList("127.0.0.1"), 1, null);
            PhoneLink.Connection connected = new PhoneLink.Connection(PhoneLink.State.CONNECTED, 0, 0);
            expect(AcpOutputsCache.servable(cache.open(copy.token), PhoneLink.livePin(live, connected)), "served while the pairing is live");
            // the same copy read by fresh objects (a new process): the record holds the pin
            AcpOutputsCache reopened = new AcpOutputsCache(new File(copy.file.getParentFile().getParent()), new FakeClock());
            eq(PIN, reopened.open(copy.token).pin, "the pin survives a restart");
            PhoneLink.Pairing revoked = live.asRevoked(); // what a restart loads from the marked pairing.json
            expect(!AcpOutputsCache.servable(reopened.open(copy.token), PhoneLink.livePin(revoked, new PhoneLink.Connection(PhoneLink.State.UNPAIRED, 0, 0))), "revoked: refused");
            expect(!AcpOutputsCache.servable(reopened.open(copy.token), PhoneLink.livePin(revoked, connected)), "marked revoked even if a connection says otherwise");
            expect(!AcpOutputsCache.servable(reopened.open(copy.token), PhoneLink.livePin(null, null)), "no pairing: refused");
            expect(!AcpOutputsCache.servable(reopened.open(copy.token), "pin-of-another-device"), "another pairing: refused");
            expect(!AcpOutputsCache.servable(copy, ""), "an empty pin is no pairing");
            eq(1, reopened.purgeOtherPairings("pin-of-another-device"), "the copies of the pairing that is gone are deleted");
            eq(null, reopened.open(copy.token), "and the grant finds nothing");
            AcpOutputsCache.Copy again = put(reopened, "app", "s1", "file:a.txt", "a.txt", bytes("a"));
            eq(0, reopened.purgeOtherPairings(PIN), "the live pairing's copies stay");
            eq(1, reopened.purgeOtherPairings(null), "no live pairing: every copy goes");
            eq(null, reopened.open(again.token), "gone");
        });

        check("cache: a restored pairing the device has not answered denies access and purges nothing, not a copy and not a download in flight; only a refused pairing or another one purges", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("a"));
            PhoneLink.Pairing restored = new PhoneLink.Pairing("Pixel", PIN, java.util.Arrays.asList("127.0.0.1"), 1, null, false, 1, true);
            PhoneLink.Connection reconnecting = new PhoneLink.Connection(PhoneLink.State.RECONNECTING, 0, 0);
            PhoneLink.Connection connected = new PhoneLink.Connection(PhoneLink.State.CONNECTED, 0, 0);
            eq(PhoneLink.Standing.UNANSWERED, PhoneLink.standing(restored, reconnecting), "restored and not answered");
            AcpOutputsCache.Pending inFlight = cache.begin("app", "s1", "file:b.txt", "b.txt", PIN); // a download staged under the issuer's pin
            Files.write(inFlight.part.toPath(), bytes("b"));
            expect(!cache.admit(PhoneLink.standing(restored, reconnecting), PhoneLink.livePin(restored, reconnecting)), "denied until the device answers");
            expect(cache.open(copy.token) != null, "the finished copy is still there");
            expect(inFlight.part.exists() && inFlight.dir.isDirectory(), "and so is the download in flight");
            // the device answers: live, the live pairing's copies stay, a download in flight under the same pin too
            PhoneLink.Pairing answered = restored.asAnswered();
            expect(cache.admit(PhoneLink.standing(answered, connected), PhoneLink.livePin(answered, connected)), "live after the answer");
            expect(inFlight.dir.isDirectory() && cache.open(copy.token) != null, "a provider lookup during a download deletes neither");
            AcpOutputsCache.Copy done = cache.commit(inFlight);
            eq(PIN, done.pin, "the download commits under the pairing that authenticated it");
            expect(AcpOutputsCache.servable(cache.open(done.token), PhoneLink.livePin(answered, connected)), "and is served");
            // another pairing: the copies of the old one go, an in-flight download staged under the old pin too
            AcpOutputsCache.Pending old = cache.begin("app", "s1", "file:c.txt", "c.txt", PIN);
            PhoneLink.Pairing other = new PhoneLink.Pairing("Other", "pin-of-another-device", java.util.Arrays.asList("127.0.0.1"), 1, null);
            expect(cache.admit(PhoneLink.standing(other, connected), PhoneLink.livePin(other, connected)), "the other pairing is live");
            expect(cache.open(done.token) == null && !old.dir.exists(), "a different pairing purges what is not its own");
            // refused: everything goes
            AcpOutputsCache.Copy again = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("a"));
            PhoneLink.Pairing refused = answered.asRevoked();
            eq(PhoneLink.Standing.GONE, PhoneLink.standing(refused, new PhoneLink.Connection(PhoneLink.State.UNPAIRED, 0, 0)), "refused");
            expect(!cache.admit(PhoneLink.Standing.GONE, null), "denied");
            eq(null, cache.open(again.token), "and the copies are gone");
            eq(PhoneLink.Standing.GONE, PhoneLink.standing(null, null), "no pairing at all");
        });

        check("cache: a deleted task's copies go, the others stay; unpairing removes everything of the backend", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy a = put(cache, "app", "s1", "file:a", "a.txt", bytes("a"));
            AcpOutputsCache.Copy b = put(cache, "app", "s2", "file:b", "b.txt", bytes("b"));
            AcpOutputsCache.Copy c = put(cache, "vm", "s1", "file:c", "c.txt", bytes("c"));
            eq(1, cache.purgeSession("app", "s1"), "one copy of that task");
            eq(null, cache.open(a.token), "gone");
            expect(cache.open(b.token) != null && cache.open(c.token) != null, "the others stay (the same session id on another backend too)");
            eq(1, cache.purgeBackend("app"), "the backend's copies");
            eq(null, cache.open(b.token), "gone");
            expect(cache.open(c.token) != null, "another backend's copy stays");
            eq(1, cache.purgeBackend(null), "everything");
            eq(0, cache.copies().size(), "empty");
        });

        check("cache: the cap of 256 MiB drops the oldest and never the newest", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            long mib = 1L << 20;
            AcpOutputsCache.Copy first = putSparse(cache, "k1", 100 * mib);
            clock.now += 1000;
            AcpOutputsCache.Copy second = putSparse(cache, "k2", 100 * mib);
            clock.now += 1000;
            expect(cache.open(first.token) != null && cache.open(second.token) != null, "200 MiB fits");
            AcpOutputsCache.Copy third = putSparse(cache, "k3", 100 * mib);
            eq(null, cache.open(first.token), "the oldest went");
            expect(cache.open(second.token) != null && cache.open(third.token) != null, "the two newer stay");
            clock.now += 1000;
            AcpOutputsCache.Copy huge = putSparse(cache, "k4", 300 * mib);
            expect(cache.open(huge.token) != null, "a copy over the cap alone is kept while it is the newest");
            eq(null, cache.open(second.token), "the others went");
            eq(null, cache.open(third.token), "the others went");
        });

        check("cache: the newest copy of a file is found again (the offline fallback)", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("one"));
            clock.now += 1000;
            AcpOutputsCache.Copy newer = put(cache, "app", "s1", "file:a.txt", "a.txt", bytes("two"));
            AcpOutputsCache.Copy found = cache.find("app", "s1", "file:a.txt");
            expect(found != null && found.token.equals(newer.token), "the newest");
            eq(null, cache.find("app", "s2", "file:a.txt"), "another task");
            eq(null, cache.find("vm", "s1", "file:a.txt"), "another backend");
            eq(null, cache.find("app", "s1", "file:b.txt"), "another file");
            clock.now += AcpOutputsCache.TTL_MILLIS;
            eq(null, cache.find("app", "s1", "file:a.txt"), "expired copies are not offered");
        });

        check("cache: a damaged record or a missing data file is never served", () -> {
            File root = new File(temp(), "outputs");
            AcpOutputsCache cache = new AcpOutputsCache(root, new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:a", "a.txt", bytes("a"));
            File meta = new File(copy.file.getParentFile(), "meta");
            Files.write(meta.toPath(), bytes("garbage"));
            eq(null, cache.open(copy.token), "damaged record");
            AcpOutputsCache.Copy second = put(cache, "app", "s1", "file:b", "b.txt", bytes("b"));
            expect(second.file.delete(), "remove the data");
            eq(null, cache.open(second.token), "no data");
        });

        check("cache: the display name is cleaned when the record is made", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:x", "a/b/report\u202efdp.exe", bytes("x"));
            eq("reportfdp.exe", copy.name, "name");
            eq("reportfdp.exe", cache.open(copy.token).name, "name when read back");
        });

        check("cache: names and keys with non-ASCII or newlines survive the record", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s\u00e9", "file:\u5831\u544a/\ud83d\ude00.pdf", "\u5831\u544a.pdf", bytes("x"));
            AcpOutputsCache.Copy back = cache.open(copy.token);
            eq("s\u00e9", back.session, "session");
            eq("file:\u5831\u544a/\ud83d\ude00.pdf", back.key, "key");
            eq("\u5831\u544a.pdf", back.name, "name");
        });

        check("cache: a copy kept once by its content is exported under the name asked for, made once, and the key of the content still finds the first", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy first = put(cache, "app", "s1", "media:abc", "report-1.png", bytes("PNGDATA"));
            expect(cache.named(first, "report-1.png") == first, "the name it has: the copy itself");
            AcpOutputsCache.Copy other = cache.named(first, "other-1.png");
            eq("other-1.png", other.name, "the name of the page being looked at");
            expect(!other.token.equals(first.token), "a copy of its own");
            expect(Arrays.equals(Files.readAllBytes(other.file.toPath()), bytes("PNGDATA")), "the same bytes");
            eq(other.token, cache.named(first, "other-1.png").token, "made once for that name");
            eq("report-1.png", cache.open(first.token).name, "the first copy keeps its name");
            eq(first.token, cache.find("app", "s1", "media:abc").token, "the content's key still finds the first copy");
            eq("other-1.png", cache.named(first, "a/b/other-1.png").name, "a name is cleaned like any other");
        });

        check("provider: an address names a complete copy by its token alone, with the name of the record, and only reading is served", () -> {
            FakeClock clock = new FakeClock();
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), clock);
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:out/a.pdf", "a/b/report\u202efdp.exe", bytes("%PDF-1.4"));
            AcpOutputsCache.Copy bare = cache.openAddress(Arrays.asList(copy.token)), named = cache.openAddress(Arrays.asList(copy.token, "anything-the-sender-wrote.apk"));
            expect(bare != null && named != null && bare.file.equals(copy.file) && named.file.equals(copy.file), "the token alone, or the token and a name, gives the copy");
            eq("reportfdp.exe", named.name, "the display name is the record's, never the address's");
            eq(null, cache.openAddress(Arrays.asList(copy.token, "a", "b")), "a third segment");
            eq(null, cache.openAddress(new ArrayList<String>()), "no segment");
            eq(null, cache.openAddress(null), "no address");
            eq(null, cache.openAddress(Arrays.asList("..", "x")), "a path is never built from the address");
            eq(null, cache.openAddress(Arrays.asList(copy.token + "/../" + copy.token)), "a token with a path in it");
            eq(null, cache.openAddress(Arrays.asList(copy.token.replace(copy.token.charAt(0), copy.token.charAt(0) == 'a' ? 'b' : 'a'))), "an unknown token");
            AcpOutputsCache.Pending pending = cache.begin("app", "s1", "file:b", "b.pdf", PIN);
            Files.write(pending.part.toPath(), bytes("%PDF-1.4 half"));
            eq(null, cache.openAddress(Arrays.asList(pending.token, "b.pdf")), "a download in progress is never served");
            cache.abort(pending);
            clock.now += AcpOutputsCache.TTL_MILLIS;
            eq(null, cache.openAddress(Arrays.asList(copy.token)), "an expired copy");
            expect(AcpOutputsCache.readOnly("r"), "mode r");
            for (String mode : new String[] {"w", "rw", "wt", "rwt", "wa", "", null}) expect(!AcpOutputsCache.readOnly(mode), "mode " + mode + " is refused");
        });

        check("provider: the columns a receiving app asks for come from the record and the file", () -> {
            AcpOutputsCache cache = new AcpOutputsCache(new File(temp(), "outputs"), new FakeClock());
            AcpOutputsCache.Copy copy = put(cache, "app", "s1", "file:x", "notes.txt", bytes("hello"));
            Object[] both = AcpOutputsCache.row(copy, new String[] {AcpOutputsCache.COLUMN_NAME, AcpOutputsCache.COLUMN_SIZE});
            eq("notes.txt", both[0], "name");
            eq(5L, both[1], "size");
            Object[] other = AcpOutputsCache.row(copy, new String[] {AcpOutputsCache.COLUMN_SIZE, "_data", AcpOutputsCache.COLUMN_NAME});
            eq(5L, other[0], "size first");
            eq(null, other[1], "the path of the file is not a column");
            eq("notes.txt", other[2], "name last");
        });

        check("manifest: the outputs provider is not exported and grants by intent only; the PDF screen alone runs in the :pdf process; no screen of this feature is exported", () -> {
            org.w3c.dom.Document manifest = manifest(src);
            final String android = "http://schemas.android.com/apk/res/android";
            org.w3c.dom.Element provider = declared(manifest, "provider", ".AcpOutputsProvider");
            eq("false", provider.getAttributeNS(android, "exported"), "provider exported");
            eq("true", provider.getAttributeNS(android, "grantUriPermissions"), "provider grants by intent");
            eq("com.vokativ.phoneagent.authlab.outputs", provider.getAttributeNS(android, "authorities"), "authority");
            eq("", provider.getAttributeNS(android, "readPermission") + provider.getAttributeNS(android, "writePermission"), "no permission path around the grants");
            eq(0, provider.getElementsByTagName("grant-uri-permission").getLength(), "no pattern grants: only an intent's exact grant reads a copy");
            eq(0, provider.getElementsByTagName("path-permission").getLength(), "no path permission");
            for (String name : new String[] {".AcpPdfActivity", ".AcpImageActivity", ".AcpTextActivity"}) {
                org.w3c.dom.Element activity = declared(manifest, "activity", name);
                eq("false", activity.getAttributeNS(android, "exported"), name + " exported");
                eq(0, activity.getElementsByTagName("intent-filter").getLength(), name + " has no intent filter");
                eq(name.equals(".AcpPdfActivity") ? ":pdf" : "", activity.getAttributeNS(android, "process"), name + " process");
            }
            int exportedProviders = 0;
            org.w3c.dom.NodeList providers = manifest.getElementsByTagName("provider");
            for (int i = 0; i < providers.getLength(); i++) if ("true".equals(((org.w3c.dom.Element) providers.item(i)).getAttributeNS(android, "exported"))) exportedProviders++;
            eq(0, exportedProviders, "no provider of the app is exported");
        });

        // --- one fetch of a file at a time, and what a failed fetch says ------------------------------------------------------------

        check("fetch: one at a time per backend, task and path, however the link spells the path; the file is free again after", () -> {
            AcpMediaFetch.Once once = new AcpMediaFetch.Once();
            String key = AcpMediaFetch.Once.key("app", "s1", "notes/a.png");
            expect(once.begin(key), "the first tap starts");
            expect(!once.begin(AcpMediaFetch.Once.key("app", "s1", "./notes//a.png")), "a second tap on the same file, spelled with ./ and //, does not start");
            expect(once.begin(AcpMediaFetch.Once.key("app", "s2", "notes/a.png")) && once.begin(AcpMediaFetch.Once.key("vm", "s1", "notes/a.png")) && once.begin(AcpMediaFetch.Once.key("app", "s1", "notes/b.png")),
                "another task, another backend and another file are not held up");
            once.end(key);
            expect(once.begin(AcpMediaFetch.Once.key("app", "s1", "notes/a.png")), "free once the first ended");
            once.begin(AcpMediaFetch.Once.key("app", "s1", null)); // a null path is a key too, not an error
            java.util.concurrent.atomic.AtomicInteger started = new java.util.concurrent.atomic.AtomicInteger();
            java.util.concurrent.ExecutorService pool = java.util.concurrent.Executors.newFixedThreadPool(8);
            try {
                java.util.concurrent.CountDownLatch go = new java.util.concurrent.CountDownLatch(1);
                List<java.util.concurrent.Future<?>> taps = new ArrayList<>();
                for (int i = 0; i < 8; i++) taps.add(pool.submit(() -> { try { go.await(); } catch (InterruptedException ignored) { } if (once.begin("race")) started.incrementAndGet(); }));
                go.countDown();
                for (java.util.concurrent.Future<?> tap : taps) tap.get(10, java.util.concurrent.TimeUnit.SECONDS);
            } finally { pool.shutdownNow(); }
            eq(1, started.get(), "eight taps at once start one fetch");
        });

        check("link lookup: Cancel releases the key at once; the cancelled lookup's late completion frees nothing and a new tap's lookup keeps its key", () -> {
            AcpMediaFetch.Once lookups = new AcpMediaFetch.Once();
            String key = AcpMediaFetch.Once.key("app", "s1", "out/a.pdf");
            Object first = lookups.claim(key);
            expect(first != null && lookups.claim(key) == null, "a second tap while the first runs does nothing");
            expect(lookups.release(key, first), "Cancel frees the key (the dialog's Cancel releases with the lookup's own token)");
            Object second = lookups.claim(AcpMediaFetch.Once.key("app", "s1", "./out//a.pdf"));
            expect(second != null && second != first, "a new tap after Cancel starts a new lookup");
            expect(!lookups.release(key, first), "the cancelled lookup finishing late is stale: it reports so and does nothing");
            expect(lookups.claim(key) == null, "and it did not free the new lookup's key");
            expect(lookups.release(key, second) && lookups.claim(key) != null, "the new lookup frees its own key when it ends");
            expect(lookups.begin("plain") && !lookups.begin("plain"), "begin and end keep their meaning");
            lookups.end("plain");
            expect(lookups.begin("plain"), "free after end");
        });

        check("fetch: a refusal is sorted into gone, busy, too large, offline or failed", () -> {
            java.util.Map<String, Object> none = new java.util.LinkedHashMap<>();
            eq(AcpMediaFetch.Why.GONE, AcpMediaFetch.why(new AcpLink.Failure(404, "not_found", "x", 0, none)), "404");
            eq(AcpMediaFetch.Why.BUSY, AcpMediaFetch.why(new AcpLink.Failure(503, "busy", "x", 1, none)), "503");
            eq(AcpMediaFetch.Why.FAILED, AcpMediaFetch.why(new AcpLink.Failure(500, "", "x", 0, none)), "another status");
            eq(AcpMediaFetch.Why.TOO_LARGE, AcpMediaFetch.why(new PhoneLink.DownloadException("the files are too large", null, true)), "over the phone's limit");
            eq(AcpMediaFetch.Why.FAILED, AcpMediaFetch.why(new PhoneLink.DownloadException("the files could not be stored", new IOException("disk full"), false)), "no room on this phone is not 'offline'");
            eq(AcpMediaFetch.Why.OFFLINE, AcpMediaFetch.why(new IOException("no route to host")), "no answer");
            eq(AcpMediaFetch.Why.REVOKED, AcpMediaFetch.why(new PhoneLink.NotPairedException("the device refused this phone")), "a refused pairing is a revocation, not an outage: no offline copy stands in");
        });

        check("a linked file whose list fails because the host is busy or unreachable is still asked of the file route; a refused pairing, a 404 and other refusals are not", () -> {
            java.util.Map<String, Object> none = new java.util.LinkedHashMap<>();
            expect(AcpMediaFetch.opensByRouteAfterListFailure(new AcpLink.Failure(503, "busy", "x", 1, none)), "the list is busy (503): the file route may have a slot");
            expect(AcpMediaFetch.opensByRouteAfterListFailure(new IOException("no route to host")), "unreachable");
            expect(!AcpMediaFetch.opensByRouteAfterListFailure(new PhoneLink.NotPairedException("refused")), "a revoked pairing ends it");
            expect(!AcpMediaFetch.opensByRouteAfterListFailure(new AcpLink.Failure(404, "not_found", "x", 0, none)), "a 404 is the old host's tar fallback or a gone folder");
            expect(!AcpMediaFetch.opensByRouteAfterListFailure(new AcpLink.Failure(500, "", "x", 0, none)), "another refusal");
        });

        check("fetch: the sentences of a file too large, a picture the host cannot give and a file that went", () -> {
            expect(AcpWording.OPEN_TOO_LARGE.contains("too large") && !AcpWording.OPEN_TOO_LARGE.contains("reach"), "too large to bring to this phone, not an offline message");
            expect(!AcpWording.OPEN_TOO_LARGE.equals(AcpWording.OPEN_GONE) && !AcpWording.OPEN_TOO_LARGE.equals(AcpWording.openFailed("Pixel")), "its own sentence");
            eq("A picture (1.0 MB) is on " + Wording.SPARE_DEVICE + ".", AcpWording.imageOnDevice(1 << 20, ""), "the size note a card shows when the host has no media route");
            expect(!AcpWording.imageLoadFailed("Pixel").equals(AcpWording.imageOnDevice(1 << 20, "Pixel")), "and it is not the failure line");
        });

        finish();
    }
}
