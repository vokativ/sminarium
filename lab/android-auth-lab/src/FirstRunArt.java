package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;

/**
 * The drawn parts of the host's first run (issue #118, items R1-01 and R1-07; docs/PHONE_CLIENT.md section 6). Plain Canvas views and no
 * words of their own: every label arrives from {@link Wording}. The two-role pictures are real illustrations now ({@link Art}, docs/ART_STYLE.md),
 * and the store-link code is a real QR code ({@link QrView}, FirstRunActivity.appCode).
 * {@link StepStrip} is final: the numbered progress of the host's four steps (the current one filled, the ones done ticked, the ones to come outlined).
 */
final class FirstRunArt {
    private FirstRunArt() { }

    private static void label(Canvas canvas, Paint paint, String text, float centreX, float baseline, float maxWidth, float size) {
        paint.setTextSize(size);
        float width = paint.measureText(text);
        if (width > maxWidth) paint.setTextSize(size * maxWidth / width); // a long label shrinks rather than runs off the view
        paint.setTextAlign(Paint.Align.CENTER);
        canvas.drawText(text, centreX, baseline, paint);
    }

    /**
     * The top of a setup step: Back on the left, "Step N of 4" on the right, then the {@link StepStrip}. Words come from {@link Wording} and {@link HostWording};
     * {@code onBack} is what Back does (the previous step, #139 R5-04); null: no Back button (the last screen, where pairing is done).
     */
    static View stepHeader(Context context, int n, View.OnClickListener onBack) {
        LinearLayout holder = Ui.column(context);
        LinearLayout bar = Ui.row(context);
        if (onBack != null) {
            Button back = Ui.button(context, Ui.Kind.TEXT_ONLY, HostWording.BACK_BUTTON, onBack);
            back.setContentDescription(HostWording.BACK);
            back.setPadding(0, 0, Ui.dp(context, 16), 0); // the arrow lines up with the title below
            bar.addView(back, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        }
        bar.addView(new View(context), new LinearLayout.LayoutParams(0, 1, 1f));
        bar.addView(Ui.text(context, Wording.stepOf(n), Ui.SP_HEADING, Ui.TEXT, true));
        holder.addView(bar);
        String[] names = {Wording.STEP_NAME_1, Wording.STEP_NAME_2, Wording.STEP_NAME_3, Wording.STEP_NAME_4};
        holder.addView(new StepStrip(context, n, names), Ui.wide(context, 4));
        return holder;
    }

    /** The four steps drawn as circles on a line: done (a tick), the current one (filled), the ones to come, each with its name. */
    static final class StepStrip extends View {
        private final String[] names;
        private final int current;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG), text = new Paint(Paint.ANTI_ALIAS_FLAG);

        StepStrip(Context context, int current, String[] names) {
            super(context);
            this.current = current;
            this.names = names;
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO); // the words above it carry the state
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            setMeasuredDimension(MeasureSpec.getSize(widthSpec), Ui.dp(getContext(), 76));
        }

        @Override protected void onDraw(Canvas canvas) {
            int n = names.length;
            float w = getWidth(), slot = w / n, radius = Ui.dp(getContext(), 16), cy = radius + Ui.dp(getContext(), 4);
            float sp = getResources().getDisplayMetrics().scaledDensity;
            paint.setStrokeWidth(Ui.dp(getContext(), 3));
            for (int i = 0; i < n - 1; i++) {
                paint.setColor(i + 1 < current ? Ui.ACCENT : Ui.DECORATIVE_BORDER);
                float x = slot * (i + 0.5f);
                canvas.drawLine(x + radius, cy, x + slot - radius, cy, paint);
            }
            for (int i = 0; i < n; i++) {
                int step = i + 1;
                float x = slot * (i + 0.5f);
                paint.setStyle(Paint.Style.FILL);
                paint.setColor(step <= current ? Ui.ACCENT : Ui.SURFACE);
                canvas.drawCircle(x, cy, radius, paint);
                if (step > current) { // a step still to come: an outlined circle, so all four read as steps ("where we are", #139 R5-04)
                    paint.setStyle(Paint.Style.STROKE);
                    paint.setStrokeWidth(Ui.dp(getContext(), 2));
                    paint.setColor(Ui.BORDER_STRONG);
                    canvas.drawCircle(x, cy, radius - Ui.dp(getContext(), 1), paint);
                    paint.setStyle(Paint.Style.FILL);
                }
                text.setTextAlign(Paint.Align.CENTER);
                text.setFakeBoldText(true);
                text.setColor(step <= current ? Ui.ON_ACCENT : Ui.TEXT);
                text.setTextSize(16 * sp);
                if (step < current) { // done: a tick
                    paint.setColor(Ui.ON_ACCENT);
                    paint.setStyle(Paint.Style.STROKE);
                    Path tick = new Path();
                    tick.moveTo(x - radius * 0.45f, cy);
                    tick.lineTo(x - radius * 0.1f, cy + radius * 0.4f);
                    tick.lineTo(x + radius * 0.5f, cy - radius * 0.4f);
                    canvas.drawPath(tick, paint);
                } else {
                    canvas.drawText(Integer.toString(step), x, cy + 6 * sp, text);
                }
                text.setColor(step == current ? Ui.TEXT : Ui.MUTED);
                text.setFakeBoldText(step == current);
                label(canvas, text, names[i], x, cy + radius + 20 * sp, slot * 0.92f, 13 * sp);
            }
            paint.setStyle(Paint.Style.FILL);
        }
    }
}
