package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;

/**
 * The tiles of a page the host drew, written as ONE long PNG for Save and Share (docs/ACP_CLIENT.md "HTML pages"). The picture is written a row at a time ({@link AcpPng}), reading one tile
 * at a time, so the memory it needs is one tile, whatever the page's height; the result is a copy of the cache like any other ({@link AcpOutputsCache}) and is made once per page. Off the main thread.
 */
final class AcpStitch {
    private AcpStitch() { }

    /** The one picture of {@code drawn} (the host's tiles, in order), under {@code name}. */
    static AcpOutputsCache.Copy copy(final Context context, final String backend, final String session, final AcpImageActivity.Page drawn, String name) throws IOException {
        AcpOutputsCache cache = AcpOutputsProvider.cache(context);
        StringBuilder shas = new StringBuilder("stitch");
        for (AcpHtml.Part tile : drawn.tiles) shas.append(':').append(tile.media);
        String key = "stitch:" + AcpImageActivity.digest(shas.toString());
        AcpOutputsCache.Copy known = cache.find(backend, session, key);
        if (known != null) return known;

        // The size comes from the host's own reply (the width, and each tile's height), so no tile has to be fetched and kept before the first row is written: each tile is fetched just before its
        // rows are read, while it is the newest copy of the cache (which its cap never drops), and cannot be evicted by a later tile's download.
        int width = drawn.width, total = 0;
        for (AcpHtml.Part tile : drawn.tiles) total += tile.height;
        if (drawn.tiles.isEmpty() || total <= 0) throw new IOException("the page has no picture");
        if (width <= 0) { // an older reply with no width: the first tile says it
            AcpOutputsCache.Copy first = AcpImageActivity.copyOf(context, backend, session, AcpImageActivity.Item.tile(drawn, drawn.tiles.get(0)));
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(first.file.getPath(), bounds);
            width = bounds.outWidth;
        }
        if (width <= 0) throw new IOException("the pictures of the page do not fit together");
        final int wide = width;
        AcpOutputsCache.Pending pending = cache.begin(backend, session, key, name, java.util.Objects.toString(AcpOutputsProvider.livePin(context), ""));
        boolean done = false;
        try {
            OutputStream out = new BufferedOutputStream(new FileOutputStream(pending.part), 64 * 1024);
            try {
                AcpPng.write(wide, total, new AcpPng.Rows() {
                    private int next;
                    private Bitmap current;
                    private int row;

                    @Override public void next(int[] argb) throws IOException {
                        while (current == null || row >= current.getHeight()) {
                            if (current != null) { current.recycle(); current = null; }
                            if (next >= drawn.tiles.size()) throw new IOException("the pictures of the page ended early");
                            AcpHtml.Part part = drawn.tiles.get(next++);
                            File source = AcpImageActivity.copyOf(context, backend, session, AcpImageActivity.Item.tile(drawn, part)).file;
                            current = BitmapFactory.decodeFile(source.getPath());
                            if (current == null) current = BitmapFactory.decodeFile(AcpImageActivity.copyOf(context, backend, session, AcpImageActivity.Item.tile(drawn, part)).file.getPath()); // dropped by another writer between the two steps: once more
                            row = 0;
                            if (current == null || current.getWidth() != wide || current.getHeight() != part.height) throw new IOException("a picture of the page could not be read");
                        }
                        current.getPixels(argb, 0, wide, 0, row++, wide, 1);
                        if (row >= current.getHeight()) { current.recycle(); current = null; }
                    }
                }, out);
            } finally {
                out.close();
            }
            AcpOutputsCache.Copy copy = cache.commit(pending);
            done = true;
            return copy;
        } finally {
            if (!done) cache.abort(pending);
        }
    }
}
