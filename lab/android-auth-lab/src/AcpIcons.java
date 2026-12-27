package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.view.View;

import java.util.HashMap;
import java.util.Map;

/**
 * The file-type icons (owner, 24 November 2026): outline icons from Tabler Icons, MIT licence, release v3.52.0, commit
 * 4581ad20d8d13e24f6c3be75caaea1c4ad6c4b35 ({@code icons/outline/<name>.svg}: photo, file-type-pdf, file-type-txt, file-type-docx, file-type-xls,
 * file-type-ppt, file-type-svg, file-type-zip, file-music, video, file-type-html, file-code, file-unknown). Only the path data is vendored, as strings
 * below, and drawn on a Canvas the way {@link Glyphs} draws its own icons: no image file, no SVG at run time, no AndroidX. The address, the commit, the sha256 of
 * every file and the licence text are in lab/android-auth-lab/licences/bundled.json and shown in the app's licences screen. The 24 x 24 box, 2-unit
 * round stroke and the no-fill style are the set's own.
 */
final class AcpIcons {
    private static final Map<String, String> DATA = new HashMap<>();
    private static final Map<String, Path> PATHS = new HashMap<>();

    private static void put(String id, String data) { DATA.put(id, data); }

    static {
        put("photo", "M15 8h.01 M3 6a3 3 0 0 1 3 -3h12a3 3 0 0 1 3 3v12a3 3 0 0 1 -3 3h-12a3 3 0 0 1 -3 -3v-12 M3 16l5 -5c.928 -.893 2.072 -.893 3 0l5 5 M14 14l1 -1c.928 -.893 2.072 -.893 3 0l3 3");
        put("pdf", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M5 18h1.5a1.5 1.5 0 0 0 0 -3h-1.5v6 M17 18h2 M20 15h-3v6 M11 15v6h1a2 2 0 0 0 2 -2v-2a2 2 0 0 0 -2 -2h-1");
        put("txt", "M14 3v4a1 1 0 0 0 1 1h4 M14 3v4a1 1 0 0 0 1 1h4 M16.5 15h3 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M4.5 15h3 M6 15v6 M18 15v6 M10 15l4 6 M10 21l4 -6");
        put("docx", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M2 15v6h1a2 2 0 0 0 2 -2v-2a2 2 0 0 0 -2 -2h-1 M17 16.5a1.5 1.5 0 0 0 -3 0v3a1.5 1.5 0 0 0 3 0 M9.5 15a1.5 1.5 0 0 1 1.5 1.5v3a1.5 1.5 0 0 1 -3 0v-3a1.5 1.5 0 0 1 1.5 -1.5 M19.5 15l3 6 M19.5 21l3 -6");
        put("xls", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M4 15l4 6 M4 21l4 -6 M17 20.25c0 .414 .336 .75 .75 .75h1.25a1 1 0 0 0 1 -1v-1a1 1 0 0 0 -1 -1h-1a1 1 0 0 1 -1 -1v-1a1 1 0 0 1 1 -1h1.25a.75 .75 0 0 1 .75 .75 M11 15v6h3");
        put("ppt", "M14 3v4a1 1 0 0 0 1 1h4 M14 3v4a1 1 0 0 0 1 1h4 M5 18h1.5a1.5 1.5 0 0 0 0 -3h-1.5v6 M11 18h1.5a1.5 1.5 0 0 0 0 -3h-1.5v6 M16.5 15h3 M18 15v6 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4");
        put("svg", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M4 20.25c0 .414 .336 .75 .75 .75h1.25a1 1 0 0 0 1 -1v-1a1 1 0 0 0 -1 -1h-1a1 1 0 0 1 -1 -1v-1a1 1 0 0 1 1 -1h1.25a.75 .75 0 0 1 .75 .75 M10 15l2 6l2 -6 M20 15h-1a2 2 0 0 0 -2 2v2a2 2 0 0 0 2 2h1v-3");
        put("zip", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M16 18h1.5a1.5 1.5 0 0 0 0 -3h-1.5v6 M12 15v6 M5 15h3l-3 6h3");
        put("music", "M14 3v4a1 1 0 0 0 1 1h4 M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2 M10 16a1 1 0 1 0 2 0a1 1 0 1 0 -2 0 M12 16l0 -5l2 1");
        put("video", "M15 10l4.553 -2.276a1 1 0 0 1 1.447 .894v6.764a1 1 0 0 1 -1.447 .894l-4.553 -2.276v-4 M3 8a2 2 0 0 1 2 -2h8a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-8a2 2 0 0 1 -2 -2l0 -8");
        put("html", "M14 3v4a1 1 0 0 0 1 1h4 M5 12v-7a2 2 0 0 1 2 -2h7l5 5v4 M2 21v-6 M5 15v6 M2 18h3 M20 15v6h2 M13 21v-6l2 3l2 -3v6 M7.5 15h3 M9 15v6");
        put("code", "M14 3v4a1 1 0 0 0 1 1h4 M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2 M10 13l-1 2l1 2 M14 13l1 2l-1 2");
        put("unknown", "M14 3v4a1 1 0 0 0 1 1h4 M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2 M12 17v.01 M12 14a1.5 1.5 0 1 0 -1.14 -2.474");
    }

    private AcpIcons() { }

    /** The icon's id is one of those {@link AcpFileTypes#iconId} returns; an unknown id draws the "unknown file" icon. */
    private static synchronized Path path(String id) {
        String key = DATA.containsKey(id) ? id : "unknown";
        Path path = PATHS.get(key);
        if (path == null) {
            final Path made = new Path();
            AcpSvgPath.parse(DATA.get(key), new AcpSvgPath.Sink() {
                @Override public void moveTo(float x, float y) { made.moveTo(x, y); }

                @Override public void lineTo(float x, float y) { made.lineTo(x, y); }

                @Override public void cubicTo(float x1, float y1, float x2, float y2, float x, float y) { made.cubicTo(x1, y1, x2, y2, x, y); }

                @Override public void close() { made.close(); }
            });
            PATHS.put(key, made);
            path = made;
        }
        return path;
    }

    /** Draws icon {@code id} into the square {@code size} pixels wide whose top left is ({@code left}, {@code top}), with {@code paint} as the ink (its style and stroke are set here). */
    static void draw(Canvas canvas, String id, float left, float top, float size, Paint paint) {
        Paint.Style style = paint.getStyle();
        float width = paint.getStrokeWidth();
        Paint.Cap cap = paint.getStrokeCap();
        Paint.Join join = paint.getStrokeJoin();
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeJoin(Paint.Join.ROUND);
        paint.setStrokeWidth(2f); // in icon units: the canvas scale below makes it 2 / 24 of the size
        canvas.save();
        canvas.translate(left, top);
        canvas.scale(size / 24f, size / 24f);
        canvas.drawPath(path(id), paint);
        canvas.restore();
        paint.setStyle(style);
        paint.setStrokeWidth(width);
        paint.setStrokeCap(cap);
        paint.setStrokeJoin(join);
    }

    /** The icon of a file's kind as a square view {@code sizeDp} wide, in {@code color}. Decoration: the name beside it is what is read out. */
    static View tile(Context context, String fileName, int sizeDp, int color) { return new Tile(context, AcpFileTypes.iconId(fileName), sizeDp, color); }

    private static final class Tile extends View {
        private final String id;
        private final int px;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

        Tile(Context context, String id, int sizeDp, int color) {
            super(context);
            this.id = id;
            this.px = Ui.dp(context, sizeDp);
            paint.setColor(color);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) { setMeasuredDimension(px, px); }

        @Override protected void onDraw(Canvas canvas) { AcpIcons.draw(canvas, id, 0, 0, px, paint); }
    }
}
