package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.util.LruCache;
import android.view.View;

import java.io.IOException;
import java.io.InputStream;

/**
 * The app's illustrations (docs/ART_STYLE.md, docs/ART_PROMPTS.md): lossless-alpha WebP files in {@code assets/art/}, drawn with their aspect kept.
 * They carry no words; every word near them comes from {@link Wording}. A picture that cannot be read draws nothing and the screen's words still
 * say everything (the pictures are never the only carrier).
 */
final class Art {
    private Art() { }

    /** The files in assets/art (without ".webp"). tests/test_art.py checks that each one exists and that nothing else is shipped. */
    static final String ROLE_DEVICE = "role-device", ROLE_PHONE = "role-phone";

    private static final LruCache<String, Bitmap> CACHE = new LruCache<String, Bitmap>(8 * 1024 * 1024) {
        @Override protected int sizeOf(String key, Bitmap value) { return value.getByteCount(); }
    };

    /** The picture {@code name}, or null when it cannot be read. */
    static Bitmap bitmap(Context context, String name) {
        synchronized (CACHE) {
            Bitmap known = CACHE.get(name);
            if (known != null) return known;
            try (InputStream in = context.getAssets().open("art/" + name + ".webp")) {
                Bitmap decoded = BitmapFactory.decodeStream(in);
                if (decoded != null) { decoded.setHasMipMap(true); CACHE.put(name, decoded); }
                return decoded;
            } catch (IOException unreadable) {
                return null;
            }
        }
    }

    /**
     * One picture, never stretched: as wide as the room allows up to {@code maxWidthDp}, and no taller than {@link #setMaxHeight} (the picture
     * shrinks to fit, it is never cut). {@code card}: it sits on a rounded {@link Ui#SURFACE2} card of its own size, the way the role pictures do.
     */
    static final class Picture extends View {
        private final Bitmap bitmap;
        private final boolean card;
        private final int maxWidth;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG | Paint.DITHER_FLAG), tint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF target = new RectF();
        private int maxHeight;

        Picture(Context context, String name, String description, int maxWidthDp, boolean card) {
            super(context);
            this.bitmap = bitmap(context, name);
            this.card = card;
            this.maxWidth = Ui.dp(context, maxWidthDp);
            tint.setColor(Ui.SURFACE2);
            setContentDescription(description);
        }

        /** The tallest the picture may be (0: no limit); in landscape the screen sets it so the buttons below stay in view. */
        void setMaxHeight(int pixels) { maxHeight = pixels; requestLayout(); }

        private float aspect() { return bitmap == null ? 0f : (float) bitmap.getHeight() / bitmap.getWidth(); }

        /** The width the picture is drawn at, for the room {@code available}. */
        private float shownWidth(float available) {
            float shown = Math.min(available, maxWidth);
            if (maxHeight > 0 && aspect() > 0 && shown * aspect() > maxHeight) shown = maxHeight / aspect();
            return shown;
        }

        /** The width the picture takes in {@code available} pixels, after its height limit: a column can be made exactly this wide and centred. */
        int widthIn(int available) { return Math.round(shownWidth(available)); }

        /** Exactly as wide as asked when the parent fixes the width; otherwise only as wide as the picture is drawn, so a parent can centre it. */
        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int available = MeasureSpec.getSize(widthSpec), shown = Math.round(shownWidth(available));
            setMeasuredDimension(MeasureSpec.getMode(widthSpec) == MeasureSpec.EXACTLY ? available : shown, Math.round(shown * aspect()));
        }

        @Override protected void onDraw(Canvas canvas) {
            if (bitmap == null) return;
            float shown = shownWidth(getWidth()), height = shown * aspect(), left = (getWidth() - shown) / 2f; // in the middle of a view wider than the picture
            target.set(left, 0, left + shown, height);
            if (card) canvas.drawRoundRect(target, shown * 0.06f, shown * 0.06f, tint);
            canvas.drawBitmap(bitmap, null, target, paint);
        }
    }
}
