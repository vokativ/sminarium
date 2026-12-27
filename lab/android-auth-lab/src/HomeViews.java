package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The small pieces of the phone's home that are drawn the same way more than once: a Set-up row's header, the count-and-marks line. Words are in {@link Wording}. */
final class HomeViews {
    private HomeViews() { }

    /** The widest the phone's home and Settings grow: one column, also on a phone on its side. */
    static final int MAX_WIDTH_DP = 560;

    /**
     * The header line of a Set-up row (R4-18): the name, the state in words under it, an optional mark before the arrow, and the arrow. The whole
     * header is the button. {@code state} is returned through {@code stateOut[0]} so the caller can change its words in place.
     */
    static LinearLayout rowHeader(Activity activity, String name, String state, int stateColor, boolean stateBold, View mark, View.OnClickListener tap, TextView[] stateOut) {
        LinearLayout header = Ui.row(activity);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setMinimumHeight(Ui.dp(activity, Ui.TARGET));
        LinearLayout words = Ui.column(activity);
        TextView nameView = Ui.text(activity, name, Ui.SP_BODY, Ui.TEXT, true);
        words.addView(nameView);
        TextView stateView = Ui.text(activity, state, Ui.SP_SECONDARY, stateColor, stateBold);
        words.addView(stateView, Ui.wide(activity, 1));
        header.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (mark != null) {
            ViewGroup.LayoutParams own = mark.getLayoutParams();
            LinearLayout.LayoutParams at = own == null ? new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT) : new LinearLayout.LayoutParams(own);
            at.leftMargin = Ui.dp(activity, 8);
            at.rightMargin = Ui.dp(activity, 8);
            header.addView(mark, at);
        }
        header.addView(Glyphs.icon(activity, Glyphs.Icon.CHEVRON, Ui.MUTED));
        header.setClickable(true);
        header.setFocusable(true);
        header.setBackground(Ui.ripple(activity));
        header.setOnClickListener(tap);
        if (stateOut != null) stateOut[0] = stateView;
        return header;
    }

    /** A hairline between the rows of the Set-up area, {@code topDp} below the row above it. */
    static View divider(Activity activity, int topDp) {
        View line = new View(activity);
        line.setBackgroundColor(Ui.DECORATIVE_BORDER);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, Ui.dp(activity, 1)));
        params.topMargin = Ui.dp(activity, topDp);
        line.setLayoutParams(params);
        return line;
    }

    /** A dot beside a row's state: another offer waits behind the open one. */
    static View waitingDot(Activity activity) { return Ui.dot(activity, Ui.ACCENT, Wording.OFFER_PENDING); }

    /** The amber mark of a row that needs the user now (the key-expiry reminder): a bold "!" so it is not colour alone. */
    static View needsMark(Activity activity) {
        TextView mark = Ui.text(activity, "!", Ui.SP_HEADING, Ui.NEEDS_WORD, true);
        mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        return mark;
    }

    /**
     * Two children on one line when both fit (the second after a gap, centred vertically against the first), else the second under the first: the home
     * Sign-ins row's count and the signed-in agents' marks (owner, 21 November 2026).
     */
    static final class Flow extends ViewGroup {
        private final int gap;
        private boolean together;

        Flow(Activity activity, int gap) {
            super(activity);
            this.gap = gap;
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int available = MeasureSpec.getSize(widthSpec);
            View first = getChildAt(0), second = getChildAt(1);
            first.measure(MeasureSpec.makeMeasureSpec(available, MeasureSpec.AT_MOST), MeasureSpec.UNSPECIFIED);
            boolean hasSecond = second != null && second.getVisibility() != GONE;
            if (!hasSecond) {
                together = true;
                setMeasuredDimension(first.getMeasuredWidth(), first.getMeasuredHeight());
                return;
            }
            second.measure(MeasureSpec.makeMeasureSpec(available, MeasureSpec.AT_MOST), MeasureSpec.UNSPECIFIED);
            together = first.getMeasuredWidth() + gap + second.getMeasuredWidth() <= available;
            if (together) setMeasuredDimension(first.getMeasuredWidth() + gap + second.getMeasuredWidth(), Math.max(first.getMeasuredHeight(), second.getMeasuredHeight()));
            else setMeasuredDimension(Math.max(first.getMeasuredWidth(), second.getMeasuredWidth()), first.getMeasuredHeight() + Ui.dp(getContext(), 4) + second.getMeasuredHeight());
        }

        @Override protected void onLayout(boolean changed, int l, int t, int r, int b) {
            View first = getChildAt(0), second = getChildAt(1);
            int height = b - t;
            if (together) {
                first.layout(0, (height - first.getMeasuredHeight()) / 2, first.getMeasuredWidth(), (height - first.getMeasuredHeight()) / 2 + first.getMeasuredHeight());
                if (second != null && second.getVisibility() != GONE) {
                    int left = first.getMeasuredWidth() + gap;
                    second.layout(left, (height - second.getMeasuredHeight()) / 2, left + second.getMeasuredWidth(), (height - second.getMeasuredHeight()) / 2 + second.getMeasuredHeight());
                }
            } else {
                first.layout(0, 0, first.getMeasuredWidth(), first.getMeasuredHeight());
                int top = first.getMeasuredHeight() + Ui.dp(getContext(), 4);
                second.layout(0, top, second.getMeasuredWidth(), top + second.getMeasuredHeight());
            }
        }
    }
}
