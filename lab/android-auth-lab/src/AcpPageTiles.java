package com.vokativ.phoneagent.authlab;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.View;

import java.io.IOException;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The pictures of a page the host drew, shown as ONE picture that scrolls (docs/ACP_CLIENT.md "HTML pages"): the tiles one under the other in the host's order, at the width of the
 * view. Only the tiles on the view, and the ones next to them, are decoded; at most {@link #resident} are held at a time and the rest are dropped and decoded again when they come back, so a
 * page of eight tiles never costs more memory than three or six of them (the phone's own {@code isLowRamDevice} asks for the smaller number and no look-ahead). A tile that is not
 * ready is drawn as a plain light block. Main thread for everything but {@link Loader#load}, which runs on this class's one worker thread.
 */
final class AcpPageTiles implements AcpZoomView.Content {
    /** Gets one tile as a bitmap, off the main thread (fetching it first if the phone does not hold it yet); IOException for a tile that cannot be had or decoded. */
    interface Loader {
        Bitmap load(int index) throws IOException;
    }

    /** Called on the main thread, once, when a tile could not be had. */
    interface Failed {
        void tile(int index);
    }

    private final int width, total;
    private final int[] top, height;
    private final Loader loader;
    private final Failed failed;
    private final boolean lowRam;
    private final int resident;
    private final Map<Integer, Bitmap> held = new LinkedHashMap<>(8, 0.75f, true);
    private final Set<Integer> loading = new HashSet<>(), broken = new HashSet<>();
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Paint blank = new Paint();
    private final RectF place = new RectF();
    private volatile Set<Integer> wanted = new HashSet<>();
    private boolean closed, told;

    AcpPageTiles(int width, List<AcpHtml.Part> tiles, boolean lowRam, Loader loader, Failed failed) {
        this.width = width;
        this.loader = loader;
        this.failed = failed;
        this.lowRam = lowRam;
        this.resident = lowRam ? 3 : 6;
        top = new int[tiles.size()];
        height = new int[tiles.size()];
        int y = 0;
        for (int i = 0; i < tiles.size(); i++) {
            top[i] = y;
            height[i] = tiles.get(i).height;
            y += height[i];
        }
        total = y;
        blank.setColor(0xFFEFEDE6);
    }

    @Override public int width() { return width; }

    @Override public int height() { return total; }

    @Override public boolean fitWidth() { return true; }

    @Override public void draw(Canvas canvas, RectF visible, Paint paint, View owner) {
        Set<Integer> now = new HashSet<>();
        int first = -1, last = -1;
        for (int i = 0; i < top.length; i++) {
            if (top[i] + height[i] <= visible.top || top[i] >= visible.bottom) continue;
            if (first < 0) first = i;
            last = i;
        }
        for (int i = first; i >= 0 && i <= last; i++) {
            now.add(i);
            place.set(0, top[i], width, top[i] + height[i]);
            Bitmap bitmap = held.get(i);
            if (bitmap != null) canvas.drawBitmap(bitmap, null, place, paint);
            else canvas.drawRect(place, blank);
        }
        Set<Integer> ask = new HashSet<>(now);
        if (!lowRam && first >= 0) { // look-ahead: the tile under the view and the one above it
            if (last + 1 < top.length) ask.add(last + 1);
            if (first > 0) ask.add(first - 1);
        }
        wanted = ask;
        for (int i : ask) if (!held.containsKey(i)) request(i, owner);
    }

    private void request(final int index, final View owner) {
        if (closed || loading.contains(index) || broken.contains(index)) return;
        loading.add(index);
        try {
            worker.execute(new Runnable() { @Override public void run() {
                Bitmap bitmap = null;
                boolean gone = false;
                if (wanted.contains(index)) { // scrolled away while it waited: nothing is decoded for it
                    try { bitmap = loader.load(index); } catch (IOException | RuntimeException | OutOfMemoryError unavailable) { bitmap = null; }
                    gone = bitmap == null;
                }
                final Bitmap got = bitmap;
                final boolean lost = gone;
                owner.post(new Runnable() { @Override public void run() {
                    loading.remove(index);
                    if (closed) { if (got != null) got.recycle(); return; }
                    if (got != null) {
                        held.put(index, got);
                        evict(owner);
                    } else if (lost) {
                        broken.add(index);
                        if (!told) { told = true; failed.tile(index); }
                    }
                    owner.invalidate();
                } });
            } });
        } catch (java.util.concurrent.RejectedExecutionException ended) {
            loading.remove(index);
        }
    }

    /** Drops the tiles over the limit that are not wanted now, the longest unused first; they are recycled after the frame that may still hold them. */
    private void evict(View owner) {
        Set<Integer> keep = wanted;
        Iterator<Map.Entry<Integer, Bitmap>> each = held.entrySet().iterator();
        while (held.size() > resident && each.hasNext()) {
            Map.Entry<Integer, Bitmap> eldest = each.next();
            if (keep.contains(eldest.getKey())) continue;
            final Bitmap drop = eldest.getValue();
            each.remove();
            owner.post(new Runnable() { @Override public void run() { drop.recycle(); } });
        }
    }

    /** The screen is going: nothing more is decoded and every held tile is let go. */
    void close() {
        closed = true;
        worker.shutdownNow();
        for (Bitmap bitmap : held.values()) bitmap.recycle();
        held.clear();
    }
}
