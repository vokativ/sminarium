package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.net.Inet4Address;
import java.net.Inet6Address;
import java.net.InetAddress;
import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * The rules of the agents' browser (`pba-browser`, BrowserHost; D77, docs/BROWSER.md) that need no Android: which addresses a page may
 * reach, which file of the agent's folder a preview may read, how a command's numbers are bounded and how a long page is cut into
 * tiles. Plain Java, so tests/BrowserRulesCheck.java runs it on a JVM.
 */
final class BrowserRules {
    private BrowserRules() { }

    /** The virtual origin's domain: `.invalid` never resolves, so nothing but our own interception can answer it. */
    static final String PREVIEW_DOMAIN = "pba.invalid";
    /** CSS widths and heights a call may ask for. */
    static final int MIN_SIZE = 200, MAX_WIDTH = 2000, MAX_HEIGHT = 4000;
    /** The longest page drawn, in CSS pixels; longer pages are cut off there (the answer says so). */
    static final int MAX_PAGE_CSS = 20000;
    /** The tallest tile, in output pixels: an agent's image viewer shrinks taller pictures until small text is unreadable. */
    static final int TILE_OUT = 1500;
    /** The widest picture written, in output pixels. */
    static final int MAX_OUT_WIDTH = 1280;
    /** At most this many tiles (and PDF pages) for one call. */
    static final int MAX_TILES = 20;
    /** The most pixels one bitmap may hold (about 64 MB at four bytes a pixel). */
    static final long MAX_BITMAP_PIXELS = 16_000_000L;
    /** The longest text a `text` call returns, in characters. */
    static final int MAX_TEXT = 200_000;
    /** The longest request line the host reads, in bytes. */
    static final int MAX_REQUEST = 64 * 1024;

    /**
     * True if a page must never reach this address: loopback (the job server, sign-in callbacks), any-local, link-local, private
     * (RFC 1918 and IPv6 unique-local), carrier-grade NAT (Tailscale's 100.64/10), benchmarking, reserved and multicast ranges, and
     * IPv4-mapped forms of all of these.
     */
    static boolean blockedAddress(InetAddress address) {
        if (address.isLoopbackAddress() || address.isAnyLocalAddress() || address.isLinkLocalAddress() || address.isSiteLocalAddress()
            || address.isMulticastAddress()) return true;
        byte[] b = address.getAddress();
        if (address instanceof Inet6Address) {
            if ((b[0] & 0xfe) == 0xfc) return true; // fc00::/7 unique local
            boolean mapped = true;
            for (int i = 0; i < 10; i++) if (b[i] != 0) mapped = false;
            if (mapped && (b[10] & 0xff) == 0xff && (b[11] & 0xff) == 0xff) {
                byte[] v4 = {b[12], b[13], b[14], b[15]};
                try { return blockedAddress(InetAddress.getByAddress(v4)); } catch (IOException impossible) { return true; }
            }
            if ((b[0] & 0xff) == 0x20 && (b[1] & 0xff) == 0x02) return true; // 2002::/16 6to4 can wrap a private IPv4
            if ((b[0] & 0xff) == 0x00 && (b[1] & 0xff) == 0x64 && (b[2] & 0xff) == 0xff && (b[3] & 0xff) == 0x9b) return true; // 64:ff9b::/96 NAT64 can too
            return false;
        }
        if (!(address instanceof Inet4Address)) return true;
        int a0 = b[0] & 0xff, a1 = b[1] & 0xff, a2 = b[2] & 0xff;
        if (a0 == 0 || a0 == 10 || a0 == 127) return true;
        if (a0 == 100 && a1 >= 64 && a1 <= 127) return true; // 100.64.0.0/10 carrier-grade NAT, Tailscale
        if (a0 == 169 && a1 == 254) return true;
        if (a0 == 172 && a1 >= 16 && a1 <= 31) return true;
        if (a0 == 192 && a1 == 168) return true;
        if (a0 == 192 && a1 == 0 && (a2 == 0 || a2 == 2)) return true;
        if (a0 == 198 && (a1 == 18 || a1 == 19)) return true;
        if (a0 == 198 && a1 == 51 && a2 == 100) return true;
        if (a0 == 203 && a1 == 0 && a2 == 113) return true;
        return a0 >= 224; // multicast and 240/4
    }

    /** What a request may do, before any address is looked up. */
    enum Kind { PREVIEW, WEB, INLINE, BLOCKED }

    /**
     * The kind of a URL a page (or the agent) asks for: PREVIEW for this session's virtual origin, WEB for an https URL with a host
     * (its addresses are checked next), INLINE for data:, blob: and about:blank, BLOCKED for everything else (http, file, content,
     * intent, javascript and other schemes, other preview hosts, a URL with user info).
     */
    static Kind classify(String url, String previewHost) {
        URI uri;
        try { uri = new URI(url); } catch (Exception bad) { return Kind.BLOCKED; }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (scheme.equals("data") || scheme.equals("blob")) return Kind.INLINE;
        if (scheme.equals("about")) return "about:blank".equals(url) ? Kind.INLINE : Kind.BLOCKED;
        if (!scheme.equals("https") || uri.getRawUserInfo() != null) return Kind.BLOCKED;
        String host = uri.getHost();
        if (host == null || host.isEmpty()) return Kind.BLOCKED;
        host = host.toLowerCase(Locale.ROOT);
        if (host.equals(PREVIEW_DOMAIN) || host.endsWith("." + PREVIEW_DOMAIN)) return host.equals(previewHost) ? Kind.PREVIEW : Kind.BLOCKED;
        if (uri.getPort() != -1 && uri.getPort() != 443) return Kind.BLOCKED;
        return Kind.WEB; // an address literal too: the host checks every address with blockedAddress
    }

    /** The preview host of a session: one label from the session id, so two sessions never share cookies or storage. */
    static String previewHost(String sessionId) {
        String label = sessionId.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9]", "");
        if (label.isEmpty()) label = "x";
        if (label.length() > 40) label = label.substring(label.length() - 40);
        return "s" + label + "." + PREVIEW_DOMAIN;
    }

    /**
     * The file of the preview folder a preview URL's path names, or null: the path is decoded, must name no hidden file or folder
     * (a segment starting with a dot), must stay inside root after resolving every symlink, and must be a regular readable file. root is
     * canonical.
     */
    static File previewFile(File root, String rawPath) {
        if (rawPath == null) return null;
        String path;
        try { path = java.net.URLDecoder.decode(rawPath.replace("+", "%2B"), "UTF-8"); } catch (Exception bad) { return null; }
        if (path.indexOf('\0') >= 0) return null;
        // No hidden file or folder: an agent's home holds its sign-in files under dot-folders (.claude, .codex, .pi, .gemini, .vibe),
        // and a page's script could read them from the same origin and send them out.
        for (String part : path.split("/")) if (part.startsWith(".")) return null;
        if (path.endsWith("/")) path = path + "index.html";
        try {
            File file = new File(root, path).getCanonicalFile();
            if (!inside(root, file) || !file.isFile() || !file.canRead()) return null;
            String relative = file.getPath().substring(root.getPath().length());
            for (String part : relative.split(java.util.regex.Pattern.quote(File.separator))) if (part.startsWith(".")) return null; // via a symlink
            return file;
        } catch (IOException unreadable) {
            return null;
        }
    }

    /** True if file is root or below it (both canonical). */
    static boolean inside(File root, File file) {
        String r = root.getPath(), f = file.getPath();
        return f.equals(r) || f.startsWith(r.endsWith(File.separator) ? r : r + File.separator);
    }

    /**
     * The folder a preview of `page` may read: the caller's working folder when the page is inside it (so `../style.css` from a page in
     * a subfolder still works), else the page's own folder. Both must be inside `allowed` (the app's files). Null if the page is not
     * a readable file there.
     */
    static File previewRoot(File allowed, File cwd, File page) {
        try {
            File p = page.getCanonicalFile(), a = allowed.getCanonicalFile();
            if (!p.isFile() || !inside(a, p)) return null;
            if (cwd != null) {
                File c = cwd.getCanonicalFile();
                if (inside(a, c) && inside(c, p)) return c;
            }
            return p.getParentFile();
        } catch (IOException unreadable) {
            return null;
        }
    }

    /** A path the host may write a picture or PDF to: inside `allowed`, not a directory, its folder existing. */
    static File outputFile(File allowed, File out) {
        try {
            File o = out.getCanonicalFile(), a = allowed.getCanonicalFile();
            if (!inside(a, o) || o.equals(a) || o.isDirectory()) return null;
            File parent = o.getParentFile();
            return parent != null && parent.isDirectory() ? o : null;
        } catch (IOException unreadable) {
            return null;
        }
    }

    /** n bounded to [min, max]; dflt when n is 0 (not given). */
    static int bound(int n, int dflt, int min, int max) {
        if (n == 0) return dflt;
        return Math.max(min, Math.min(max, n));
    }

    /** The output width of a picture of a page cssWidth wide: twice the CSS width (sharp text), at most MAX_OUT_WIDTH. */
    static int outputWidth(int cssWidth) {
        return Math.min(cssWidth * 2, MAX_OUT_WIDTH);
    }

    /**
     * Tiles of a page: the top device-pixel offset and height of each, for a page `pagePx` device pixels tall drawn `devWidth` wide
     * and written `outWidth` wide, each tile at most TILE_OUT output pixels and MAX_BITMAP_PIXELS device pixels, at most MAX_TILES.
     */
    static List<int[]> tiles(int pagePx, int devWidth, int outWidth) {
        List<int[]> out = new ArrayList<int[]>();
        if (pagePx <= 0 || devWidth <= 0 || outWidth <= 0) return out;
        int tile = (int) Math.max(1, Math.floor((double) TILE_OUT * devWidth / outWidth));
        tile = (int) Math.min(tile, MAX_BITMAP_PIXELS / devWidth);
        for (int top = 0; top < pagePx && out.size() < MAX_TILES; top += tile) out.add(new int[] {top, Math.min(tile, pagePx - top)});
        return out;
    }

    /** True if the page is longer than the tiles cover. */
    static boolean truncated(int pagePx, List<int[]> tiles) {
        if (tiles.isEmpty()) return pagePx > 0;
        int[] last = tiles.get(tiles.size() - 1);
        return last[0] + last[1] < pagePx;
    }

    /** The MIME type of a preview file, from its name. */
    static String mimeType(String name) {
        String n = name.toLowerCase(Locale.ROOT);
        int dot = n.lastIndexOf('.');
        String ext = dot < 0 ? "" : n.substring(dot + 1);
        switch (ext) {
            case "html": case "htm": return "text/html";
            case "css": return "text/css";
            case "js": case "mjs": return "text/javascript";
            case "json": return "application/json";
            case "svg": return "image/svg+xml";
            case "png": return "image/png";
            case "jpg": case "jpeg": return "image/jpeg";
            case "gif": return "image/gif";
            case "webp": return "image/webp";
            case "avif": return "image/avif";
            case "ico": return "image/x-icon";
            case "woff": return "font/woff";
            case "woff2": return "font/woff2";
            case "ttf": return "font/ttf";
            case "otf": return "font/otf";
            case "txt": case "md": case "csv": return "text/plain";
            case "pdf": return "application/pdf";
            case "mp4": return "video/mp4";
            case "webm": return "video/webm";
            case "mp3": return "audio/mpeg";
            case "wasm": return "application/wasm";
            default: return "application/octet-stream";
        }
    }

    /** True for an input a `fill` must not touch: passwords, hidden fields and file pickers. */
    static boolean unfillable(String type) {
        String t = type == null ? "" : type.toLowerCase(Locale.ROOT);
        return t.equals("password") || t.equals("hidden") || t.equals("file");
    }

    /**
     * The address and title of the page the shared browser has open, tagged with the session that owns the page. One immutable value, so a reader never sees the
     * address of one page with the title of another. Only the owner is ever told them ({@link #forSession}): the browser serves one session at a time, and an
     * idempotent release or a state read for another session must not carry the owner's page.
     */
    static final class PageMeta {
        static final PageMeta NONE = new PageMeta(null, "", "");
        final String owner, url, title;

        PageMeta(String owner, String url, String title) {
            this.owner = owner;
            this.url = url == null ? "" : url;
            this.title = title == null ? "" : title;
        }

        /** The same page with a new title: its owner and address stay. */
        PageMeta withTitle(String newTitle) { return new PageMeta(owner, url, newTitle); }

        /** What {@code id} may be told of the page: all of it for the owner, {@link #NONE} (no address, no title) for any other session. */
        PageMeta forSession(String id) { return id != null && id.equals(owner) ? this : NONE; }
    }
}
