package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.pdf.PdfRenderer;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.util.LruCache;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;

import java.io.IOException;

/**
 * A PDF of the agent's folder read in the app with {@link PdfRenderer} (docs/ACP_CLIENT.md "Opening what the agent made"): a list of pages, pinch to zoom
 * (1x to 4x, the pages are drawn again at the new width when the pinch ends), Save, Share and "Open with another app". It runs in its own process
 * ({@code android:process=":pdf"} in the manifest): the renderer parses a file an agent wrote, and a crash there must stay out of the process that holds
 * the phone's pairing key. So this screen touches no state of the app: it gets a token, reads the copy from the cache folder (same user, same files),
 * and uses only {@link AcpOpen}'s Save, Share and Open-with, which use no app state either. A PDF it cannot open (damaged, password-protected) says so
 * and offers the same three.
 */
public final class AcpPdfActivity extends Activity {
    static final String EXTRA_TOKEN = "token", EXTRA_SECRET = "secret";
    private static final int MAX_BITMAP_BYTES = 24 << 20;

    private AcpOutputsCache.Copy copy;
    private boolean secret;
    private PdfRenderer renderer;
    private ParcelFileDescriptor descriptor;
    private ListView list;
    private ZoomFrame frame;
    private TextView position;
    private float zoom = 1f;
    private final LruCache<Integer, Bitmap> pages = new LruCache<Integer, Bitmap>(40 << 20) {
        @Override protected int sizeOf(Integer key, Bitmap value) { return value.getByteCount(); }
    };

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        secret = getIntent().getBooleanExtra(EXTRA_SECRET, false);
        copy = AcpOutputsProvider.cache(this).open(String.valueOf(getIntent().getStringExtra(EXTRA_TOKEN)));
        if (copy == null) { finish(); return; }
        try {
            descriptor = ParcelFileDescriptor.open(copy.file, ParcelFileDescriptor.MODE_READ_ONLY);
            renderer = new PdfRenderer(descriptor);
        } catch (IOException | SecurityException | IllegalArgumentException unreadable) {
            renderer = null; // a damaged or password-protected file
        }
        LinearLayout root = Ui.column(this);
        position = Ui.text(this, copy.name, 15, Ui.TEXT, true);
        AcpViews.heading(position);
        int pad = Ui.dp(this, 12);
        position.setPadding(pad, pad, pad, pad);
        root.addView(position);
        if (renderer == null || renderer.getPageCount() < 1) {
            TextView failed = Ui.text(this, AcpWording.OPEN_PDF_FAILED, 16, Ui.TEXT, false);
            failed.setPadding(pad, pad, pad, pad);
            root.addView(failed, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        } else {
            frame = new ZoomFrame(this);
            HorizontalScrollView sideways = new HorizontalScrollView(this);
            sideways.setFillViewport(true);
            list = new ListView(this);
            list.setDivider(null);
            list.setBackgroundColor(Ui.SURFACE2);
            list.setAdapter(new Pages());
            list.setOnScrollListener(new AbsListView.OnScrollListener() {
                @Override public void onScrollStateChanged(AbsListView view, int state) { }

                @Override public void onScroll(AbsListView view, int first, int visible, int total) { position.setText(copy.name + " \u00b7 " + AcpWording.openPage(first + 1, total)); }
            });
            sideways.addView(list, new FrameLayout.LayoutParams(width(), ViewGroup.LayoutParams.MATCH_PARENT));
            frame.addView(sideways, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            frame.sideways = sideways;
            root.addView(frame, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        }
        LinearLayout bar = Ui.row(this);
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SAVE, new View.OnClickListener() { @Override public void onClick(View view) { AcpOpen.saveCopy(AcpPdfActivity.this, copy, secret); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SHARE, new View.OnClickListener() { @Override public void onClick(View view) { AcpOpen.share(AcpPdfActivity.this, copy, secret); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_OPEN_WITH, new View.OnClickListener() { @Override public void onClick(View view) { AcpOpen.elsewhere(AcpPdfActivity.this, copy, secret); } }), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        root.addView(bar);
        Ui.fitSystemBars(root);
        setContentView(root);
    }

    @Override protected void onDestroy() {
        if (renderer != null) renderer.close();
        if (descriptor != null) { try { descriptor.close(); } catch (IOException ignored) { /* nothing more to release */ } }
        super.onDestroy();
    }

    private int width() { return Math.round(getResources().getDisplayMetrics().widthPixels * zoom); }

    /** The pages, drawn when a row is made: one page open at a time, on the main thread (a page of a 1080 px screen takes 6 to 30 ms). */
    private final class Pages extends BaseAdapter {
        @Override public int getCount() { return renderer.getPageCount(); }

        @Override public Object getItem(int position) { return position; }

        @Override public long getItemId(int position) { return position; }

        @Override public View getView(int position, View recycled, ViewGroup parent) {
            ImageView view = recycled instanceof ImageView ? (ImageView) recycled : new ImageView(AcpPdfActivity.this);
            Bitmap bitmap = pages.get(position);
            if (bitmap == null) {
                bitmap = draw(position);
                if (bitmap != null) pages.put(position, bitmap);
            }
            view.setScaleType(ImageView.ScaleType.FIT_XY);
            view.setAdjustViewBounds(true);
            view.setContentDescription(AcpWording.openPage(position + 1, getCount()));
            view.setPadding(0, 0, 0, Ui.dp(AcpPdfActivity.this, 6));
            view.setImageBitmap(bitmap);
            view.setLayoutParams(new AbsListView.LayoutParams(width(), bitmap == null ? Ui.dp(AcpPdfActivity.this, 200) : Math.round(width() * (float) bitmap.getHeight() / bitmap.getWidth()) + Ui.dp(AcpPdfActivity.this, 6)));
            return view;
        }
    }

    private Bitmap draw(int index) {
        try (PdfRenderer.Page page = renderer.openPage(index)) {
            int wide = width();
            float ratio = (float) page.getHeight() / Math.max(1, page.getWidth());
            if ((long) wide * Math.round(wide * ratio) * 4 > MAX_BITMAP_BYTES) wide = (int) Math.sqrt(MAX_BITMAP_BYTES / 4f / ratio);
            Bitmap bitmap = Bitmap.createBitmap(Math.max(1, wide), Math.max(1, Math.round(wide * ratio)), Bitmap.Config.ARGB_8888);
            bitmap.eraseColor(Color.WHITE);
            page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
            return bitmap;
        } catch (RuntimeException | OutOfMemoryError broken) {
            return null;
        }
    }

    private void zoomTo(float next, float focusX) {
        float clamped = Math.max(1f, Math.min(4f, next)), ratio = clamped / zoom;
        if (ratio == 1f) return;
        int scrollX = frame.sideways.getScrollX();
        zoom = clamped;
        pages.evictAll();
        list.setLayoutParams(new FrameLayout.LayoutParams(width(), ViewGroup.LayoutParams.MATCH_PARENT));
        ((BaseAdapter) list.getAdapter()).notifyDataSetChanged();
        frame.sideways.scrollTo(Math.round(scrollX * ratio + focusX * (ratio - 1)), 0);
    }

    /** Pinch zoom over the page list: the content is scaled as a picture while the fingers move, and the pages are drawn again when they lift. */
    private final class ZoomFrame extends FrameLayout {
        HorizontalScrollView sideways;
        private float visual = 1f, focus;
        private final ScaleGestureDetector scaler;

        ZoomFrame(Context context) {
            super(context);
            scaler = new ScaleGestureDetector(context, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
                @Override public boolean onScaleBegin(ScaleGestureDetector detector) { visual = 1f; return true; }

                @Override public boolean onScale(ScaleGestureDetector detector) {
                    visual = Math.max(1f / zoom, Math.min(4f / zoom, visual * detector.getScaleFactor()));
                    focus = detector.getFocusX();
                    sideways.setPivotX(focus);
                    sideways.setPivotY(getHeight() / 2f);
                    sideways.setScaleX(visual);
                    sideways.setScaleY(visual);
                    return true;
                }

                @Override public void onScaleEnd(ScaleGestureDetector detector) {
                    float done = visual;
                    visual = 1f;
                    sideways.setScaleX(1f);
                    sideways.setScaleY(1f);
                    zoomTo(zoom * done, focus);
                }
            });
        }

        @Override public boolean dispatchTouchEvent(MotionEvent event) {
            scaler.onTouchEvent(event);
            return super.dispatchTouchEvent(event);
        }
    }
}
