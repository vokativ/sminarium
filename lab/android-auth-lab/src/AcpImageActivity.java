package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.os.Bundle;
import android.util.Base64;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.IOException;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * A picture full screen (docs/ACP_CLIENT.md "Opening what the agent made"): pinch to zoom, drag to pan, double-tap for 2x and back, swipe sideways (at
 * the fitted size) or the two arrow buttons for the previous and next picture of the conversation, and a bottom bar with Save and Share ({@code Save as}
 * too). Back returns to the conversation where it was. No AndroidX: {@link AcpZoomView}, a {@link View} with a {@link android.graphics.Matrix}.
 *
 * Pictures come three ways: the data an agent sent in its message (decoded from memory; nothing is written to disk unless the user saves or shares),
 * a picture the host stored because it was large ({@code pba-media:<sha256>}, fetched when shown, at most 12 MiB), and a copy already in the cache (a
 * picture file of the work folder). Decoding is at most 2,048 px on the long edge with {@code inSampleSize}; a picture that cannot be decoded says so
 * with its size, never a blank frame.
 *
 * <p>A page or an SVG picture drawn on the device ({@link AcpPage}) is one long picture of the host's tiles ({@link AcpPageTiles}), fitted to the width and scrolled down, with no
 * parts and no arrows; Save and Share give it as one PNG ({@link AcpStitch}), and an SVG offers its original file as well.
 */
public final class AcpImageActivity extends Activity {
    static final String EXTRA_BACKEND = "backend", EXTRA_SESSION = "session", EXTRA_TOKEN = "token", EXTRA_SECRET = "secret", EXTRA_START = "start";
    /** The most bytes of a stored picture the phone fetches to show (docs/ACP_CLIENT.md). */
    static final long MAX_FETCH = 12L << 20;
    static final int MAX_EDGE = 2048, SAVE_AS = 77;
    /**
     * The saved-state key of the cache copy a Save as is waiting for: the token of the copy made when the picker was opened. A copy is a stable reference (a conversation's picture is
     * not in any Intent and the gallery lives only in this process), so a viewer recreated after the process was killed still knows what the chosen document is for.
     */
    private static final String STATE_SAVE_AS = "save_as";

    /**
     * One picture: inline data, or a stored picture by its sha256, or a cache copy by its token; or one of a page drawn on the device: a tile of it (a stored picture of the host), the whole page
     * as one PNG ({@code stitch}), or the page's own file in the work folder ({@code path}: the original SVG).
     */
    static final class Item {
        final String name, mime, data, sha, token, path;
        final long bytes;
        final Page stitch;

        Item(String name, String mime, String data, String sha, String token, long bytes) { this(name, mime, data, sha, token, bytes, "", null); }

        private Item(String name, String mime, String data, String sha, String token, long bytes, String path, Page stitch) {
            this.name = name; this.mime = mime; this.data = data; this.sha = sha; this.token = token; this.bytes = bytes; this.path = path; this.stitch = stitch;
        }

        /** An agent's or user's picture of the conversation, numbered {@code number} for its name. */
        static Item of(AcpTimeline.Image image, int number) {
            String extension = extensionOf(image.mime);
            if (!image.data.isEmpty()) return new Item("picture-" + number + "." + extension, image.mime, image.data, "", "", 0);
            String uri = image.uri;
            String sha = uri.startsWith(AcpOutputImages.PREFIX) ? uri.substring(AcpOutputImages.PREFIX.length()) : "";
            return new Item("picture-" + (sha.length() >= 8 ? sha.substring(0, 8) : String.valueOf(number)) + "." + extension, image.mime, "", sha, "", image.bytes);
        }

        /** One tile of a page the host drew: a stored picture of the session's media folder. */
        static Item tile(Page drawn, AcpHtml.Part tile) { return new Item(AcpHtml.pictureName(drawn.name), "image/png", "", tile.media, "", tile.bytes); }

        /** The whole page as one PNG, made on the phone from its tiles ({@link AcpStitch}). */
        static Item stitched(Page drawn) { return new Item(AcpHtml.pictureName(drawn.name), "image/png", "", "", "", 0, "", drawn); }

        /** The page's own file of the work folder (an SVG's original). */
        static Item original(Page drawn) { return new Item(AcpFileTypes.cleanName(drawn.relPath), AcpFileTypes.mime(drawn.relPath), "", drawn.sourceSha, "", drawn.size, drawn.relPath, null); }

        /** True when the picture's data came in the message itself. */
        boolean inline() { return !data.isEmpty(); }
    }

    static String extensionOf(String mime) {
        String type = mime == null ? "" : mime.toLowerCase(Locale.ROOT);
        return type.equals("image/jpeg") ? "jpg" : type.equals("image/gif") ? "gif" : type.equals("image/webp") ? "webp" : type.equals("image/bmp") ? "bmp" : "png";
    }

    /** The pictures of the conversation, set by the screen that starts this one (a copy of the picture's data would not fit in an intent). */
    private static List<Item> gallery;
    private static String galleryBackend = "", gallerySession = "";
    /** The page a viewer is the picture of, when it is one ({@link AcpPage}): set with {@link #showPage}, so the viewer offers the page's text and the phone's browser under the picture. */
    private static Page page;

    /**
     * An HTML page or an SVG picture drawn on the device: its file (for the browser, the original and the fallback), its size as listed, whether the host marked it as holding a secret, the
     * host's pictures of it from the top with their width, and the page's text if it has any (and whether the host cut it).
     */
    static final class Page {
        final String relPath, name;
        final long size;
        final boolean secret;
        final AcpHtml.Part text;
        final boolean textCut;
        final List<AcpHtml.Part> tiles;
        final int width;

        /** {@code sourceSha}: the sha-256 of the bytes the host drew an SVG from ("" for a page or an older host). {@code secret} already holds the host's own hint for those bytes. */
        final String sourceSha;

        Page(String relPath, String name, long size, boolean secret, AcpHtml.Part text, boolean textCut, List<AcpHtml.Part> tiles, int width, String sourceSha) {
            this.relPath = relPath; this.name = name; this.size = size; this.secret = secret; this.text = text; this.textCut = textCut; this.tiles = tiles; this.width = width; this.sourceSha = sourceSha;
        }

        boolean svg() { return AcpPreview.isSvg(relPath); }
    }

    /** Opens the viewer on {@code items[index]}; the others are one swipe away. */
    static void show(Activity from, String backend, String session, List<Item> items, int index) {
        synchronized (AcpImageActivity.class) {
            gallery = new ArrayList<>(items);
            page = null;
            galleryBackend = backend;
            gallerySession = session;
        }
        from.startActivity(new Intent(from, AcpImageActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_SESSION, session).putExtra(EXTRA_START, index));
    }

    /** Opens the viewer on one picture that is already a cache copy (a picture file of the work folder). */
    static void showCopy(Activity from, String backend, String session, AcpOutputsCache.Copy copy, boolean secretHint) {
        synchronized (AcpImageActivity.class) { gallery = null; page = null; }
        from.startActivity(new Intent(from, AcpImageActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_SESSION, session).putExtra(EXTRA_TOKEN, copy.token).putExtra(EXTRA_SECRET, secretHint));
    }

    /** Opens the viewer on a page or an SVG picture drawn on the device: its tiles as one picture, from the top. */
    static void showPage(Activity from, String backend, String session, Page drawn) {
        synchronized (AcpImageActivity.class) {
            gallery = null;
            page = drawn;
            galleryBackend = backend;
            gallerySession = session;
        }
        from.startActivity(new Intent(from, AcpImageActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_SESSION, session).putExtra(EXTRA_SECRET, drawn.secret));
    }

    private String backend, session;
    private final List<Item> items = new ArrayList<>();
    private boolean secret;
    private Page drawn;
    private int index, generation;
    private AcpZoomView zoom;
    private AcpPageTiles tiles;
    private boolean tileFailed;
    private TextView status, counter;
    private Button previous, next;
    private String pendingToken; // the copy a Save as in the picker is for

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (saved != null) pendingToken = saved.getString(STATE_SAVE_AS); // first of all: the picker's result may be what this screen was recreated for, whatever happens to its pictures
        Intent intent = getIntent();
        backend = intent.getStringExtra(EXTRA_BACKEND);
        session = intent.getStringExtra(EXTRA_SESSION);
        secret = intent.getBooleanExtra(EXTRA_SECRET, false);
        String token = intent.getStringExtra(EXTRA_TOKEN);
        if (token != null) {
            AcpOutputsCache.Copy copy = AcpOutputsProvider.cache(this).open(token);
            if (copy == null) { endOrWait(); return; }
            items.add(new Item(copy.name, AcpFileTypes.mime(copy.name), "", "", copy.token, copy.size()));
        } else {
            synchronized (AcpImageActivity.class) { if (gallery != null) items.addAll(gallery); drawn = page; }
            if (backend == null) backend = galleryBackend;
            if (session == null) session = gallerySession;
        }
        if (items.isEmpty() && drawn == null) { endOrWait(); return; } // the process was recreated and the pictures with it
        index = Math.max(0, Math.min(items.size() - 1, intent.getIntExtra(EXTRA_START, 0)));
        if (saved != null) index = Math.max(0, Math.min(items.size() - 1, saved.getInt(EXTRA_START, index)));

        LinearLayout root = Ui.column(this);
        LinearLayout top = Ui.row(this);
        top.setGravity(android.view.Gravity.CENTER_VERTICAL);
        previous = Ui.button(this, Ui.Kind.TEXT_ONLY, "\u2039", new View.OnClickListener() { @Override public void onClick(View view) { go(-1); } });
        previous.setContentDescription(AcpWording.OPEN_PREVIOUS);
        next = Ui.button(this, Ui.Kind.TEXT_ONLY, "\u203a", new View.OnClickListener() { @Override public void onClick(View view) { go(1); } });
        next.setContentDescription(AcpWording.OPEN_NEXT);
        counter = Ui.text(this, "", 15, Ui.TEXT, true);
        counter.setGravity(android.view.Gravity.CENTER);
        top.addView(previous, new LinearLayout.LayoutParams(Ui.dp(this, Ui.TARGET), Ui.dp(this, Ui.TARGET)));
        top.addView(counter, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        top.addView(next, new LinearLayout.LayoutParams(Ui.dp(this, Ui.TARGET), Ui.dp(this, Ui.TARGET)));
        top.setVisibility(drawn == null && items.size() > 1 ? View.VISIBLE : View.GONE);
        root.addView(top);

        FrameLayout stage = new FrameLayout(this);
        zoom = new AcpZoomView(this);
        if (drawn == null) zoom.swipe = new AcpZoomView.Swipe() { @Override public void swiped(boolean forward) { go(forward ? 1 : -1); } };
        stage.addView(zoom, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        status = Ui.text(this, "", 16, Ui.MUTED, false);
        status.setGravity(android.view.Gravity.CENTER);
        int pad = Ui.dp(this, 24);
        status.setPadding(pad, pad, pad, pad);
        stage.addView(status, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, android.view.Gravity.CENTER));
        root.addView(stage, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));

        LinearLayout bar = Ui.row(this);
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SAVE, new View.OnClickListener() { @Override public void onClick(View view) { save(); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SHARE, new View.OnClickListener() { @Override public void onClick(View view) { share(); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_SAVE_AS, new View.OnClickListener() { @Override public void onClick(View view) { saveAs(); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        if (drawn != null && !drawn.svg()) { // under the picture, in the order the owner chose: the page's text, then, last and behind a question, the phone's own browser
            LinearLayout more = Ui.row(this);
            more.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_PAGE_TEXT, new View.OnClickListener() { @Override public void onClick(View view) { AcpPage.showText(AcpImageActivity.this, backend, session, drawn); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            more.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_BROWSER, new View.OnClickListener() { @Override public void onClick(View view) { AcpOpen.browser(AcpImageActivity.this, backend, session, drawn.relPath, drawn.size, drawn.secret); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            root.addView(more);
        }
        root.addView(bar);
        Ui.fitSystemBars(root);
        setContentView(root);
        load();
    }

    /** No picture to show: back to the conversation, unless a Save as is waiting for the picker's document (then this screen stays, blank, until the result has been dealt with). */
    private void endOrWait() {
        if (pendingToken == null) finish(); else setContentView(new View(this));
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt(EXTRA_START, index);
        if (pendingToken != null) out.putString(STATE_SAVE_AS, pendingToken); // the picker may be open while the system recreates this screen or kills the process
    }

    @Override protected void onDestroy() {
        generation++;
        if (tiles != null) tiles.close();
        if (isFinishing()) synchronized (AcpImageActivity.class) { gallery = null; page = null; }
        super.onDestroy();
    }

    private void go(int step) {
        int to = index + step;
        if (to < 0 || to >= items.size()) return;
        index = to;
        load();
    }

    /** One long picture of the host's tiles ({@link AcpPageTiles}): the ones on the view are fetched and decoded as they are needed, never all at once. */
    private void loadPage() {
        final String device = AcpApp.deviceName(this);
        final Context context = this;
        final boolean lowRam = ((ActivityManager) getSystemService(ACTIVITY_SERVICE)).isLowRamDevice();
        zoom.setContentDescription(AcpWording.pagePicture(drawn.name));
        status.setText(AcpWording.imageLoading(device));
        status.setVisibility(View.VISIBLE);
        tiles = new AcpPageTiles(drawn.width > 0 ? drawn.width : 780, drawn.tiles, lowRam, new AcpPageTiles.Loader() {
            @Override public Bitmap load(int tile) throws IOException {
                AcpOutputsCache.Copy copy = copyOf(context, backend, session, Item.tile(drawn, drawn.tiles.get(tile)));
                Bitmap bitmap = decodeFile(copy.file, lowRam ? Bitmap.Config.RGB_565 : Bitmap.Config.ARGB_8888);
                if (bitmap == null) throw new IOException("a picture of the page could not be read");
                AcpOpen.main(new Runnable() { @Override public void run() { if (!tileFailed) status.setVisibility(View.GONE); } }); // the loading line goes with the first tile, but never hides the line of a tile that failed
                return bitmap;
            }
        }, new AcpPageTiles.Failed() {
            @Override public void tile(int tile) {
                tileFailed = true; // a part of the page is missing: the line stays on screen, however many other tiles come
                status.setText(AcpWording.imageLoadFailed(device));
                status.setVisibility(View.VISIBLE);
            }
        });
        zoom.setContent(tiles);
    }

    private void load() {
        if (drawn != null) { loadPage(); return; }
        final int mine = ++generation;
        final Item item = items.get(index);
        counter.setText(AcpWording.openPicture(index + 1, items.size()));
        previous.setEnabled(index > 0);
        next.setEnabled(index < items.size() - 1);
        zoom.setBitmap(null);
        zoom.setContentDescription(AcpWording.AGENT_IMAGE);
        final String device = AcpApp.deviceName(this);
        if (!item.inline() && item.token.isEmpty() && item.bytes > MAX_FETCH) { status.setText(AcpWording.openPictureSize(item.bytes, device)); status.setVisibility(View.VISIBLE); return; }
        status.setText(item.inline() || !item.token.isEmpty() ? "" : AcpWording.imageLoading(device));
        status.setVisibility(item.inline() || !item.token.isEmpty() ? View.GONE : View.VISIBLE);
        final Context context = this;
        AcpOpen.background(new Runnable() { @Override public void run() {
            Bitmap bitmap = null;
            String problem = null;
            try {
                if (item.inline()) bitmap = decode(Base64.decode(item.data, Base64.DEFAULT));
                else {
                    AcpOutputsCache.Copy copy = copyOf(context, backend, session, item);
                    bitmap = decodeFile(copy.file);
                }
            } catch (IOException failed) {
                problem = AcpWording.imageLoadFailed(device);
            } catch (IllegalArgumentException | OutOfMemoryError broken) {
                bitmap = null;
            }
            final Bitmap shown = bitmap;
            final String told = problem != null ? problem : bitmap == null ? AcpWording.IMAGE_NOT_SHOWN + (item.bytes > 0 ? " (" + AcpWording.size(item.bytes) + ")" : "") : "";
            AcpOpen.main(new Runnable() { @Override public void run() {
                if (mine != generation || isDestroyed()) return;
                zoom.setBitmap(shown);
                status.setText(told);
                status.setVisibility(told.isEmpty() ? View.GONE : View.VISIBLE);
            } });
        } });
    }

    // --- decoding ------------------------------------------------------------------------------------------------------------------------

    static Bitmap decode(byte[] data) {
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(data, 0, data.length, bounds);
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null;
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = AcpImages.sampleSize(bounds.outWidth, bounds.outHeight, MAX_EDGE);
        return fitted(BitmapFactory.decodeByteArray(data, 0, data.length, options));
    }

    static Bitmap decodeFile(File file) { return decodeFile(file, Bitmap.Config.ARGB_8888); }

    /** As {@link #decodeFile(File)}, with the colour depth to decode at: a phone that says it is low on memory takes 16 bits for a page's tiles, half the memory. */
    static Bitmap decodeFile(File file, Bitmap.Config config) {
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(file.getPath(), bounds);
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null;
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = AcpImages.sampleSize(bounds.outWidth, bounds.outHeight, MAX_EDGE);
        options.inPreferredConfig = config;
        return fitted(BitmapFactory.decodeFile(file.getPath(), options));
    }

    /** The bitmap scaled down so its long edge is at most 2,048 px (the sample size alone leaves it between 2,048 and 4,096). */
    private static Bitmap fitted(Bitmap bitmap) {
        if (bitmap == null) return null;
        int[] size = AcpImages.fit(bitmap.getWidth(), bitmap.getHeight(), MAX_EDGE);
        if (size[0] == bitmap.getWidth() && size[1] == bitmap.getHeight()) return bitmap;
        Bitmap scaled = Bitmap.createScaledBitmap(bitmap, size[0], size[1], true);
        if (scaled != bitmap) bitmap.recycle();
        return scaled;
    }

    // --- Save and Share ------------------------------------------------------------------------------------------------------------------

    /** The picture as a cache copy: the one it already is, the one fetched before, or a new one (from its data, or fetched from the device). Off the main thread. */
    static AcpOutputsCache.Copy copyOf(Context context, String backend, String session, Item item) throws IOException {
        AcpOutputsCache cache = AcpOutputsProvider.cache(context);
        // no copy of the agent's files is saved or shared after a revocation. A pairing restored after the process died is asked once before it is judged (off the main thread, like the rest
        // of this method): it is denied without purging anything until then, so a Save as waiting for its picker does not lose its source to a load that got here first.
        if (!AcpOutputsProvider.pairedNow(context) && (AcpOutputsProvider.revalidate(context) != PhoneLink.Revalidation.LIVE || !AcpOutputsProvider.pairedNow(context))) throw new IOException("this phone is no longer paired");
        if (!item.token.isEmpty()) {
            AcpOutputsCache.Copy copy = cache.open(item.token);
            if (copy == null) throw new IOException("the copy has expired");
            return copy;
        }
        if (item.inline()) {
            String key = "image:" + digest(item.data);
            AcpOutputsCache.Copy known = cache.find(backend, session, key);
            if (known != null) return known;
            AcpOutputsCache.Pending pending = cache.begin(backend, session, key, item.name, java.util.Objects.toString(AcpOutputsProvider.livePin(context), ""));
            boolean done = false;
            try {
                java.nio.file.Files.write(pending.part.toPath(), Base64.decode(item.data, Base64.DEFAULT));
                AcpOutputsCache.Copy copy = cache.commit(pending);
                done = true;
                return copy;
            } catch (IllegalArgumentException damaged) {
                throw new IOException("the picture is damaged");
            } finally {
                if (!done) cache.abort(pending);
            }
        }
        if (item.stitch != null) return AcpStitch.copy(context, backend, session, item.stitch, item.name);
        if (!item.path.isEmpty()) {
            // The page's own file (an SVG's original): fetched now, never taken from an earlier copy by its name and size (an agent can write other bytes of the same length under the name), and
            // dropped, while it is still staged, unless it is the very file the host drew: the sha-256 the host sent for those bytes ({@link AcpHtml.Drawing#sourceSha}) must be the download's.
            // What is saved or shared is what was drawn, never a file put under the same name since. ({@link #choose} offers the original only when the host sent that hash.)
            if (item.sha.isEmpty()) throw new IOException("the original cannot be checked against what was drawn");
            return AcpOpen.fetchToCache(context, backend, session, item.path, item.name, false, new AcpTransfer(false, AcpPreview.MAX_PAGE_BYTES), item.sha);
        }
        AcpOutputsCache.Copy known = cache.find(backend, session, "media:" + item.sha);
        if (known != null) return known;
        return AcpOpen.fetchToCache(context, backend, session, item.sha, item.name, true, null);
    }

    static String digest(String text) {
        try {
            byte[] hash = MessageDigest.getInstance("SHA-256").digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder out = new StringBuilder();
            for (byte b : hash) out.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
            return out.toString();
        } catch (java.security.NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** The sha-256 of a file in lower-case hex, read in blocks. */
    static String fileSha256(File file) throws IOException {
        try (java.io.InputStream in = new java.io.FileInputStream(file)) {
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            byte[] block = new byte[64 * 1024];
            for (int n; (n = in.read(block)) > 0; ) hash.update(block, 0, n);
            StringBuilder out = new StringBuilder();
            for (byte b : hash.digest()) out.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
            return out.toString();
        } catch (java.security.NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private interface WithCopy { void run(AcpOutputsCache.Copy copy); }

    /** Gets the copy off the main thread, then runs {@code then} on it (or says it failed). */
    private void withCopy(final Item item, final WithCopy then) {
        final Activity activity = this;
        AcpOpen.background(new Runnable() { @Override public void run() {
            AcpOutputsCache.Copy copy = null;
            try { copy = AcpOutputsProvider.cache(activity).named(copyOf(activity, backend, session, item), item.name); } catch (IOException | RuntimeException failed) { copy = null; } // saved and shared under this picture's name, not the one of whichever page fetched the same picture first
            final AcpOutputsCache.Copy got = copy;
            AcpOpen.main(new Runnable() { @Override public void run() {
                if (isDestroyed()) return;
                if (got == null) Toast.makeText(activity, AcpWording.imageLoadFailed(AcpApp.deviceName(activity)), Toast.LENGTH_LONG).show();
                else then.run(got);
            } });
        } });
    }

    private interface WithItem { void run(Item item); }

    /**
     * The picture to save or share: the one on screen; for a page, the whole page as one PNG; for an SVG, a question first: the picture (PNG) or the original file (SVG). Cancel ends it. The
     * original is offered only when the host named the bytes it drew (sha-256): without that there is nothing to check an export against, so the picture is all there is.
     */
    private void choose(final WithItem then) {
        if (drawn == null) { then.run(items.get(index)); return; }
        final Item picture = Item.stitched(drawn);
        if (!drawn.svg() || drawn.sourceSha.isEmpty()) { then.run(picture); return; } // an older host sends no identity for the bytes it drew: the picture only, never an original that cannot be checked
        final Item original = Item.original(drawn);
        new AlertDialog.Builder(this).setTitle(AcpWording.OPEN_SVG_WHICH)
            .setItems(new String[] {AcpWording.OPEN_SVG_PICTURE, AcpWording.OPEN_SVG_FILE}, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) { then.run(which == 0 ? picture : original); }
            }).setNegativeButton(AcpWording.OPEN_CANCEL, null).show();
    }

    private void save() {
        choose(new WithItem() { @Override public void run(final Item item) {
            Runnable go = new Runnable() { @Override public void run() {
                withCopy(item, new WithCopy() { @Override public void run(AcpOutputsCache.Copy copy) { AcpOpen.saveCopy(AcpImageActivity.this, copy); } });
            } };
            if (secret) AcpOpen.confirmSecret(AcpImageActivity.this, AcpWording.SECRET_SAVE, go); else go.run();
        } });
    }

    private void share() {
        choose(new WithItem() { @Override public void run(final Item item) {
            Runnable go = new Runnable() { @Override public void run() {
                withCopy(item, new WithCopy() { @Override public void run(AcpOutputsCache.Copy copy) { AcpOpen.share(AcpImageActivity.this, copy); } });
            } };
            if (secret) AcpOpen.confirmSecret(AcpImageActivity.this, AcpWording.SECRET_SHARE, go); else go.run();
        } });
    }

    private void saveAs() {
        choose(new WithItem() { @Override public void run(final Item item) {
            Runnable go = new Runnable() { @Override public void run() {
                withCopy(item, new WithCopy() { @Override public void run(AcpOutputsCache.Copy copy) {
                    pendingToken = copy.token;
                    try {
                        startActivityForResult(AcpSave.askWhere(item.name), SAVE_AS);
                    } catch (android.content.ActivityNotFoundException none) {
                        pendingToken = null;
                        Toast.makeText(AcpImageActivity.this, AcpWording.OPEN_NO_SAVE_AS, Toast.LENGTH_LONG).show();
                    }
                } });
            } };
            if (secret) AcpOpen.confirmSecret(AcpImageActivity.this, AcpWording.SECRET_SAVE, go); else go.run();
        } });
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != SAVE_AS) return;
        final String token = pendingToken;
        pendingToken = null;
        final boolean alone = items.isEmpty() && drawn == null; // recreated with no gallery: nothing else to show, this screen ends with the save
        if (result != RESULT_OK || data == null || data.getData() == null) { // the picker was left: nothing was created
            if (alone) finish();
            return;
        }
        final Uri destination = data.getData();
        final Context context = this;
        AcpOpen.background(new Runnable() { @Override public void run() {
            AcpOutputsCache.Copy copy = null;
            // A new process after the picker: the restored pairing has not been asked yet, and pairedNow() would purge every copy for that alone. Ask the device first (revalidate);
            // only a refused pairing purges. A device that cannot be asked keeps the source copy and the destination as they are: nothing is saved, nothing is deleted.
            boolean asked = AcpOutputsProvider.revalidate(context) != PhoneLink.Revalidation.UNANSWERED;
            if (asked && token != null && AcpOutputsProvider.pairedNow(context)) copy = AcpOutputsProvider.cache(context).open(token);
            String told;
            if (!asked) {
                told = AcpWording.OPEN_SAVE_FAILED;
            } else if (copy == null) { // the source can no longer be resolved (expired, purged, unpaired): the picker has made an empty document, which is not left behind
                try { android.provider.DocumentsContract.deleteDocument(context.getContentResolver(), destination); } catch (java.io.FileNotFoundException | RuntimeException cannot) { /* the failure is said below */ }
                told = AcpWording.OPEN_SAVE_FAILED;
            } else {
                try { AcpSave.writeTo(context, destination, copy.file); told = AcpWording.OPEN_SAVED_HERE; } catch (IOException | RuntimeException failed) { told = AcpWording.OPEN_SAVE_FAILED; }
            }
            final String said = told;
            AcpOpen.main(new Runnable() { @Override public void run() {
                Toast.makeText(context, said, Toast.LENGTH_LONG).show();
                if (alone && !isDestroyed()) finish();
            } });
        } });
    }

}
