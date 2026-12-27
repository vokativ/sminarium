package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.view.View;

import com.google.zxing.WriterException;
import com.google.zxing.common.BitMatrix;

/**
 * Draws a QR code: {@link Qr} (ZXing's encoder, the pinned core jar) makes the module matrix, which is turned into a bitmap of one
 * pixel per module and scaled up without smoothing, so the edges stay sharp. Always black on white with a four-module quiet zone,
 * whatever the theme: scanners expect it. The pairing text is a secret for five minutes (PHONE_CLIENT.md section 3): this view keeps
 * it only to draw it.
 */
final class QrView extends View {
    private final Paint paint = new Paint(); // no filtering: sharp modules
    private final Rect source = new Rect(), target = new Rect();
    private Bitmap bitmap;
    private int maxSide;

    QrView(Context context) {
        super(context);
        paint.setFilterBitmap(false);
        paint.setAntiAlias(false);
    }

    /**
     * Shows {@code text} as a QR code, or nothing when it is null. Returns false if the text cannot be encoded (too long for a QR
     * code), in which case the view is blank.
     */
    boolean setText(String text) {
        Bitmap old = bitmap;
        bitmap = null;
        boolean encoded = true;
        if (text != null) {
            try {
                bitmap = render(text);
            } catch (WriterException tooLong) {
                encoded = false;
            }
        }
        if (old != null) old.recycle();
        invalidate();
        return encoded;
    }

    /** One pixel per module, with the quiet zone. Throws WriterException if the text does not fit a QR code. */
    static Bitmap render(String text) throws WriterException {
        BitMatrix matrix = Qr.encode(text);
        int width = matrix.getWidth(), height = matrix.getHeight();
        int[] pixels = new int[width * height];
        for (int y = 0; y < height; y++) {
            for (int x = 0; x < width; x++) pixels[y * width + x] = matrix.get(x, y) ? Color.BLACK : Color.WHITE;
        }
        Bitmap made = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        made.setPixels(pixels, 0, width, 0, 0, width, height);
        return made;
    }

    /** The largest side in pixels (0: the width of the parent). The pairing screen sets it so the whole code fits on screen in landscape too. */
    void setMaxSide(int pixels) {
        maxSide = pixels;
        requestLayout();
    }

    @Override protected void onMeasure(int widthSpec, int heightSpec) {
        int width = MeasureSpec.getSize(widthSpec);
        int side = MeasureSpec.getMode(widthSpec) == MeasureSpec.UNSPECIFIED ? 600 : width;
        if (maxSide > 0) side = Math.min(side, maxSide);
        setMeasuredDimension(side, side); // square
    }

    @Override protected void onDraw(Canvas canvas) {
        canvas.drawColor(Color.WHITE);
        if (bitmap == null) return;
        int side = Math.min(getWidth(), getHeight());
        int modules = bitmap.getWidth();
        // A whole number of pixels per module, centred, so a module is never blurred across pixels.
        int scale = Math.max(1, side / modules), size = modules * scale;
        int left = (getWidth() - size) / 2, top = (getHeight() - size) / 2;
        source.set(0, 0, modules, bitmap.getHeight());
        target.set(left, top, left + size, top + size);
        canvas.drawBitmap(bitmap, source, target, paint);
    }
}
