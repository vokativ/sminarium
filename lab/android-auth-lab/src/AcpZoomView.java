package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.GestureDetector;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;

/**
 * A picture with a {@link Matrix} (docs/ACP_CLIENT.md "Opening what the agent made"): fitted to the view at first, pinch (to 4x the fitted size or at least 3x), drag, double-tap 2x and
 * back, a sideways fling at the fitted size for the next picture. What it shows is a {@link Content}: one bitmap, or the tiles of a long page ({@link AcpPageTiles}), which it fits to the
 * width and scrolls down.
 */
final class AcpZoomView extends View {
    interface Swipe { void swiped(boolean forward); }

    /** What the view draws: a size in its own pixels, and how to draw the part of it that shows. */
    interface Content {
        int width();

        int height();

        /** True for a long picture that fits the view's width and scrolls down; false for one that fits whole. */
        boolean fitWidth();

        /** Draws what shows. {@code canvas} is in the content's pixels already; {@code visible} is the part of the content on the view; {@code owner} is to be invalidated when more is ready. */
        void draw(Canvas canvas, RectF visible, Paint paint, View owner);
    }

    /** One bitmap, fitted whole. */
    private static final class Single implements Content {
        private final Bitmap bitmap;

        Single(Bitmap bitmap) { this.bitmap = bitmap; }

        @Override public int width() { return bitmap.getWidth(); }

        @Override public int height() { return bitmap.getHeight(); }

        @Override public boolean fitWidth() { return false; }

        @Override public void draw(Canvas canvas, RectF visible, Paint paint, View owner) { canvas.drawBitmap(bitmap, 0, 0, paint); }
    }

    Swipe swipe;
    private Content content;
    private final Matrix matrix = new Matrix(), inverse = new Matrix();
    private final float[] values = new float[9];
    private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.ANTI_ALIAS_FLAG);
    private final RectF rect = new RectF(), visible = new RectF();
    private final ScaleGestureDetector scaler;
    private final GestureDetector gestures;
    private float fit = 1;

    AcpZoomView(Context context) {
        super(context);
        scaler = new ScaleGestureDetector(context, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
            @Override public boolean onScale(ScaleGestureDetector detector) { zoomBy(detector.getScaleFactor(), detector.getFocusX(), detector.getFocusY()); return true; }
        });
        scaler.setQuickScaleEnabled(false); // a double tap is ours
        gestures = new GestureDetector(context, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent event) { return true; }

            @Override public boolean onDoubleTap(MotionEvent event) {
                if (content == null) return true;
                if (scale() > fit * 1.05f) reset(); else zoomBy(2f * fit / scale(), event.getX(), event.getY());
                return true;
            }

            @Override public boolean onScroll(MotionEvent from, MotionEvent to, float dx, float dy) {
                if (content == null || scaler.isInProgress()) return false;
                matrix.postTranslate(-dx, -dy);
                clamp();
                invalidate();
                return true;
            }

            @Override public boolean onFling(MotionEvent from, MotionEvent to, float vx, float vy) {
                if (content == null || swipe == null || scale() > fit * 1.02f) return false;
                if (Math.abs(vx) < 1000 || Math.abs(vx) < Math.abs(vy) * 1.5f) return false;
                swipe.swiped(vx < 0);
                return true;
            }
        });
    }

    void setBitmap(Bitmap next) { setContent(next == null ? null : new Single(next)); }

    void setContent(Content next) {
        content = next;
        reset();
    }

    private float scale() {
        matrix.getValues(values);
        return values[Matrix.MSCALE_X];
    }

    private void reset() {
        matrix.reset();
        if (content != null && getWidth() > 0 && getHeight() > 0) {
            fit = content.fitWidth() ? (float) getWidth() / content.width() : Math.min((float) getWidth() / content.width(), (float) getHeight() / content.height());
            matrix.postScale(fit, fit);
            clamp();
        }
        invalidate();
    }

    private void zoomBy(float factor, float focusX, float focusY) {
        if (content == null) return;
        float current = scale(), target = Math.max(fit, Math.min(current * factor, Math.max(fit * 4f, 3f)));
        float applied = target / current;
        matrix.postScale(applied, applied, focusX, focusY);
        clamp();
        invalidate();
    }

    /** Keeps the picture on the view: centred where it is smaller than the view, never with a gap where it is larger. */
    private void clamp() {
        if (content == null) return;
        rect.set(0, 0, content.width(), content.height());
        matrix.mapRect(rect);
        float dx = rect.width() <= getWidth() ? (getWidth() - rect.width()) / 2 - rect.left : rect.left > 0 ? -rect.left : rect.right < getWidth() ? getWidth() - rect.right : 0;
        float dy = rect.height() <= getHeight() ? (getHeight() - rect.height()) / 2 - rect.top : rect.top > 0 ? -rect.top : rect.bottom < getHeight() ? getHeight() - rect.bottom : 0;
        matrix.postTranslate(dx, dy);
    }

    @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) { reset(); }

    @Override protected void onDraw(Canvas canvas) {
        if (content == null) return;
        visible.set(0, 0, getWidth(), getHeight());
        if (matrix.invert(inverse)) inverse.mapRect(visible);
        canvas.save();
        canvas.concat(matrix);
        content.draw(canvas, visible, paint, this);
        canvas.restore();
    }

    @Override public boolean onTouchEvent(MotionEvent event) {
        scaler.onTouchEvent(event);
        gestures.onTouchEvent(event);
        return true;
    }
}
