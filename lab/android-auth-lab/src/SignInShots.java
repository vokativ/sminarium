package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.LruCache;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * The screenshots of the sign-in guides on screen (#140 R6-14, owner, 20 November 2026; 21 November 2026: the sequence). The pictures are the owner's approved, blurred screenshots, cropped (assets/signin, signin_shots.py);
 * {@link SignInGuide} says which belongs to which step. One phone-shaped frame goes through the screenshots by itself (about every three seconds; a tap moves
 * on), the steps beside it with the current one marked. Nothing moves when the phone's animations are off.
 *
 * The pictures carry no words of ours; a picture that cannot be read draws nothing and the step's words still say everything.
 */
final class SignInShots {
    private SignInShots() { }
    /** How long a screenshot of the sequence stays, and how long the cross-fade takes (milliseconds). */
    private static final long HOLD_MILLIS = 3200, FADE_MILLIS = 260;

    private static final LruCache<String, Bitmap> CACHE = new LruCache<String, Bitmap>(6 * 1024 * 1024) {
        @Override protected int sizeOf(String key, Bitmap value) { return value.getByteCount(); }
    };

    /** The screenshot {@code name} (assets/signin), or null when it cannot be read. */
    static Bitmap bitmap(Context context, String name) {
        synchronized (CACHE) {
            Bitmap known = CACHE.get(name);
            if (known != null) return known;
            try (InputStream in = context.getAssets().open("signin/" + name + ".webp")) {
                Bitmap decoded = BitmapFactory.decodeStream(in);
                if (decoded != null) { decoded.setHasMipMap(true); CACHE.put(name, decoded); }
                return decoded;
            } catch (IOException unreadable) {
                return null;
            }
        }
    }

    /** The guide's steps and screenshots: one frame that goes through the pictures, the steps beside it. */
    static View build(Activity activity, SignInGuide.Step[] steps) { return sequence(activity, steps); }

    private static TextView stepText(Activity activity, int number, String text) {
        TextView line = Ui.text(activity, "", Ui.SP_SECONDARY + 1, Ui.TEXT, false);
        line.setText(Ui.marked(Wording.step(number, text)));
        return line;
    }

    // --- the sequence --------------------------------------------------------------------------------------------------------------------

    private static boolean animationsOff(Context context) {
        return Settings.Global.getFloat(context.getContentResolver(), Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f;
    }

    private static View sequence(final Activity activity, SignInGuide.Step[] steps) {
        final List<String> frames = new ArrayList<>();
        final List<Integer> frameStep = new ArrayList<>();
        for (int i = 0; i < steps.length; i++) for (String name : steps[i].shots) { frames.add(name); frameStep.add(i); }
        LinearLayout row = Ui.row(activity);
        row.setGravity(Gravity.TOP);
        final List<TextView> lines = new ArrayList<>();
        LinearLayout words = Ui.column(activity);
        for (int i = 0; i < steps.length; i++) {
            TextView line = stepText(activity, i + 1, steps[i].text);
            int pad = Ui.dp(activity, 6);
            line.setPadding(pad, pad, pad, pad);
            lines.add(line);
            words.addView(line, Ui.wide(activity, i == 0 ? 0 : 4));
        }
        if (frames.isEmpty()) return words;
        final Frame frame = new Frame(activity, frames);
        final Runnable mark = new Runnable() {
            @Override public void run() {
                int now = frame.current() < 0 ? -1 : frameStep.get(frame.current());
                for (int i = 0; i < lines.size(); i++) {
                    GradientDrawable tint = new GradientDrawable();
                    tint.setCornerRadius(Ui.dp(activity, 10));
                    tint.setColor(i == now ? Ui.SURFACE2 : android.graphics.Color.TRANSPARENT);
                    lines.get(i).setBackground(tint);
                }
            }
        };
        frame.onChange = mark;
        for (int i = 0; i < lines.size(); i++) {
            final int step = i;
            lines.get(i).setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { int at = frameStep.indexOf(step); if (at >= 0) frame.jump(at); }
            });
        }
        LinearLayout.LayoutParams frameAt = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 9f);
        frameAt.rightMargin = Ui.dp(activity, 12);
        row.addView(frame, frameAt);
        row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 11f));
        mark.run();
        return row;
    }

    /** The phone-shaped frame of the sequence: one screenshot at a time, cross-faded, with a dot for each; a tap goes to the next. */
    static final class Frame extends View {
        private final List<String> names;
        private final List<Bitmap> pictures = new ArrayList<>();
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG | Paint.DITHER_FLAG), edge = new Paint(Paint.ANTI_ALIAS_FLAG),
            dot = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path clip = new Path();
        private final RectF box = new RectF(), shown = new RectF();
        private final Handler main = new Handler(Looper.getMainLooper());
        private int current, previous = -1;
        private long fadeStart;
        private final boolean still;
        Runnable onChange;

        private final Runnable advance = new Runnable() {
            @Override public void run() {
                go((current + 1) % names.size(), true);
                main.postDelayed(this, HOLD_MILLIS);
            }
        };

        Frame(Context context, List<String> names) {
            super(context);
            this.names = names;
            still = animationsOff(context);
            for (String name : names) pictures.add(bitmap(context, name));
            edge.setStyle(Paint.Style.STROKE);
            edge.setStrokeWidth(Ui.dp(context, 2));
            edge.setColor(Ui.BORDER_STRONG);
            setClickable(true);
            setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { go((current + 1) % Frame.this.names.size(), true); restart(); }
            });
            describe();
        }

        int current() { return current; }

        void jump(int index) { go(index, true); restart(); }

        private void describe() { setContentDescription(Wording.shotDescription(names.get(current))); }

        private void go(int index, boolean fade) {
            if (index == current) return;
            previous = current;
            current = index;
            fadeStart = still || !fade ? 0 : System.currentTimeMillis();
            describe();
            if (onChange != null) onChange.run();
            invalidate();
        }

        private void restart() {
            main.removeCallbacks(advance);
            if (!still && isAttachedToWindow() && names.size() > 1) main.postDelayed(advance, HOLD_MILLIS * 2);
        }

        @Override protected void onAttachedToWindow() {
            super.onAttachedToWindow();
            if (!still && names.size() > 1) main.postDelayed(advance, HOLD_MILLIS);
        }

        @Override protected void onDetachedFromWindow() {
            main.removeCallbacks(advance);
            super.onDetachedFromWindow();
        }

        /** As wide as it is given; as tall as the tallest of its screenshots, so the words beside it do not jump. */
        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int width = MeasureSpec.getSize(widthSpec);
            float tallest = 0;
            for (Bitmap each : pictures) if (each != null) tallest = Math.max(tallest, (float) each.getHeight() / each.getWidth());
            setMeasuredDimension(width, Math.round(width * tallest) + Ui.dp(getContext(), 14));
        }

        @Override protected void onDraw(Canvas canvas) {
            int width = getWidth();
            float radius = Ui.dp(getContext(), 10);
            long since = fadeStart == 0 ? FADE_MILLIS : System.currentTimeMillis() - fadeStart;
            float progress = Math.min(1f, since / (float) FADE_MILLIS);
            if (progress < 1f) postInvalidateOnAnimation();
            float top = 0, picturesHeight = getHeight() - Ui.dp(getContext(), 14);
            box.set(0, top, width, top + picturesHeight);
            clip.reset();
            clip.addRoundRect(box, radius, radius, Path.Direction.CW);
            int saved = canvas.save();
            canvas.clipPath(clip);
            canvas.drawColor(Ui.SURFACE);
            if (previous >= 0 && progress < 1f) draw(canvas, previous, 255);
            draw(canvas, current, Math.round(255 * progress));
            canvas.restoreToCount(saved);
            edge.setStrokeWidth(Ui.dp(getContext(), 2));
            shown.set(box);
            shown.inset(edge.getStrokeWidth() / 2f, edge.getStrokeWidth() / 2f);
            canvas.drawRoundRect(shown, radius, radius, edge);
            // One dot for each screenshot; the current one is filled.
            float r = Ui.dp(getContext(), 3), gap = Ui.dp(getContext(), 10), at = (width - gap * (names.size() - 1)) / 2f, y = getHeight() - r - 1;
            for (int i = 0; i < names.size(); i++) {
                dot.setColor(i == current ? Ui.ACCENT : Ui.DECORATIVE_BORDER);
                canvas.drawCircle(at + i * gap, y, r, dot);
            }
        }

        private void draw(Canvas canvas, int index, int alpha) {
            Bitmap picture = pictures.get(index);
            if (picture == null) return;
            float width = getWidth(), height = width * picture.getHeight() / picture.getWidth();
            paint.setAlpha(alpha);
            shown.set(0, 0, width, height);
            canvas.drawBitmap(picture, null, shown, paint);
            paint.setAlpha(255);
        }
    }
}
