package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * The phone's side of the two file routes of docs/ACP.md section 4 on the workstation, with no Android classes: the strict UTF-8 percent-codec
 * (AcpUri.query on the phone, JobServer.decodeQuery on the host), the URLs AcpLink builds for ls, file and media, and the real allow-list of the
 * phone's front door (PhoneListener) on exactly those URLs. The host's path rules and the streaming are tests/test_acp_files_route.py. Prints PASS or
 * FAIL per check, ALL PASS at the end.
 */
public final class AcpFilesCheck extends AcpKit {
    static final String ID = "0123456789abcdef", CLIENT = "c-abcdefghijklmnopqrstuvwxyz0123";

    /** A transport that records the target and answers what it is told. */
    static final class Recorder implements AcpLink.Transport {
        final List<String> targets = new ArrayList<>();
        int status = 200;
        String body = "{}";

        @Override public PhoneLink.Reply call(String method, String path, byte[] request, String key) {
            targets.add(path);
            return new PhoneLink.Reply(status, body.getBytes(StandardCharsets.UTF_8));
        }

        /** The sink the last download was given, and the body written into it for a 200 when {@link #streamBody} is set (a preview's answer comes as a download). */
        OutputStream lastSink;
        boolean streamBody;

        @Override public int download(String path, OutputStream sink) throws java.io.IOException {
            targets.add(path);
            lastSink = sink;
            if (streamBody && status == 200) sink.write(body.getBytes(StandardCharsets.UTF_8));
            return status;
        }

        String last() { return targets.get(targets.size() - 1); }
    }

    static boolean door(String target) {
        int question = target.indexOf('?');
        return PhoneListener.allowed("GET", question < 0 ? target : target.substring(0, question), question < 0 ? null : target.substring(question + 1));
    }

    static String longName() {
        StringBuilder out = new StringBuilder();
        while (out.length() < 1024) out.append("n");
        return out.toString();
    }

    /** {@code text} {@code times} times (String.repeat is not in the Java 8 API these checks compile against). */
    static String rep(String text, int times) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < times; i++) out.append(text);
        return out.toString();
    }

    public static void main(String[] args) {
        check("codec: every name the phone can ask for comes back exactly, as strict UTF-8 percent-escapes of everything but the unreserved characters", () -> {
            Recorder r = new Recorder();
            AcpLink link = new AcpLink(r, "app", CLIENT);
            String[] names = {"report.pdf", "\u62a5\u544a \u00e9.pdf", "a/b/c d.txt", "emoji \ud83d\ude00.png", "100% sure&more=1+2.txt", "~weird-name_.x", "caf\u00e9/na\u00efve", "x#y?z", longName()};
            for (String name : names) {
                eq(200, link.fetchFile(ID, name, new java.io.ByteArrayOutputStream()), "status");
                String target = r.last();
                String value = target.substring(target.indexOf("?path=") + 6);
                expect(value.matches("(?:[A-Za-z0-9._~-]|%[0-9A-F]{2})+"), "only unreserved characters and %XX: " + value);
                eq(name, JobServer.decodeQuery(value), "the host's decoding gives the name back");
                expect(door(target), "the door takes " + name.substring(0, Math.min(20, name.length())) + " as " + value.substring(0, Math.min(40, value.length())));
            }
            eq("%E6%8A%A5%E5%91%8A%20%C3%A9.pdf", AcpUri.query("\u62a5\u544a \u00e9.pdf"), "the exact bytes of a Chinese and accented name");
            eq("a%2Fb", AcpUri.query("a/b"), "a slash is escaped: the door matches the raw query and takes no raw slash");
        });

        check("request boundary: one canonical relative path, decoded once: ./ and // are dropped, and a name the host's route would refuse is refused here, nothing sent", () -> {
            Recorder r = new Recorder();
            AcpLink link = new AcpLink(r, "app", CLIENT);
            for (String spelled : new String[] {"./dist//app.bin", "dist/app.bin", "././dist///app.bin"}) {
                eq(200, link.fetchFile(ID, spelled, new java.io.ByteArrayOutputStream()), "status");
                eq("dist%2Fapp.bin", r.last().substring(r.last().indexOf("?path=") + 6), spelled + " asks for dist/app.bin");
            }
            eq(200, link.fetchFile(ID, "report%20final.txt", new java.io.ByteArrayOutputStream()), "status");
            eq("report%2520final.txt", r.last().substring(r.last().indexOf("?path=") + 6), "a literal percent is a percent: no second decoding");
            int sent = r.targets.size();
            for (String bad : new String[] {"../x", "a/../b", "a/.hidden", ".env", "/etc/passwd", "", "a\\b", "tab\tname", ".", "./", "//"}) {
                try { link.fetchFile(ID, bad, new java.io.ByteArrayOutputStream()); throw new AssertionError("sent " + bad); }
                catch (AcpLink.Failure refused) { eq(400, refused.status, "refused " + bad); }
            }
            eq(sent, r.targets.size(), "nothing refused was sent");
            eq("dist/app.bin", AcpUri.relativePath("./dist//app.bin"), "the one spelling lookup, key and fetch share");
            eq(null, AcpUri.relativePath(null), "null");
        });

        check("codec: a lone surrogate cannot be carried: the phone refuses in words and sends nothing", () -> {
            Recorder r = new Recorder();
            AcpLink link = new AcpLink(r, "app", CLIENT);
            try { link.fetchFile(ID, "bad\ud800.txt", new java.io.ByteArrayOutputStream()); throw new AssertionError("sent"); }
            catch (AcpLink.Failure refused) { eq(400, refused.status, "refused"); }
            eq(0, r.targets.size(), "nothing was sent");
            try { AcpUri.query("x\udc00"); throw new AssertionError("encoded"); } catch (IllegalArgumentException refused) { /* expected */ }
        });

        check("codec: the host's decoder refuses a bad escape, bytes that are not UTF-8, an overlong form and a cut sequence; '+' is a space as before", () -> {
            for (String bad : new String[] {"%FF", "%C0%AF", "%E6%8A", "%ED%A0%80", "%G1", "%2", "%", "a%", "%F4%90%80%80", "x\ud800"}) {
                try { JobServer.decodeQuery(bad); throw new AssertionError("decoded " + bad); } catch (IllegalArgumentException refused) { /* expected */ }
            }
            eq("a b", JobServer.decodeQuery("a+b"), "plus");
            eq("a b", JobServer.decodeQuery("a%20b"), "percent 20");
            eq("a+b", JobServer.decodeQuery("a%2Bb"), "an escaped plus stays a plus");
            eq("\u00e9", JobServer.decodeQuery("%c3%a9"), "lower-case hex digits");
        });

        check("ls: the URLs AcpLink builds are in the door's grammar; the changed_since time is plain digits", () -> {
            Recorder r = new Recorder();
            AcpLink link = new AcpLink(r, "app", CLIENT);
            link.listFiles(ID, null);
            eq("/v1/acp/sessions/" + ID + "/ls", r.last(), "no query");
            link.listFiles(ID, 1790000000.5);
            eq("/v1/acp/sessions/" + ID + "/ls?changed_since=1790000000.500", r.last(), "host seconds");
            link.listFiles(ID, 1790000000.5, true);
            eq("/v1/acp/sessions/" + ID + "/ls?changed_since=1790000000.500&generated=1", r.last(), "both");
            link.listFiles(ID, null, true);
            eq("/v1/acp/sessions/" + ID + "/ls?generated=1", r.last(), "only generated");
            link.listFiles(ID, -5.0);
            eq("/v1/acp/sessions/" + ID + "/ls?changed_since=0.000", r.last(), "a negative time is zero");
            link.listFiles(ID, Double.NaN);
            eq("/v1/acp/sessions/" + ID + "/ls?changed_since=0.000", r.last(), "NaN is zero");
            link.listFiles(ID, 1.0e9);
            expect(r.last().endsWith("changed_since=1000000000.000"), "no exponent: " + r.last());
            for (String target : r.targets) expect(door(target), "the door takes " + target);
        });

        check("ls: a 404 (Linux mode, an old host, a deleted task) is an AcpLink.Failure with status 404 and the host's code", () -> {
            Recorder r = new Recorder();
            r.status = 404;
            r.body = "{\"error\":\"not found\",\"code\":\"not_found\"}";
            try { new AcpLink(r, "vm", CLIENT).listFiles(ID, null); throw new AssertionError("answered"); }
            catch (AcpLink.Failure missing) { eq(404, missing.status, "status"); eq("not_found", missing.code, "code"); }
            eq("/vm/v1/acp/sessions/" + ID + "/ls", r.last(), "the Linux-mode prefix");
            expect(door(r.last()), "the door passes it on to agentd, which answers 404");
        });

        check("file: media goes by 64 lowercase hex characters only; the status of a refusal is returned, not thrown", () -> {
            Recorder r = new Recorder();
            AcpLink link = new AcpLink(r, "app", CLIENT);
            String digest = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
            eq(200, link.fetchMedia(ID, digest, new java.io.ByteArrayOutputStream()), "status");
            eq("/v1/acp/sessions/" + ID + "/file?media=" + digest, r.last(), "target");
            expect(door(r.last()), "the door takes it");
            for (String bad : new String[] {digest.toUpperCase(), digest.substring(1), digest + "0", "../x", "", null}) {
                try { link.fetchMedia(ID, bad, new java.io.ByteArrayOutputStream()); throw new AssertionError("sent " + bad); } catch (AcpLink.Failure refused) { eq(400, refused.status, "refused"); }
            }
            r.status = 404;
            eq(404, link.fetchFile(ID, "gone.txt", new java.io.ByteArrayOutputStream()), "a 404 is a status");
            r.status = 503;
            eq(503, link.fetchFile(ID, "busy.txt", new java.io.ByteArrayOutputStream()), "a 503 is a status");
        });

        check("door: the two routes are GET only, with exactly their query keys, each once, and nothing else", () -> {
            String base = "/v1/acp/sessions/" + ID;
            String digest = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
            String[] allowed = {base + "/ls", base + "/ls?changed_since=12.5", base + "/ls?generated=1", base + "/ls?generated=0&changed_since=1",
                base + "/file?path=a.txt", base + "/file?path=a%2Fb.txt", base + "/file?media=" + digest, base + "/file?path=%E6%8A%A5%E5%91%8A", base + "/file?path=%00",
                "/vm" + base + "/ls", "/vm" + base + "/file?path=a", base + "/file" /* no query: the door passes it, the host answers 404 */};
            for (String target : allowed) expect(door(target), "allowed: " + target);
            String[] refused = {base + "/ls?changed_since=1e9", base + "/ls?changed_since=-1", base + "/ls?changed_since=", base + "/ls?generated=2", base + "/ls?x=1",
                base + "/ls?generated=1&generated=1", base + "/ls?",
                base + "/file?", base + "/file?path=", base + "/file?path=a/b", base + "/file?path=a b", base + "/file?path=%", base + "/file?path=%G0",
                base + "/file?path=a%2", base + "/file?path=\u62a5\u544a", base + "/file?path=caf\u00e9", base + "/file?path=a&path=b", base + "/file?path=a&x=1",
                base + "/file?path=a\\b", base + "/file?path=a\nb", base + "/file?path=a#b", base + "/file?path=a?b",
                base + "/file?media=" + digest.toUpperCase(), base + "/file?media=" + digest.substring(1), base + "/file?media=" + digest + "0", base + "/file?media=%30",
                base + "/ls/", base + "/file/", base + "/LS", base + "/files?path=a", base + "/%66ile?path=a"};
            for (String target : refused) expect(!door(target), "refused: " + target);
            expect(!PhoneListener.allowed("POST", base + "/ls", null) && !PhoneListener.allowed("POST", base + "/file", "path=a") && !PhoneListener.allowed("DELETE", base + "/file", "path=a"), "other methods");
            expect(!PhoneListener.allowed("GET", "/v1/acp/sessions/xyz/file", "path=a") && !PhoneListener.allowed("GET", "/v1/acp/sessions/" + ID + "/../file", "path=a"), "the session id and the path are matched whole");
        });

        check("door: the live view has four routes, app backend only: frame is GET with since and client, hold, release and input are POST with client, and /vm answers none of them", () -> {
            String base = "/v1/acp/sessions/" + ID + "/browser/", client = "phone-0123456789abcdef";
            expect(PhoneListener.allowed("GET", base + "frame", "since=0") && PhoneListener.allowed("GET", base + "frame", "since=9&client=" + client) && PhoneListener.allowed("GET", base + "frame", "client=" + client + "&since=9"), "frame");
            for (String name : new String[] {"hold", "release", "input"}) {
                expect(PhoneListener.allowed("POST", base + name, "client=" + client) && PhoneListener.allowed("POST", base + name, null), name);
                expect(!PhoneListener.allowed("GET", base + name, "client=" + client) && !PhoneListener.allowed("PUT", base + name, "client=" + client), name + " is POST only");
                expect(!PhoneListener.allowed("POST", base + name, "client=short") && !PhoneListener.allowed("POST", base + name, "client=" + client + "&x=1") && !PhoneListener.allowed("POST", base + name, "since=0"), name + " takes only client");
                expect(!PhoneListener.allowed("POST", "/vm" + base + name, "client=" + client), name + " is not on /vm");
            }
            expect(!PhoneListener.allowed("POST", base + "frame", "since=0") && !PhoneListener.allowed("GET", "/vm" + base + "frame", "since=0"), "frame is GET only and not on /vm");
            expect(!PhoneListener.allowed("GET", base + "frame", "since=-1") && !PhoneListener.allowed("GET", base + "frame", "since=1&since=2") && !PhoneListener.allowed("GET", base + "frame", "since=1&x=1"), "frame's since");
            expect(!PhoneListener.allowed("POST", base + "tap", "client=" + client) && !PhoneListener.allowed("POST", base + "input/", "client=" + client), "no other path under browser/");
        });

        check("door: the longest name (1,024 bytes of 3-byte escapes) passes and one byte more does not; the match needs no deep recursion", () -> {
            String base = "/v1/acp/sessions/" + ID + "/file?path=";
            StringBuilder longest = new StringBuilder();
            for (int i = 0; i < 1024; i++) longest.append("%E6");
            expect(door(base + longest), "3,072 characters");
            expect(!door(base + longest + "a"), "3,073 characters");
            final boolean[] ok = {false};
            Thread small = new Thread(null, () -> ok[0] = door(base + longest), "small", 128 * 1024);
            small.start();
            try { small.join(); } catch (InterruptedException e) { throw new AssertionError(e); }
            expect(ok[0], "a 128 KiB stack is enough");
        });

        check("preview: AcpLink asks for one canonical path in the door's grammar, keeps the Linux-mode prefix, and refuses a name the route would refuse before sending anything", () -> {
            Recorder r = new Recorder();
            r.body = "{\"tiles\":[]}";
            r.streamBody = true;
            AcpLink link = new AcpLink(r, "app", CLIENT);
            link.preview(ID, "report.html", new AcpTransfer(true));
            eq("/v1/acp/sessions/" + ID + "/preview?path=report.html", r.last(), "target");
            link.preview(ID, "./out//\u62a5\u544a \u00e9.html", new AcpTransfer(true));
            eq("/v1/acp/sessions/" + ID + "/preview?path=out%2F%E6%8A%A5%E5%91%8A%20%C3%A9.html", r.last(), "one spelling, strict UTF-8 escapes");
            expect(door(r.last()), "the door takes it");
            new AcpLink(r, "vm", CLIENT).preview(ID, "a.html", new AcpTransfer(true));
            eq("/vm/v1/acp/sessions/" + ID + "/preview?path=a.html", r.last(), "the Linux-mode prefix");
            int sent = r.targets.size();
            for (String bad : new String[] {"../x.html", ".hidden.html", "/etc/a.html", "", "a\\b.html", "tab\tname.html", null, "bad\ud800.html"}) {
                try { link.preview(ID, bad, new AcpTransfer(true)); throw new AssertionError("sent " + bad); } catch (AcpLink.Failure refused) { eq(400, refused.status, "refused " + bad); }
            }
            eq(sent, r.targets.size(), "nothing refused was sent");
            r.status = 404;
            r.body = "{\"error\":\"not found\",\"code\":\"not_found\"}";
            try { link.preview(ID, "a.html", new AcpTransfer(true)); throw new AssertionError("answered"); } catch (AcpLink.Failure missing) { eq(404, missing.status, "a host without the route"); }
        });

        check("preview: the request is a download the user's Cancel can end (the connection is handed to the transfer while it runs), and an answer over 1 MiB is refused", () -> {
            Recorder r = new Recorder();
            r.body = "{\"tiles\":[]}";
            r.streamBody = true;
            AcpLink link = new AcpLink(r, "app", CLIENT);
            AcpTransfer transfer = new AcpTransfer(true);
            link.preview(ID, "a.html", transfer);
            expect(r.lastSink instanceof PhoneLink.Abortable, "the sink is abortable: PhoneLink hands it the connection");
            final boolean[] closed = {false};
            ((PhoneLink.Abortable) r.lastSink).attach(() -> closed[0] = true);
            transfer.cancel();
            expect(closed[0], "Cancel closes the connection the request is on");
            expect(((PhoneLink.Abortable) r.lastSink).aborted(), "and the exchange knows why it ended");
            r.body = "{\"pad\":\"" + rep("x", 1 << 20) + "\"}";
            try { link.preview(ID, "a.html", new AcpTransfer(true)); throw new AssertionError("a 1 MiB answer was taken"); } catch (java.io.IOException tooLarge) { expect(!(tooLarge instanceof AcpLink.Failure), "a broken exchange, not a refusal from the host"); }
        });

        check("door: preview is GET only, with the one key path (the file route's grammar), each once, and nothing else", () -> {
            String base = "/v1/acp/sessions/" + ID;
            String[] allowed = {base + "/preview?path=a.html", base + "/preview?path=out%2Freport.html", base + "/preview?path=%E6%8A%A5%E5%91%8A.html", "/vm" + base + "/preview?path=a.html",
                base + "/preview" /* no query: the door passes it, the host answers 404 */};
            for (String target : allowed) expect(door(target), "allowed: " + target);
            String[] refused = {base + "/preview?", base + "/preview?path=", base + "/preview?path=a/b.html", base + "/preview?path=a b.html", base + "/preview?path=%", base + "/preview?path=a&path=b",
                base + "/preview?path=a.html&x=1", base + "/preview?x=1", base + "/preview?media=" + rep("0", 64), base + "/preview/", base + "/previews?path=a.html", base + "/PREVIEW?path=a.html",
                base + "/preview?path=\u62a5\u544a.html", base + "/preview?path=a\\b.html", base + "/preview?path=a#b"};
            for (String target : refused) expect(!door(target), "refused: " + target);
            expect(!PhoneListener.allowed("POST", base + "/preview", "path=a.html") && !PhoneListener.allowed("DELETE", base + "/preview", "path=a.html"), "other methods");
            expect(!PhoneListener.allowed("GET", "/v1/acp/sessions/xyz/preview", "path=a.html"), "the session id is matched whole");
        });

        check("html: the host's reply is taken only when every name is 64 lowercase hex characters and every size is sane", () -> {
            String a = rep("a", 64), b = rep("b", 64), c = rep("c", 64);
            AcpHtml.Drawing d = AcpHtml.parse(j("{'title':'T','width':780,'page_cut':true,'tiles':[{'media':'" + a + "','bytes':1200,'height':1500},{'media':'" + b + "','bytes':900,'height':310}],"
                + "'text':{'media':'" + c + "','bytes':77,'cut':true}}"));
            expect(d != null, "a good reply");
            eq("T", d.title, "title");
            eq(780, d.width, "width");
            eq(2, d.tiles.size(), "tiles");
            eq(a, d.tiles.get(0).media, "first tile");
            eq(310, d.tiles.get(1).height, "height");
            eq(c, d.text.media, "text");
            expect(d.pageCut && d.textCut, "the cut flags");
            AcpHtml.Drawing plain = AcpHtml.parse(j("{'tiles':[{'media':'" + a + "','bytes':5,'height':9}]}"));
            expect(plain != null && plain.text == null && !plain.pageCut && plain.title.isEmpty(), "no text is no text, the rest defaults");
            expect(plain.sourceSha.isEmpty() && !plain.sourceSecret, "no source is no identity (a page, or an older host)");
            AcpHtml.Drawing svg = AcpHtml.parse(j("{'tiles':[{'media':'" + a + "','bytes':5,'height':9}],'source':{'sha256':'" + b + "','secret_hint':true}}"));
            expect(svg != null && svg.sourceSha.equals(b) && svg.sourceSecret, "an svg's source identity and hint are read");
            expect(AcpHtml.parse(j("{'tiles':[{'media':'" + a + "','bytes':5,'height':9}],'source':{'sha256':'nothex'}}")) == null, "an identity that is not 64 lowercase hex characters is not a reply");
            expect(!AcpHtml.parse(j("{'tiles':[{'media':'" + a + "','bytes':5,'height':9}],'source':{'secret_hint':true}}")).sourceSecret, "a hint with no identity binds to nothing");
            String ok = "{'media':'" + a + "','bytes':5,'height':9}";
            String[] bad = {"{}", "{'tiles':[]}", "{'tiles':'x'}", "{'tiles':[{'media':'abc','bytes':5,'height':9}]}", "{'tiles':[{'media':'" + a.toUpperCase() + "','bytes':5,'height':9}]}",
                "{'tiles':[{'media':'" + a + "','bytes':0,'height':9}]}", "{'tiles':[{'media':'" + a + "','bytes':5,'height':0}]}", "{'tiles':[{'media':'" + a + "','bytes':" + (AcpPreview.MAX_TILE_BYTES + 1) + ",'height':9}]}",
                "{'tiles':[" + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "]}", "{'tiles':[" + ok + "],'text':{'media':'x','bytes':5}}",
                "{'tiles':[" + ok + "],'text':{'media':'" + c + "','bytes':0}}"};
            for (String text : bad) expect(AcpHtml.parse(j(text)) == null, "not taken: " + text);
            expect(AcpHtml.parse(j("{'tiles':[" + ok + "],'text':'words'}")).text == null, "a text that is not a file name is no text (the pictures still come)");
            expect(AcpHtml.parse(j("{'tiles':[" + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "," + ok + "]}")) != null, "eight pictures are the most");
            expect(AcpHtml.parse(j("{'tiles':[" + ok + "],'width':99999}")).width <= 4096, "a width is bounded");
        });

        check("html: each refusal of the route has its own fallback, and only an answer of the host falls back to the text (a connection that failed is the ordinary fetch's to word)", () -> {
            java.util.Map<Integer, AcpHtml.Why> expected = new java.util.LinkedHashMap<>();
            expected.put(404, AcpHtml.Why.OLDER);
            expected.put(501, AcpHtml.Why.UNAVAILABLE);
            expected.put(503, AcpHtml.Why.BUSY);
            expected.put(504, AcpHtml.Why.SLOW);
            expected.put(413, AcpHtml.Why.TOO_BIG);
            expected.put(422, AcpHtml.Why.FAILED);
            expected.put(500, AcpHtml.Why.FAILED);
            expected.put(400, AcpHtml.Why.FAILED);
            for (java.util.Map.Entry<Integer, AcpHtml.Why> e : expected.entrySet()) {
                AcpLink.Failure failure = new AcpLink.Failure(e.getKey(), "", "x", 0, o());
                eq(e.getValue(), AcpHtml.why(failure), "status " + e.getKey());
                expect(AcpHtml.fallsBackToText(failure), "an answer of the host falls back: " + e.getKey());
            }
            expect(!AcpHtml.fallsBackToText(new java.io.IOException("connection reset")), "a connection that failed does not");
            expect(!AcpHtml.fallsBackToText(new java.net.SocketTimeoutException("read timed out")), "a read that timed out does not");
            expect(!AcpHtml.fallsBackToText(new PhoneLink.NotPairedException("unpaired")), "a refused pairing does not");
            java.util.Set<String> said = new java.util.HashSet<>();
            for (AcpHtml.Why why : AcpHtml.Why.values()) {
                String note = AcpWording.pageFallback(why, "the Pixel");
                expect(note.contains("page as text"), "each note says what is shown instead: " + note);
                said.add(note);
            }
            eq(AcpHtml.Why.values().length, said.size(), "each reason is worded on its own");
            expect(AcpWording.pageFallback(AcpHtml.Why.SLOW, "the Pixel").contains("too long"), "slow");
            expect(AcpWording.pageFallback(AcpHtml.Why.UNAVAILABLE, "the Pixel").contains("browser"), "no browser");
        });

        check("html: .html, .htm and .svg are drawn; the saved names are the page's, cleaned", () -> {
            for (String drawn : new String[] {"a.html", "A.HTML", "out/report.htm", "x.y.Html", "a.svg", "out/Art.SVG"}) expect(AcpHtml.drawable(drawn), drawn);
            for (String other : new String[] {"a.xhtml", "a.txt", "a.html.txt", "html", "a.svg.txt", "a.md", "a.htm.zip", "svg"}) expect(!AcpHtml.drawable(other), other);
            eq("report.png", AcpHtml.pictureName("report.html"), "one picture");
            eq("report.png", AcpHtml.pictureName("out/report.html"), "no folder");
            eq("05-book.png", AcpHtml.pictureName("05-book.svg"), "an svg's picture");
            eq("report (text).txt", AcpHtml.textName("report.html"), "the text");
            eq("reportfdp.png", AcpHtml.pictureName("report\u202efdp.html"), "no bidirectional override in a name");
            eq("html.png", AcpHtml.pictureName(".html"), "no leading dot (a name is never hidden)");
            expect(AcpHtml.pictureName(rep("x", 300) + ".html").length() <= AcpFileTypes.MAX_NAME + 8, "a long name stays short");
            expect(AcpWording.OPEN_BROWSER_QUESTION.contains("run on this phone") && AcpWording.OPEN_BROWSER_QUESTION.contains("internet"), "the warning says where the page runs and that it reaches out");
        });

        check("svg: only a .svg is an svg picture; a file of the folder named like the host's own page cannot be one", () -> {
            expect(AcpPreview.isSvg("a/b.svg") && AcpPreview.isSvg("B.SVG") && !AcpPreview.isSvg("a.svgz") && !AcpPreview.isSvg("a.html"), "the extension decides");
            expect(AcpPreview.isPage("a.svg") && AcpPreview.isPage("a.html") && AcpPreview.isPage("a.htm") && !AcpPreview.isPage("a.png"), "the route takes pages and svg, nothing else");
            expect(AcpWording.svgFallback(AcpHtml.Why.OLDER, "the Pixel").contains("cannot draw SVG"), "an older host");
            expect(AcpWording.svgFallback(AcpHtml.Why.SLOW, "the Pixel").contains("could not draw this picture"), "any other refusal");
            expect(AcpFileTypes.inApp("a.svg") && AcpFileTypes.kind("a.svg") == AcpFileTypes.SVG, "an svg is shown in the app");
        });

        check("png: the tiles of a long page are written as one picture, a row at a time, and a reader gives every pixel back", () -> {
            final int w = 37;
            final int[] heights = {5, 7, 3};
            final java.util.List<int[]> source = new java.util.ArrayList<>();
            for (int tile = 0; tile < heights.length; tile++) for (int y = 0; y < heights[tile]; y++) {
                int[] row = new int[w];
                for (int x = 0; x < w; x++) row[x] = ((tile == 1 && x % 5 == 0 ? 0x80 : 0xff) << 24) | (((x * 7 + y * 13 + tile * 50) & 0xff) << 16) | (((x * 3) & 0xff) << 8) | ((y * 29 + tile) & 0xff);
                source.add(row);
            }
            final int[] asked = {0};
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            AcpPng.write(w, source.size(), new AcpPng.Rows() {
                @Override public void next(int[] argb) { System.arraycopy(source.get(asked[0]++), 0, argb, 0, w); }
            }, out);
            eq(source.size(), asked[0], "a row asked for once per row of the picture");
            java.awt.image.BufferedImage back = javax.imageio.ImageIO.read(new java.io.ByteArrayInputStream(out.toByteArray()));
            expect(back != null && back.getWidth() == w && back.getHeight() == source.size(), "a reader takes it: " + (back == null ? "null" : back.getWidth() + "x" + back.getHeight()));
            int wrong = 0;
            for (int y = 0; y < source.size(); y++) for (int x = 0; x < w; x++) if (back.getRGB(x, y) != source.get(y)[x]) wrong++;
            eq(0, wrong, "pixels that differ");
            // a flat page is small (the filters and the deflate do their work) and a tall one is no more than its rows
            java.io.ByteArrayOutputStream flat = new java.io.ByteArrayOutputStream();
            AcpPng.write(780, 3000, new AcpPng.Rows() { @Override public void next(int[] argb) { java.util.Arrays.fill(argb, 0xff336699); } }, flat);
            expect(flat.size() < 20_000, "3000 flat rows of 780 px came to " + flat.size() + " bytes");
            java.awt.image.BufferedImage tall = javax.imageio.ImageIO.read(new java.io.ByteArrayInputStream(flat.toByteArray()));
            expect(tall.getHeight() == 3000 && tall.getRGB(779, 2999) == 0xff336699, "the tall picture reads back");
            for (int[] size : new int[][] {{0, 5}, {5, 0}, {-1, 5}, {20000, 20000}}) {
                try {
                    AcpPng.write(size[0], size[1], new AcpPng.Rows() { @Override public void next(int[] argb) { } }, new java.io.ByteArrayOutputStream());
                    expect(false, "refused: " + size[0] + "x" + size[1]);
                } catch (java.io.IOException refused) { /* as it must */ }
            }
        });

        finish();
    }
}
