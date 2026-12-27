package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;

import java.io.File;
import java.io.IOException;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;

/**
 * The preview thumbnails of the Files screen's Pictures grid (docs/PHONE_CLIENT.md "The Files screen"). Two worker threads read each picture from this app's
 * download cache (or fetch it once, {@link AcpOpen#fetchToCache}), decode it at the cell's size (a power-of-two sample, RGB_565) and hand the bitmap to the screen
 * on the main thread; {@link LruCache} holds at most {@link #CACHE_BYTES} of them, so nothing else stays in memory. A file is {@link #wanted} only when it can be
 * decoded here: a PNG, JPEG, GIF, WebP or BMP of at most {@link #MAX_SOURCE} that may not hold a secret; an SVG, a big file, a secret and anything that failed once
 * keep the screen's file-type tile. One instance per screen; {@link #close} when the screen goes.
 */
final class AcpThumbs {
    /** Receives the bitmap on the main thread, or null when this picture cannot be previewed. */
    interface Done { void done(Bitmap bitmap); }

    /** The biggest file read for a preview. */
    static final long MAX_SOURCE = 8L << 20;
    static final int CACHE_BYTES = 6 << 20;
    private static final int THREADS = 2;

    private final Context context;
    private final String backend, id;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService pool = Executors.newFixedThreadPool(THREADS);
    private final Set<String> failed = Collections.synchronizedSet(new HashSet<String>());
    private final LruCache<String, Bitmap> cache = new LruCache<String, Bitmap>(CACHE_BYTES) {
        @Override protected int sizeOf(String key, Bitmap bitmap) { return bitmap.getByteCount(); }
    };
    private volatile boolean closed;
    private volatile int generation;

    AcpThumbs(Context context, String backend, String id) {
        this.context = context;
        this.backend = backend;
        this.id = id;
    }

    /** Whether this file gets a decoded preview; false: the screen draws the file-type tile. */
    boolean wanted(AcpFolders.Item item) {
        if (!live()) { cache.evictAll(); return false; } // the pairing ended: every kept preview goes with it
        return AcpFileTypes.kind(item.name) == AcpFileTypes.PICTURE && !item.secret && item.size > 0 && item.size <= MAX_SOURCE && !failed.contains(sourceKey(item));
    }

    /** The phone's pairing is live now (in memory, no disk): a preview of a copy fetched under a pairing that has since ended is neither kept nor shown, warm or not. */
    private boolean live() { return AcpOutputsProvider.livePin(context) != null; }

    /** A screen redraw: previews still waiting in the queue are dropped (the screen asks for what it still shows). */
    void cancelQueued() { generation++; }

    /** Stops the workers; no callback runs after this. */
    void close() {
        closed = true;
        pool.shutdownNow();
        cache.evictAll();
    }

    /**
     * The preview of {@code item}, at least {@code edgePx} on its shorter side when the picture is that big: {@code done} runs at once (main thread) for one in the memory cache,
     * else later on the main thread with the bitmap, or null when the picture cannot be decoded or fetched, or when {@code stillWanted} said no when its turn came (the square was
     * scrolled far away while the request waited: nothing is fetched or decoded for it, and nothing is marked as failed).
     */
    void load(final AcpFolders.Item item, final int edgePx, final java.util.function.BooleanSupplier stillWanted, final Done done) {
        final String pin = AcpOutputsProvider.livePin(context);
        if (pin == null) { cache.evictAll(); main.post(new Runnable() { @Override public void run() { if (!closed) done.done(null); } }); return; } // no live pairing: nothing is kept or shown (wanted() is false too, so the screen draws the type tile)
        final String key = pin + "\n" + sourceKey(item) + "\n" + edgePx; // a bitmap belongs to the pairing it was read under
        Bitmap hit = cache.get(key);
        if (hit != null) { done.done(hit); return; }
        final int queued = generation;
        try {
            pool.execute(new Runnable() { @Override public void run() {
                if (closed) return;
                if (queued != generation) { main.post(new Runnable() { @Override public void run() { if (!closed) done.done(null); } }); return; } // dropped by a redraw or a stop: the screen is told, so it may ask again
                if (!stillWanted.getAsBoolean()) {
                    main.post(new Runnable() { @Override public void run() { if (!closed) done.done(null); } });
                    return;
                }
                Bitmap bitmap = null;
                try {
                    bitmap = decode(item, edgePx);
                } catch (IOException | RuntimeException unreadable) {
                    bitmap = null;
                } catch (OutOfMemoryError tooBig) {
                    cache.evictAll();
                    bitmap = null;
                }
                if (closed) return;
                if (bitmap == null) { failed.add(sourceKey(item)); trace("no preview for " + item.path); } else { cache.put(key, bitmap); trace("preview made for " + item.path); } // the log line is read by the emulator scenario
                final Bitmap result = bitmap;
                main.post(new Runnable() { @Override public void run() { if (!closed) done.done(pin.equals(AcpOutputsProvider.livePin(context)) ? result : null); } }); // a pairing that ended or changed while it was read: nothing is shown
            } });
        } catch (RejectedExecutionException closedMeanwhile) {
            // the screen is gone
        }
    }

    private String sourceKey(AcpFolders.Item item) { return backend + "\n" + id + "\n" + item.path + "\n" + item.size; }

    private Bitmap decode(AcpFolders.Item item, int edgePx) throws IOException {
        if (!AcpOutputsProvider.pairedNow(context)) throw new IOException("this phone is no longer paired"); // no preview of a copy of an old or revoked pairing
        // A copy the user already holds of this very file (same size) is read as it is and never touched. Otherwise the source is fetched under "thumb:" (never "file:"), so Save, Share and
        // Files' offline fallback cannot see it, it is deleted as soon as the preview is made (or fails), and it never stays in the cache to push the user's own copies out of its cap.
        AcpOutputsCache.Copy own = AcpOutputsProvider.cache(context).find(backend, id, "file:" + item.path);
        AcpOutputsCache.Copy copy = own != null && own.size() == item.size ? own : null;
        boolean mine = copy == null;
        if (mine) copy = AcpOpen.fetchToCache(context, backend, id, item.path, AcpFileTypes.cleanName(item.name), false, new AcpTransfer(false, MAX_SOURCE), null, "thumb:"); // a reply that declares more than the budget, or nothing, is refused before its body is read: nothing is written
        try {
            return decodeFile(copy.file, edgePx);
        } finally {
            if (mine) AcpOutputsCache.deleteTree(copy.file.getParentFile());
        }
    }

    private static Bitmap decodeFile(File file, int edgePx) {
        if (file.length() > MAX_SOURCE) return null;
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(file.getPath(), bounds);
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null;
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = sampleSize(bounds.outWidth, bounds.outHeight, edgePx);
        options.inPreferredConfig = Bitmap.Config.RGB_565;
        Bitmap whole = BitmapFactory.decodeFile(file.getPath(), options);
        if (whole == null) return null;
        int side = Math.min(whole.getWidth(), whole.getHeight()); // what the square shows (centre-cropped): a very wide picture does not keep its whole width in memory
        Bitmap square = whole.getWidth() == whole.getHeight() ? whole : Bitmap.createBitmap(whole, (whole.getWidth() - side) / 2, (whole.getHeight() - side) / 2, side, side);
        if (square != whole) whole.recycle();
        if (side <= edgePx) return square;
        Bitmap cell = Bitmap.createScaledBitmap(square, edgePx, edgePx, true); // what is kept is the size of its square, never up to twice that
        if (cell != square) square.recycle();
        return cell;
    }

    /** Test builds only (the lab APK is debuggable): the lines the emulator scenario reads. A release build logs no path of the agent's folder. */
    private void trace(String line) {
        if ((context.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) android.util.Log.i("PbaThumbs", line);
    }

    /**
     * The biggest power of two that keeps the shorter side of the decoded picture at {@code edgePx} or more, and then (never less than that) raised until the whole decoded picture is at most
     * {@link #MAX_DECODE_FACTOR} squares of the cell: a very long narrow picture (300 x 100,000 px, small as a file) is decoded at a fraction of its length, not whole.
     */
    static int sampleSize(int width, int height, int edgePx) {
        int shorter = Math.min(width, height);
        int sample = 1;
        while (shorter / (sample * 2) >= edgePx) sample *= 2;
        long budget = (long) MAX_DECODE_FACTOR * edgePx * edgePx;
        while ((long) (width / sample) * (height / sample) > budget && sample < 1024) sample *= 2;
        return sample;
    }

    /** The decoded picture may hold at most this many cells' worth of pixels before the centre square is cut from it. */
    static final int MAX_DECODE_FACTOR = 8;
}
