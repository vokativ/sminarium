package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.net.InetAddress;
import java.nio.file.Files;
import java.util.List;

/** BrowserRules on a JVM (tests/test_pba_browser.py runs it): addresses, URL kinds, preview files, outputs, tiles. Prints PASS/FAIL lines. */
public final class BrowserRulesCheck {
    private static int failures;

    private static void check(String name, boolean ok) {
        System.out.println((ok ? "PASS " : "FAIL ") + name);
        if (!ok) failures++;
    }

    private static boolean blocked(String address) throws Exception {
        return BrowserRules.blockedAddress(InetAddress.getByName(address));
    }

    public static void main(String[] args) throws Exception {
        for (String a : new String[] {"127.0.0.1", "127.8.9.1", "0.0.0.0", "10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.1.10",
                "169.254.169.254", "100.64.0.1", "100.127.255.254", "224.0.0.1", "255.255.255.255", "198.18.0.1", "::1", "::", "fe80::1",
                "fd12:3456::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:192.168.0.1", "2002:c0a8:0101::1", "64:ff9b::c0a8:0101", "ff02::1"}) {
            check("blocked " + a, blocked(a));
        }
        for (String a : new String[] {"8.8.8.8", "1.1.1.1", "172.32.0.1", "100.128.0.1", "93.184.215.14", "2606:4700::6810:84e5", "::ffff:8.8.8.8"}) {
            check("allowed " + a, !blocked(a));
        }
        String host = BrowserRules.previewHost("20261124T101500Z-ab12");
        check("preview host is one label under pba.invalid", host.equals("s20261124t101500zab12.pba.invalid"));
        check("other sessions get another host", !host.equals(BrowserRules.previewHost("20261124T101500Z-ab13")));
        check("preview url", BrowserRules.classify("https://" + host + "/page.html", host) == BrowserRules.Kind.PREVIEW);
        check("another session's preview is blocked", BrowserRules.classify("https://sother.pba.invalid/x", host) == BrowserRules.Kind.BLOCKED);
        check("https is web", BrowserRules.classify("https://cdn.jsdelivr.net/npm/chart.js", host) == BrowserRules.Kind.WEB);
        check("https on 443 is web", BrowserRules.classify("https://example.com:443/", host) == BrowserRules.Kind.WEB);
        check("https on another port is blocked", BrowserRules.classify("https://example.com:8765/", host) == BrowserRules.Kind.BLOCKED);
        check("address literal is web (checked by address later)", BrowserRules.classify("https://127.0.0.1/", host) == BrowserRules.Kind.WEB);
        for (String u : new String[] {"http://example.com/", "file:///data/data/x", "content://x/y", "intent://x#Intent;end", "javascript:alert(1)",
                "https://user:pw@example.com/", "ftp://x/", "about:config", "ws://example.com/", "not a url"}) {
            check("blocked url " + u, BrowserRules.classify(u, host) == BrowserRules.Kind.BLOCKED);
        }
        check("data inline", BrowserRules.classify("data:image/png;base64,AAAA", host) == BrowserRules.Kind.INLINE);
        check("blob inline", BrowserRules.classify("blob:https://x/123", host) == BrowserRules.Kind.INLINE);
        check("about:blank inline", BrowserRules.classify("about:blank", host) == BrowserRules.Kind.INLINE);

        File base = Files.createTempDirectory("browser-rules").toFile().getCanonicalFile();
        File work = new File(base, "harness/claude/home/work"), sub = new File(work, "site"), outside = new File(base, "secret");
        sub.mkdirs(); outside.mkdirs();
        File page = new File(sub, "index.html"), css = new File(work, "style.css"), secret = new File(outside, "token");
        Files.write(page.toPath(), "<p>x</p>".getBytes()); Files.write(css.toPath(), "p{}".getBytes()); Files.write(secret.toPath(), "t".getBytes());
        Files.createSymbolicLink(new File(work, "escape").toPath(), secret.toPath());
        check("root is the cwd when the page is inside it", work.equals(BrowserRules.previewRoot(base, work, page)));
        check("root is the page's folder otherwise", sub.equals(BrowserRules.previewRoot(base, new File(base, "secret"), page)));
        check("a page outside the app's files has no root", BrowserRules.previewRoot(sub, null, css) == null);
        check("a missing page has no root", BrowserRules.previewRoot(base, work, new File(work, "nope.html")) == null);
        check("preview reads a file", css.equals(BrowserRules.previewFile(work, "/style.css")));
        check("preview reads a nested file", page.equals(BrowserRules.previewFile(work, "/site/index.html")));
        check("a folder means its index.html", page.equals(BrowserRules.previewFile(work, "/site/")));
        check("percent-encoded names", css.equals(BrowserRules.previewFile(work, "/st%79le.css")));
        check("no .. out of the root", BrowserRules.previewFile(work, "/../secret/token") == null);
        check("no encoded .. out of the root", BrowserRules.previewFile(work, "/%2e%2e/%2e%2e/secret/token") == null);
        check("no symlink out of the root", BrowserRules.previewFile(work, "/escape") == null);
        check("no NUL", BrowserRules.previewFile(work, "/style.css%00.png") == null);
        File hidden = new File(work, ".claude"); hidden.mkdirs();
        File cred = new File(hidden, "credentials.json"); Files.write(cred.toPath(), "{}".getBytes());
        Files.createSymbolicLink(new File(work, "cred.json").toPath(), cred.toPath());
        check("no hidden folder (sign-in files)", BrowserRules.previewFile(work, "/.claude/credentials.json") == null);
        check("no encoded hidden folder", BrowserRules.previewFile(work, "/%2eclaude/credentials.json") == null);
        check("no symlink into a hidden folder", BrowserRules.previewFile(work, "/cred.json") == null);
        check("output inside the files", new File(work, "shot.png").equals(BrowserRules.outputFile(base, new File(work, "shot.png"))));
        check("output outside the files refused", BrowserRules.outputFile(work, new File(outside, "x.png")) == null);
        check("output into a missing folder refused", BrowserRules.outputFile(base, new File(work, "no/such/x.png")) == null);
        check("output onto a folder refused", BrowserRules.outputFile(base, sub) == null);

        check("bound default", BrowserRules.bound(0, 390, 200, 2000) == 390);
        check("bound low", BrowserRules.bound(5, 390, 200, 2000) == 200);
        check("bound high", BrowserRules.bound(99999, 390, 200, 2000) == 2000);
        check("phone output width", BrowserRules.outputWidth(390) == 780);
        check("desktop output width capped", BrowserRules.outputWidth(1280) == 1280);
        List<int[]> tiles = BrowserRules.tiles(12408, 1024, 780);
        check("tiles cover the page", !BrowserRules.truncated(12408, tiles) && tiles.get(0)[0] == 0);
        check("tile height is 1500 output px", tiles.get(0)[1] == (int) Math.floor(1500.0 * 1024 / 780));
        check("last tile ends at the page end", tiles.get(tiles.size() - 1)[0] + tiles.get(tiles.size() - 1)[1] == 12408);
        boolean small = true;
        for (int[] t : BrowserRules.tiles(52500, 3360, 1280)) small &= (long) 3360 * t[1] <= BrowserRules.MAX_BITMAP_PIXELS;
        check("desktop tiles stay under the bitmap budget", small);
        List<int[]> many = BrowserRules.tiles(1_000_000, 1024, 780);
        check("at most MAX_TILES tiles", many.size() == BrowserRules.MAX_TILES && BrowserRules.truncated(1_000_000, many));
        check("viewport is one tile", BrowserRules.tiles(2216, 1024, 780).size() == 2 || BrowserRules.tiles(1969, 1024, 780).size() == 1);
        check("mime html", BrowserRules.mimeType("A.HTML").equals("text/html"));
        check("mime unknown", BrowserRules.mimeType("x.bin").equals("application/octet-stream"));
        check("no filling passwords", BrowserRules.unfillable("Password") && BrowserRules.unfillable("hidden") && !BrowserRules.unfillable("text"));
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
