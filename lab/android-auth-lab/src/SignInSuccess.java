package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.drawable.GradientDrawable;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.OvershootInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The moment a sign-in has worked (#140 R6-16, owner, 20 November 2026, three times; 21 November 2026: the ring). The agent's own mark with a big green check, a headline and one line about what
 * happens next. The check pops in with a spring and two green rings spread out from it once. Nothing moves when the phone's animations are off, and
 * nothing repeats. The check always carries the words beside it (colour is never the only sign, ui palette rule): the headline is read out, the
 * decoration is not.
 */
final class SignInSuccess {
    private SignInSuccess() { }

    private static boolean animationsOff(Context context) {
        return Settings.Global.getFloat(context.getContentResolver(), Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f;
    }

    /** {@code agy}: the app cannot confirm this agent's sign-in by itself yet, so the line says a first task will. */
    static View build(Activity activity, String harness, String agentName, String device, boolean agy) {
        LinearLayout column = Ui.column(activity);
        column.setGravity(Gravity.CENTER_HORIZONTAL);
        final int heroHeight = Ui.dp(activity, 190);
        FrameLayout hero = new FrameLayout(activity);
        final boolean moves = !animationsOff(activity);
        View halo = new View(activity); // a soft green halo behind the mark: the check sits in something warm, not on a bare page
        GradientDrawable disc = new GradientDrawable();
        disc.setShape(GradientDrawable.OVAL);
        disc.setColor(Ui.GOOD_SURFACE);
        halo.setBackground(disc);
        int haloSize = Ui.dp(activity, 150);
        hero.addView(halo, new FrameLayout.LayoutParams(haloSize, haloSize, Gravity.CENTER));
        if (moves) hero.addView(new Rings(activity), new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        FrameLayout stack = new FrameLayout(activity);
        int mark = 88, badge = 46;
        stack.addView(Glyphs.mark(activity, harness, mark), new FrameLayout.LayoutParams(Ui.dp(activity, mark), Ui.dp(activity, mark), Gravity.CENTER));
        View check = Glyphs.badge(activity, Glyphs.State.SIGNED_IN, badge);
        FrameLayout.LayoutParams checkAt = new FrameLayout.LayoutParams(Ui.dp(activity, badge), Ui.dp(activity, badge), Gravity.BOTTOM | Gravity.END);
        stack.addView(check, checkAt);
        int side = Ui.dp(activity, mark + badge / 2);
        hero.addView(stack, new FrameLayout.LayoutParams(side, side, Gravity.CENTER));
        if (moves) { // the check pops in with a spring
            check.setScaleX(0f);
            check.setScaleY(0f);
            check.animate().scaleX(1f).scaleY(1f).setStartDelay(150).setDuration(520).setInterpolator(new OvershootInterpolator(3f)).start();
        }
        hero.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
        column.addView(hero, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, heroHeight));
        TextView title = Ui.text(activity, Wording.SUCCESS_TITLE, 28, Ui.GOOD, true);
        title.setGravity(Gravity.CENTER_HORIZONTAL);
        title.setAccessibilityHeading(true);
        column.addView(title, Ui.wide(activity, 4));
        TextView line = Ui.text(activity, "", 17, Ui.TEXT, false);
        line.setText(Ui.marked(Wording.successLine(agentName, device)));
        line.setGravity(Gravity.CENTER_HORIZONTAL);
        column.addView(line, Ui.wide(activity, 8));
        if (agy) {
            TextView note = Ui.text(activity, Wording.SUCCESS_AGY, Ui.SP_SECONDARY + 1, Ui.MUTED, false);
            note.setGravity(Gravity.CENTER_HORIZONTAL);
            column.addView(note, Ui.wide(activity, 8));
        }
        return column;
    }

    /** Two rings that spread out from the middle of the hero once and fade. */
    private static final class Rings extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private long start;

        Rings(Context context) {
            super(context);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(Ui.dp(context, 3));
            paint.setColor(Ui.GOOD);
        }

        @Override protected void onAttachedToWindow() {
            super.onAttachedToWindow();
            start = System.currentTimeMillis();
            invalidate();
        }

        @Override protected void onDraw(Canvas canvas) {
            long now = System.currentTimeMillis() - start;
            boolean more = false;
            float cx = getWidth() / 2f, cy = getHeight() / 2f, from = Ui.dp(getContext(), 50), to = Math.min(getWidth() / 2f, Ui.dp(getContext(), 120));
            for (int ring = 0; ring < 2; ring++) {
                float t = (now - 250 - ring * 350) / 1100f;
                if (t < 0) { more = true; continue; }
                if (t > 1) continue;
                more = true;
                float eased = 1f - (1f - t) * (1f - t);
                paint.setAlpha(Math.round(150 * (1f - t)));
                canvas.drawCircle(cx, cy, from + (to - from) * eased, paint);
            }
            if (more) postInvalidateOnAnimation();
        }
    }
}
