package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.CornerPathEffect;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PathMeasure;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.util.DisplayMetrics;
import android.util.TypedValue;
import android.view.View;
import android.widget.LinearLayout;

/**
 * The harness monograms: original shapes with a painted code, in the colours of each harness's company (owner, 7 November 2026; values and contrast
 * checks in private-artifacts/ux-audit/approaches/research/brand-colors.md). They are not logos and copy no vendor mark. The code is a sign only
 * where the harness's name denotes it (owner, 10 November 2026): Pi carries the pi symbol, Mistral Vibe a drawn wind (no Unicode wind is
 * monochrome on Android - the emoji are colour, ignore the ink and differ per phone maker); every other harness keeps its two letters.
 * Each harness has its own silhouette, so identity survives grayscale; every tile has a {@link Ui#BORDER_STRONG} outline (the fill alone is below
 * 3:1 on the page for two of them); the vendor's name always sits beside the tile and is its content description. A tile never carries a state: the
 * sign-in state is a separate badge with a word. The code comes from {@link Wording}.
 *
 * The disclaimer line ({@link Wording#BRAND_DISCLAIMER}) sits under the lists that name the companies (sign-ins, New task). The session header shows one
 * tile beside the name of the agent in use: it is not a list naming vendors, and a caption on every header would be noise for no gain.
 */
final class Glyphs {
    private static final int GOOGLE_BLUE = Color.rgb(0x42, 0x85, 0xf4), GOOGLE_RED = Color.rgb(0xea, 0x43, 0x35), GOOGLE_YELLOW = Color.rgb(0xfb, 0xbc, 0x05),
        GOOGLE_GREEN = Color.rgb(0x34, 0xa8, 0x53), CLAY = Color.rgb(0xd9, 0x77, 0x57), CODEX_BLACK = Color.rgb(0x0d, 0x0d, 0x0d),
        MISTRAL_ORANGE = Color.rgb(0xfa, 0x50, 0x0f), PI_TERRACOTTA = Color.rgb(0x84, 0x4f, 0x3b), PI_WHITE = Color.rgb(0xf6, 0xf6, 0xf6),
        OMP_BLACK = Color.BLACK, OMP_MAGENTA = Color.rgb(0xf8, 0x4f, 0xcc), OMP_CYAN = Color.rgb(0x00, 0xdb, 0xe4);

    /** What the phone knows about a harness's sign-in; each state has its own shape, so no state is carried by colour alone. */
    enum State { SIGNED_IN, NOT_CONFIRMED, NOT_SIGNED_IN }

    private Glyphs() { }

    /** The state badge: a filled disc with a check (signed in), a dashed ring (not confirmed), a plain hollow ring (not signed in). The word beside it says the same. */
    static View badge(Context context, State state, int sizeDp) {
        View view = new Badge(context, state);
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO); // the word beside it is the label
        int size = Ui.dp(context, sizeDp);
        view.setLayoutParams(new LinearLayout.LayoutParams(size, size));
        return view;
    }

    /** The line icons of the session's More menu (24 dp, drawn with lines and arcs: no image files). */
    enum Icon { FILES, DOCUMENT, PAUSE, BRANCH, REFRESH, REPORT, DELETE, BACK, MODEL, MODE, SETTING, PHOTO, CHEVRON, INFO }

    /** A line icon in ink ({@code color}); it is decoration: the label beside it is what is read out. */
    static View icon(Context context, Icon icon, int color) {
        final Icon which = icon;
        final int ink = color;
        View view = new View(context) {
            private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

            @Override protected void onDraw(Canvas canvas) {
                float w = getWidth(), h = getHeight(), d = getResources().getDisplayMetrics().density;
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(2f * d);
                paint.setStrokeCap(Paint.Cap.ROUND);
                paint.setStrokeJoin(Paint.Join.ROUND);
                paint.setColor(ink);
                Path p = new Path();
                switch (which) {
                    case BACK:
                        canvas.drawLine(w * 0.82f, h * 0.5f, w * 0.2f, h * 0.5f, paint);
                        p.moveTo(w * 0.46f, h * 0.24f); p.lineTo(w * 0.2f, h * 0.5f); p.lineTo(w * 0.46f, h * 0.76f);
                        canvas.drawPath(p, paint);
                        break;
                    case CHEVRON:
                        p.moveTo(w * 0.38f, h * 0.22f); p.lineTo(w * 0.68f, h * 0.5f); p.lineTo(w * 0.38f, h * 0.78f);
                        canvas.drawPath(p, paint);
                        break;
                    case MODEL: // a chip: a square with two pins on each side
                        canvas.drawRoundRect(new RectF(w * 0.27f, h * 0.27f, w * 0.73f, h * 0.73f), w * 0.06f, h * 0.06f, paint);
                        for (float at : new float[] {0.4f, 0.6f}) {
                            canvas.drawLine(w * at, h * 0.12f, w * at, h * 0.27f, paint);
                            canvas.drawLine(w * at, h * 0.73f, w * at, h * 0.88f, paint);
                            canvas.drawLine(w * 0.12f, h * at, w * 0.27f, h * at, paint);
                            canvas.drawLine(w * 0.73f, h * at, w * 0.88f, h * at, paint);
                        }
                        break;
                    case MODE: // a shield: what the agent may do on its own
                        p.moveTo(w * 0.5f, h * 0.14f); p.lineTo(w * 0.8f, h * 0.26f); p.lineTo(w * 0.8f, h * 0.52f);
                        p.cubicTo(w * 0.8f, h * 0.72f, w * 0.62f, h * 0.84f, w * 0.5f, h * 0.88f);
                        p.cubicTo(w * 0.38f, h * 0.84f, w * 0.2f, h * 0.72f, w * 0.2f, h * 0.52f);
                        p.lineTo(w * 0.2f, h * 0.26f); p.close();
                        canvas.drawPath(p, paint);
                        break;
                    case SETTING: // two sliders
                        canvas.drawLine(w * 0.18f, h * 0.34f, w * 0.82f, h * 0.34f, paint);
                        canvas.drawLine(w * 0.18f, h * 0.66f, w * 0.82f, h * 0.66f, paint);
                        canvas.drawCircle(w * 0.38f, h * 0.34f, w * 0.09f, paint);
                        canvas.drawCircle(w * 0.64f, h * 0.66f, w * 0.09f, paint);
                        break;
                    case PHOTO: // a picture: frame, sun, hill
                        canvas.drawRoundRect(new RectF(w * 0.16f, h * 0.22f, w * 0.84f, h * 0.78f), w * 0.07f, h * 0.07f, paint);
                        canvas.drawCircle(w * 0.36f, h * 0.42f, w * 0.06f, paint);
                        p.moveTo(w * 0.18f, h * 0.72f); p.lineTo(w * 0.42f, h * 0.52f); p.lineTo(w * 0.56f, h * 0.64f); p.lineTo(w * 0.66f, h * 0.55f); p.lineTo(w * 0.82f, h * 0.72f);
                        canvas.drawPath(p, paint);
                        break;
                    case INFO: // a circle with an i
                        canvas.drawCircle(w * 0.5f, h * 0.5f, w * 0.34f, paint);
                        canvas.drawLine(w * 0.5f, h * 0.46f, w * 0.5f, h * 0.68f, paint);
                        canvas.drawLine(w * 0.5f, h * 0.31f, w * 0.5f, h * 0.32f, paint);
                        break;
                    case PAUSE:
                        canvas.drawLine(w * 0.34f, h * 0.22f, w * 0.34f, h * 0.78f, paint);
                        canvas.drawLine(w * 0.66f, h * 0.22f, w * 0.66f, h * 0.78f, paint);
                        break;
                    case DELETE:
                        canvas.drawLine(w * 0.2f, h * 0.27f, w * 0.8f, h * 0.27f, paint);
                        canvas.drawLine(w * 0.4f, h * 0.15f, w * 0.6f, h * 0.15f, paint);
                        p.moveTo(w * 0.28f, h * 0.27f); p.lineTo(w * 0.33f, h * 0.85f); p.lineTo(w * 0.67f, h * 0.85f); p.lineTo(w * 0.72f, h * 0.27f);
                        canvas.drawPath(p, paint);
                        break;
                    case REFRESH:
                        canvas.drawArc(new RectF(w * 0.2f, h * 0.2f, w * 0.8f, h * 0.8f), -40, 280, false, paint);
                        p.moveTo(w * 0.62f, h * 0.12f); p.lineTo(w * 0.8f, h * 0.27f); p.lineTo(w * 0.58f, h * 0.36f);
                        canvas.drawPath(p, paint);
                        break;
                    case BRANCH:
                        canvas.drawLine(w * 0.3f, h * 0.2f, w * 0.3f, h * 0.8f, paint);
                        p.moveTo(w * 0.3f, h * 0.55f); p.cubicTo(w * 0.3f, h * 0.3f, w * 0.72f, h * 0.45f, w * 0.72f, h * 0.2f);
                        canvas.drawPath(p, paint);
                        break;
                    case REPORT:
                        canvas.drawLine(w * 0.28f, h * 0.15f, w * 0.28f, h * 0.88f, paint);
                        p.moveTo(w * 0.28f, h * 0.2f); p.lineTo(w * 0.78f, h * 0.2f); p.lineTo(w * 0.62f, h * 0.38f); p.lineTo(w * 0.78f, h * 0.56f); p.lineTo(w * 0.28f, h * 0.56f);
                        canvas.drawPath(p, paint);
                        break;
                    case DOCUMENT:
                        p.moveTo(w * 0.28f, h * 0.15f); p.lineTo(w * 0.58f, h * 0.15f); p.lineTo(w * 0.76f, h * 0.33f); p.lineTo(w * 0.76f, h * 0.85f); p.lineTo(w * 0.28f, h * 0.85f); p.close();
                        canvas.drawPath(p, paint);
                        canvas.drawLine(w * 0.58f, h * 0.15f, w * 0.58f, h * 0.33f, paint);
                        canvas.drawLine(w * 0.58f, h * 0.33f, w * 0.76f, h * 0.33f, paint);
                        break;
                    default: // FILES: a folder
                        p.moveTo(w * 0.18f, h * 0.3f); p.lineTo(w * 0.42f, h * 0.3f); p.lineTo(w * 0.5f, h * 0.4f); p.lineTo(w * 0.82f, h * 0.4f);
                        p.lineTo(w * 0.82f, h * 0.78f); p.lineTo(w * 0.18f, h * 0.78f); p.close();
                        canvas.drawPath(p, paint);
                        break;
                }
            }
        };
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        int size = Ui.dp(context, 24);
        view.setLayoutParams(new LinearLayout.LayoutParams(size, size));
        return view;
    }

    /**
     * A clipboard drawn in lines, for the Paste button's start (owner, 12 November 2026, 6c: Paste becomes the main button and gets a clipboard icon). A Drawable so it sits inside the button; decoration only: the button's words are what is read out.
     */
    static android.graphics.drawable.Drawable clipboard(Context context, final int color) {
        final float density = context.getResources().getDisplayMetrics().density;
        final int size = Ui.dp(context, 20);
        android.graphics.drawable.Drawable drawable = new android.graphics.drawable.Drawable() {
            private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

            @Override public void draw(Canvas canvas) {
                android.graphics.Rect b = getBounds();
                float w = b.width(), h = b.height(), x = b.left, y = b.top;
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(2f * density);
                paint.setStrokeJoin(Paint.Join.ROUND);
                paint.setColor(color);
                canvas.drawRoundRect(new RectF(x + w * 0.18f, y + h * 0.14f, x + w * 0.82f, y + h * 0.94f), 2.5f * density, 2.5f * density, paint);
                paint.setStyle(Paint.Style.FILL);
                canvas.drawRoundRect(new RectF(x + w * 0.34f, y + h * 0.04f, x + w * 0.66f, y + h * 0.26f), 1.5f * density, 1.5f * density, paint);
                paint.setStyle(Paint.Style.STROKE);
                canvas.drawLine(x + w * 0.33f, y + h * 0.5f, x + w * 0.67f, y + h * 0.5f, paint);
                canvas.drawLine(x + w * 0.33f, y + h * 0.7f, x + w * 0.58f, y + h * 0.7f, paint);
            }
            @Override public void setAlpha(int alpha) { paint.setAlpha(alpha); }
            @Override public void setColorFilter(android.graphics.ColorFilter filter) { paint.setColorFilter(filter); }
            @Override public int getOpacity() { return android.graphics.PixelFormat.TRANSLUCENT; }
            @Override public int getIntrinsicWidth() { return size; }
            @Override public int getIntrinsicHeight() { return size; }
        };
        drawable.setBounds(0, 0, size, size);
        return drawable;
    }

    /** An ink check mark, the sign of the chosen row in a list. */
    static View tick(Context context, int sizeDp) {
        View view = new View(context) {
            private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

            @Override protected void onDraw(Canvas canvas) {
                float w = getWidth(), h = getHeight();
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(2.5f * getResources().getDisplayMetrics().density);
                paint.setStrokeCap(Paint.Cap.ROUND);
                paint.setStrokeJoin(Paint.Join.ROUND);
                paint.setColor(Ui.SELECTION_INK);
                Path check = new Path();
                check.moveTo(w * 0.2f, h * 0.52f);
                check.lineTo(w * 0.42f, h * 0.74f);
                check.lineTo(w * 0.8f, h * 0.28f);
                canvas.drawPath(check, paint);
            }
        };
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        int size = Ui.dp(context, sizeDp);
        view.setLayoutParams(new LinearLayout.LayoutParams(size, size));
        return view;
    }

    private static final class Badge extends View {
        private final State state;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

        Badge(Context context, State state) { super(context); this.state = state; }

        @Override protected void onDraw(Canvas canvas) {
            float density = getResources().getDisplayMetrics().density, w = getWidth(), h = getHeight(), stroke = 2f * density;
            if (state == State.SIGNED_IN) {
                paint.setStyle(Paint.Style.FILL);
                paint.setColor(Ui.GOOD);
                canvas.drawCircle(w / 2f, h / 2f, Math.min(w, h) / 2f, paint);
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(stroke);
                paint.setStrokeCap(Paint.Cap.ROUND);
                paint.setStrokeJoin(Paint.Join.ROUND);
                paint.setColor(Color.WHITE);
                Path check = new Path();
                check.moveTo(w * 0.27f, h * 0.52f);
                check.lineTo(w * 0.44f, h * 0.68f);
                check.lineTo(w * 0.74f, h * 0.34f);
                canvas.drawPath(check, paint);
                return;
            }
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(stroke);
            paint.setColor(Ui.BORDER_STRONG);
            paint.setPathEffect(state == State.NOT_CONFIRMED ? new android.graphics.DashPathEffect(new float[] { 3f * density, 3f * density }, 0) : null);
            canvas.drawCircle(w / 2f, h / 2f, Math.min(w, h) / 2f - stroke / 2f, paint);
            paint.setPathEffect(null);
        }
    }

    /** The tile of a harness ({@code codex}, {@code claude}, {@code agy}, {@code vibe}, {@code pi}, {@code omp}); other ids get a plain neutral tile. */
    static View mark(Context context, String harness, int sizeDp) {
        Mark view = new Mark(context, harness);
        view.setContentDescription(AcpWording.harnessName(harness));
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO); // the name beside it is the label; a list row reads once
        int size = Ui.dp(context, sizeDp);
        view.setLayoutParams(new LinearLayout.LayoutParams(size, size));
        return view;
    }

    private static final class Mark extends View {
        private final String harness;
        private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG), line = new Paint(Paint.ANTI_ALIAS_FLAG), letters = new Paint(Paint.ANTI_ALIAS_FLAG);

        Mark(Context context, String harness) {
            super(context);
            this.harness = harness;
            fill.setStyle(Paint.Style.FILL);
            line.setStyle(Paint.Style.STROKE);
            letters.setTextAlign(Paint.Align.CENTER);
            letters.setTypeface(Typeface.DEFAULT_BOLD);
            // Fixed 12 dp, as before 10 November 2026 (a size proportional to the tile overflowed the hexagon and octagon in the 44 dp tiles).
            // A single sign (Pi's pi) must be as tall as the other tiles' two capitals (owner, 10 November 2026): pi is an x-height
            // glyph, so its size is measured, not guessed - the size at which the pi's ink is as tall as "CX" at 12 dp, never under 16 dp.
            DisplayMetrics metrics = context.getResources().getDisplayMetrics();
            float twelve = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, 12, metrics);
            String code = Wording.markLetters(harness);
            letters.setTextSize(code.length() == 1 ? Math.max(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, 16, metrics), capMatched(code, twelve)) : twelve);
        }

        /** The text size at which {@code sign}'s ink is as tall as the capitals of Codex's tile code at {@code capSize}: measured with this paint's font, so it holds for any system font. */
        private float capMatched(String sign, float capSize) {
            android.graphics.Rect caps = new android.graphics.Rect(), glyph = new android.graphics.Rect();
            String reference = Wording.markLetters("codex");
            letters.setTextSize(capSize);
            letters.getTextBounds(reference, 0, reference.length(), caps);
            letters.getTextBounds(sign, 0, sign.length(), glyph);
            return glyph.height() == 0 ? capSize : capSize * caps.height() / glyph.height();
        }

        // Built once per size (onSizeChanged), not per draw: the silhouette, the ring's arcs, the colours and the letters' baseline.
        private Path shape;
        private final java.util.List<Path> arcs = new java.util.ArrayList<>();
        private int[] arcColors = new int[0];
        private int tileFill, ink;
        private float baseline;
        private java.util.List<Path> wind; // Mistral Vibe's sign: a drawn wind (no Unicode wind is monochrome on Android; the emoji are colour and per-maker)

        @Override protected void onSizeChanged(int w, int h, int oldW, int oldH) {
            float density = getResources().getDisplayMetrics().density, half = density / 2f;
            RectF box = new RectF(half, half, w - half, h - half);
            shape = silhouette(box, density);
            switch (harness) {
                case "codex": tileFill = CODEX_BLACK; ink = Color.WHITE; break;
                case "claude": tileFill = CLAY; ink = Ui.TEXT; break;
                case "agy": tileFill = Ui.SURFACE; ink = Ui.TEXT; break;
                case "vibe": tileFill = MISTRAL_ORANGE; ink = Ui.TEXT; break;
                case "pi": tileFill = PI_TERRACOTTA; ink = PI_WHITE; break;
                case "omp": tileFill = OMP_BLACK; ink = OMP_MAGENTA; break;
                default: tileFill = Ui.SURFACE2; ink = Ui.TEXT; break;
            }
            arcs.clear();
            arcColors = new int[0];
            if ("agy".equals(harness)) buildRing(box, density, 3f, GOOGLE_BLUE, GOOGLE_RED, GOOGLE_YELLOW, GOOGLE_GREEN);
            if ("omp".equals(harness)) buildRing(box, density, 2f, OMP_CYAN);
            wind = "vibe".equals(harness) ? windPaths(box, density) : java.util.Collections.<Path>emptyList();
            String code = Wording.markLetters(harness);
            if (code.length() == 1) {
                // A single sign is centred on its own ink: the font's em box would put an x-height glyph like pi about 4 px low at 44 dp.
                android.graphics.Rect ink = new android.graphics.Rect();
                letters.getTextBounds(code, 0, 1, ink);
                baseline = h / 2f - (ink.top + ink.bottom) / 2f;
            } else {
                Paint.FontMetrics metrics = letters.getFontMetrics();
                baseline = h / 2f - (metrics.ascent + metrics.descent) / 2f;
            }
        }

        @Override protected void onDraw(Canvas canvas) {
            if (shape == null) return;
            float density = getResources().getDisplayMetrics().density;
            fill.setColor(tileFill);
            canvas.drawPath(shape, fill);
            if (!arcs.isEmpty()) {
                line.setStrokeWidth(ringWidth * density);
                line.setStrokeCap(Paint.Cap.BUTT);
                for (int i = 0; i < arcs.size(); i++) {
                    line.setColor(arcColors[i]);
                    canvas.drawPath(arcs.get(i), line);
                }
            }
            line.setColor(Ui.BORDER_STRONG);
            line.setStrokeWidth(density);
            canvas.drawPath(shape, line);
            if (wind != null && !wind.isEmpty()) {
                line.setColor(ink);
                line.setStrokeWidth(Math.max(1.5f, 0.08f * Math.min(getWidth(), getHeight()))); // 8 units of the 100-unit design box
                line.setStrokeCap(Paint.Cap.ROUND);
                for (Path swoosh : wind) canvas.drawPath(swoosh, line);
                return;
            }
            letters.setColor(ink);
            canvas.drawText(Wording.markLetters(harness), getWidth() / 2f, baseline, letters);
        }

        /** The mistral's sign, "hook gust": a long stroke whipping up into a big open curl, over a shorter dash. Drawn, because no Unicode wind is
         *  monochrome on Android (the emoji are colour, ignore the tile's ink and differ per phone maker). Chosen 10 November 2026 from six designs by
         *  a three-model panel (slow, Gemini Flash, critical: unanimous; the 💨 emoji placed fifth or last - a grey blob at 22 dp, lost in grayscale),
         *  then refined to the panel's notes (15% larger, heavier stroke, the curl left open, nudged up-left). Designs, renders and verdicts:
         *  private-artifacts/shields/. Coordinates are the design's 0..100 box mapped onto the tile; the stroke width is set in onDraw. */
        private static java.util.List<Path> windPaths(RectF box, float density) {
            float s = Math.min(box.width(), box.height()) / 100f, ox = box.left, oy = box.top;
            java.util.List<Path> out = new java.util.ArrayList<>();
            Path gust = new Path();
            gust.moveTo(ox + 20.7f * s, oy + 52.6f * s);
            gust.lineTo(ox + 57.5f * s, oy + 52.6f * s);
            float r = 13.8f * s, cx = ox + 57.5f * s, cy = oy + 38.8f * s;
            // from the bottom of the curl, three quarters counter-clockwise: right, top, left (Android angles: 0 east, clockwise positive)
            gust.arcTo(new RectF(cx - r, cy - r, cx + r, cy + r), 90f, -270f, false);
            out.add(gust);
            Path dash = new Path();
            dash.moveTo(ox + 27.6f * s, oy + 68.7f * s);
            dash.lineTo(ox + 48.3f * s, oy + 68.7f * s);
            out.add(dash);
            return out;
        }

        /** One silhouette per harness: Codex a square, Claude Code a pentagon, Antigravity a hexagon, Mistral Vibe a diamond, Pi a circle (owner,
         *  10 November 2026; Claude Code took Pi's pentagon), Oh My Pi an octagon. */
        private Path silhouette(RectF box, float density) {
            Path path = new Path();
            switch (harness) {
                case "codex": path.addRoundRect(box, 3 * density, 3 * density, Path.Direction.CW); return path;
                case "claude": return polygon(box, 5, -90, density);
                case "agy": return polygon(box, 6, -90 + 30, density);
                case "vibe": return polygon(box, 4, -90, density);
                case "pi": path.addOval(box, Path.Direction.CW); return path;
                case "omp": return polygon(box, 8, -90 + 22.5f, density);
                default: path.addRoundRect(box, 8 * density, 8 * density, Path.Direction.CW); return path;
            }
        }

        private Path polygon(RectF box, int sides, float startDegrees, float density) {
            float cx = box.centerX(), cy = box.centerY(), r = Math.min(box.width(), box.height()) / 2f;
            Path path = new Path();
            for (int i = 0; i < sides; i++) {
                double angle = Math.toRadians(startDegrees + 360.0 * i / sides);
                float x = (float) (cx + r * Math.cos(angle)), y = (float) (cy + r * Math.sin(angle));
                if (i == 0) path.moveTo(x, y); else path.lineTo(x, y);
            }
            path.close();
            return rounded(path, 3 * density);
        }

        private static final Paint CORNER = new Paint();
        private float ringWidth;

        private Path rounded(Path path, float radius) {
            CORNER.setPathEffect(new CornerPathEffect(radius));
            Path out = new Path();
            CORNER.getFillPath(path, out);
            return out;
        }

        /** A thin decorative ring a little inside the outline, split into equal arcs of the given colours (identity never depends on it). */
        private void buildRing(RectF box, float density, float widthDp, int... colors) {
            float inset = (widthDp / 2f + 3f) * density;
            RectF inner = new RectF(box.left + inset, box.top + inset, box.right - inset, box.bottom - inset);
            PathMeasure measure = new PathMeasure(silhouette(inner, density), true);
            float length = measure.getLength();
            ringWidth = widthDp;
            arcColors = colors;
            for (int i = 0; i < colors.length; i++) {
                Path arc = new Path();
                measure.getSegment(length * i / colors.length, length * (i + 1) / colors.length, arc, true);
                arcs.add(arc);
            }
        }
    }
}
