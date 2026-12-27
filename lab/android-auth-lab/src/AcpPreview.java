package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.List;
import java.util.Locale;

/**
 * An HTML page of a task's folder as a picture, made on the host for the phone (docs/ACP.md section 4, GET .../preview; docs/BROWSER.md "The phone's picture of a page"). This
 * class holds what the broker and the browser share and nothing that needs Android: the bounds, the page a render comes to, and the reasons it fails. The broker
 * ({@link AcpBroker}) checks the file with the same path-safe open as GET .../file ({@link AcpWorkFiles}) before anything is drawn; the drawing is {@link BrowserHost#preview},
 * which reaches exactly what pba-browser lets an agent's page reach (public https and the task's own folder; nothing on the device or its network).
 */
final class AcpPreview {
    private AcpPreview() { }

    /** The page file itself may be this large (an inline image makes a report grow); a bigger one is refused. */
    static final long MAX_PAGE_BYTES = 4L << 20;
    /**
     * The whole call, from the request to the last picture, in milliseconds, the wait for the browser included: the phone reads with a 30 s silence limit
     * ({@link PhoneLink#READ_MILLIS}), so the host answers (a page or a time-out) well inside it.
     */
    static final long MILLIS = 24_000;
    /** At most this many pictures, 1,500 px high each ({@link BrowserRules#TILE_OUT}): a page longer than 12,000 px ends with a line saying so. */
    static final int MAX_TILES = 8;
    /** The longest page drawn, in CSS pixels, so that the tiles of {@link #MAX_TILES} at twice the width cover it. */
    static final int MAX_PAGE_CSS = MAX_TILES * BrowserRules.TILE_OUT / 2;
    /** The text of the page in characters (the reply of the text is a file of the media folder, so this is not the 1 MiB reply limit; it bounds what the phone lays out). */
    static final int MAX_TEXT = 100_000;
    /** The pictures of pages being made at once on one host: one drawn, one waiting. */
    static final int CONCURRENT = 2;
    /** One picture, in bytes (the phone's own limit for a picture it fetches, {@link AcpImageActivity#MAX_FETCH}). */
    static final long MAX_TILE_BYTES = 12L << 20;

    /** Why a page could not be drawn. */
    enum Why {
        /** The browser has other calls queued: try again in a moment. */
        BUSY,
        /** {@link #MILLIS} ran out (a slow page, or the browser held by an agent's call). */
        TIMEOUT,
        /** No browser on this device (the engine is missing, or it was closed until the app restarts). */
        UNAVAILABLE,
        /** The page was refused or did not load, drew nothing, or the browser crashed on it: {@link Failed#getMessage} says it in a sentence. */
        FAILED,
        /** The page file is over {@link #MAX_PAGE_BYTES}. */
        TOO_LARGE,
        /** The phone that asked has gone (its Cancel closed the connection): nothing is drawn, or the draw stops at its next step. */
        CANCELLED
    }

    static final class Failed extends Exception {
        private static final long serialVersionUID = 1L;
        final Why why;

        Failed(Why why, String message) {
            super(message);
            this.why = why;
        }
    }

    /** What a render came to: the page's title, its pictures from the top (PNG bytes, {@link #width} px wide, {@link #heights} px high), its text, and whether it was cut short. */
    static final class Page {
        String title = "";
        int width;
        List<byte[]> tiles;
        int[] heights;
        String text = "";
        /** The page's text was cut at {@link #MAX_TEXT} characters. */
        boolean textCut;
        /** The page is longer than the pictures cover; the last picture ends with a line that says so. */
        boolean pageCut;
    }

    /**
     * The page and the files it may read, each held as one checked open from the check to the last byte (docs/BROWSER.md "The phone's picture of a page"). The page's bytes were read
     * from the one descriptor the check ran on (no link, no hidden name, a regular file of one link under the folder, the size cap on that same descriptor), so the page is not looked
     * up again by name; each file it asks for is opened the same way and streamed from its own checked descriptor, which closes when the reader closes the stream or, at the latest,
     * when {@link #close} runs at the end of the call. Nothing here is a path the renderer could resolve. {@link AcpPreviewFiles} makes one over a folder of the work folder.
     */
    static final class Source {
        /** The files of the page's folder: {@link #open} is refused (IOException) for anything the check refuses; {@link #close} ends the call. */
        interface Files {
            java.io.InputStream open(String name) throws IOException;

            void close();
        }

        private final String folderName, relative;
        private final byte[] page;
        private final Files files;

        Source(String folderName, String relative, byte[] page, Files files) {
            this.folderName = folderName;
            this.relative = relative;
            this.page = page;
            this.files = files;
        }

        /** The name of the folder the page was opened in (for a drawer's log; it is not a path to open anything by). */
        String folderName() { return folderName; }

        /** The page's path under the folder, as the phone asked for it. */
        String relative() { return relative; }

        /** The page's bytes as read from the checked descriptor: what the browser is given, whatever the path names by now. */
        byte[] page() { return page; }

        /** A file the page asks for, opened under the same checks (IOException: refused, the browser's 404), as a stream that closes its descriptor when closed. Refused once the call is over. */
        java.io.InputStream open(String name) throws IOException { return files.open(name); }

        /** The call is over: nothing more opens, and every file still open is closed. */
        void close() { files.close(); }
    }

    /** Draws a page of a task's folder. The app's is {@link BrowserHost#preview}; the workstation's test server has a fake. */
    interface Previewer {
        /**
         * {@code source} is the page the broker opened safely and the files it may read ({@link Source}); {@code deadlineNanos} is a {@link System#nanoTime} value the call must
         * end by (Failed TIMEOUT); {@code phoneGone} says the phone has dropped the request (Failed CANCELLED: a draw that has not started never starts, one under way stops at its next
         * step). The caller closes {@code source} when this returns or throws.
         */
        Page render(String sessionId, Source source, long deadlineNanos, java.util.function.BooleanSupplier phoneGone) throws Failed;
    }

    /** True for a path whose extension is something the browser draws for the phone: a page (.html, .htm) or an SVG picture (.svg). The type table of {@link BrowserRules#mimeType} knows no other page type; an .xhtml file stays a text file. */
    static boolean isPage(String relative) {
        String name = relative.toLowerCase(Locale.ROOT);
        return name.endsWith(".html") || name.endsWith(".htm") || isSvg(relative);
    }

    /**
     * True for an SVG picture. The browser never loads one as a page, so that none of its scripts can run: the host draws it as an image inside a page of its own making
     * ({@link BrowserHost}, docs/BROWSER.md "The phone's picture of a page"), and an image has no scripts and loads nothing.
     */
    static boolean isSvg(String relative) { return relative.toLowerCase(Locale.ROOT).endsWith(".svg"); }
}
