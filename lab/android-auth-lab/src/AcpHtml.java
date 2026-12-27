package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * An HTML page of the agent's folder on the phone (docs/ACP_CLIENT.md "HTML pages"): the order the phone offers it in (a picture of the page made on the host; then the page's
 * text; last, the phone's own browser behind a question), what the host's reply to GET .../preview holds, the names of what is saved, and why a page falls back to its text.
 * Plain Java, no Android classes: checked on the workstation. The route itself is {@link AcpPreview} and {@link AcpBroker}.
 */
final class AcpHtml {
    private AcpHtml() { }

    /** One file the host kept in the session's media folder: its name (64 hex characters), its size and, for a picture, its height in pixels. */
    static final class Part {
        final String media;
        final long bytes;
        final int height;

        Part(String media, long bytes, int height) { this.media = media; this.bytes = bytes; this.height = height; }
    }

    /**
     * What the host drew: the page's title, the width of its pictures in pixels, the pictures from the top, the page's text if it has any, and, for an SVG, the sha-256 of the bytes the
     * picture was drawn from and whether those bytes may hold a secret (the original's export and its question are bound to them; "" from an older host).
     */
    static final class Drawing {
        final String title;
        final int width;
        final List<Part> tiles;
        final Part text;
        final boolean textCut, pageCut, sourceSecret;
        final String sourceSha;

        Drawing(String title, int width, List<Part> tiles, Part text, boolean textCut, boolean pageCut, String sourceSha, boolean sourceSecret) {
            this.title = title; this.width = width; this.tiles = tiles; this.text = text; this.textCut = textCut; this.pageCut = pageCut; this.sourceSha = sourceSha; this.sourceSecret = sourceSecret;
        }
    }

    /** True for a file the phone draws as a picture made on the host: a page ({@code .html}, {@code .htm}) or an SVG picture ({@code .svg}). */
    static boolean drawable(String name) { return AcpPreview.isPage(name); }

    /**
     * Reads the host's reply, or null for one that cannot be used: no pictures, more than {@link AcpPreview#MAX_TILES}, a name that is not 64 lowercase hex characters, a
     * size that is not positive or is over what the viewer fetches ({@link AcpPreview#MAX_TILE_BYTES}). Nothing the host says is trusted beyond that: the pictures are fetched by name
     * from the file route, which checks them again, and decoded by the viewer, which checks the bytes.
     */
    static Drawing parse(Map<String, Object> body) {
        List<Object> listed = AcpValues.list(body, "tiles");
        if (listed.isEmpty() || listed.size() > AcpPreview.MAX_TILES) return null;
        List<Part> tiles = new ArrayList<>();
        for (Object entry : listed) {
            Part part = part(AcpValues.map(entry), true);
            if (part == null || part.bytes > AcpPreview.MAX_TILE_BYTES) return null;
            tiles.add(part);
        }
        Map<String, Object> text = AcpValues.map(body, "text");
        Part words = AcpValues.isMap(body.get("text")) ? part(text, false) : null;
        if (AcpValues.isMap(body.get("text")) && words == null) return null;
        Map<String, Object> source = AcpValues.map(body, "source");
        String sha = AcpValues.isMap(body.get("source")) ? AcpValues.str(source, "sha256") : "";
        if (!sha.isEmpty() && !sha.matches("[0-9a-f]{64}")) return null; // an identity that is not one: the reply is not used
        return new Drawing(AcpValues.str(body, "title"), (int) Math.max(0, Math.min(4096, AcpValues.lng(body, "width", 0))), Collections.unmodifiableList(tiles), words,
            words != null && AcpValues.bool(text, "cut", false), AcpValues.bool(body, "page_cut", false), sha, !sha.isEmpty() && AcpValues.bool(source, "secret_hint", false));
    }

    private static Part part(Map<String, Object> from, boolean picture) {
        String media = AcpValues.str(from, "media");
        long bytes = AcpValues.lng(from, "bytes", -1), height = AcpValues.lng(from, "height", 0);
        if (!media.matches("[0-9a-f]{64}") || bytes <= 0 || (picture && (height <= 0 || height > 1_000_000))) return null;
        return new Part(media, bytes, (int) height);
    }

    /** Why the host could not draw the page; each has its own plain sentence ({@link AcpWording#pageFallback}) and all of them show the page's text instead. */
    enum Why {
        /** 404: a host with no such route (Linux mode, an older app), or the file went (the text fetch that follows says so). */
        OLDER,
        /** 501: the host has no browser (no web engine, or it was closed until the app restarts). */
        UNAVAILABLE,
        /** 503: the host is drawing another page, or the browser has other calls queued. */
        BUSY,
        /** 504: the page took too long. */
        SLOW,
        /** 413: the page file is over what the host draws. */
        TOO_BIG,
        /** 422 or anything else the host answered: the page was refused, did not load, drew nothing, or crashed the browser. */
        FAILED
    }

    /** What a refusal of GET .../preview means for the phone. */
    static Why why(AcpLink.Failure failure) {
        switch (failure.status) {
            case 404: return Why.OLDER;
            case 501: return Why.UNAVAILABLE;
            case 503: return Why.BUSY;
            case 504: return Why.SLOW;
            case 413: return Why.TOO_BIG;
            default: return Why.FAILED;
        }
    }

    /**
     * Whether a failed GET .../preview shows the page's text with a note, or is left to the ordinary fetch (which words an offline phone, a busy host and a revoked pairing, and
     * serves a copy the phone still holds). A refusal from the host is the first; a connection that failed is the second.
     */
    static boolean fallsBackToText(IOException failed) {
        return failed instanceof AcpLink.Failure && !(failed instanceof AcpLink.NotController);
    }

    /** The name the picture of {@code name} (the page's tiles as one picture) is saved and shared under: {@code report.html} is {@code report.png}. */
    static String pictureName(String name) {
        return stem(name) + ".png";
    }

    /** The name of the page's text as a file: {@code report.html} is {@code report (text).txt}. */
    static String textName(String name) { return stem(name) + " (text).txt"; }

    private static String stem(String name) {
        String clean = AcpFileTypes.cleanName(name);
        int dot = clean.lastIndexOf('.');
        String stem = dot > 0 ? clean.substring(0, dot) : clean;
        return stem.isEmpty() ? "page" : stem;
    }
}
