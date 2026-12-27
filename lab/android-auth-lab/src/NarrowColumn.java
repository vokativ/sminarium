package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.view.View;
import android.widget.LinearLayout;

/**
 * A vertical column that is never wider than a fixed maximum (R4-18, owner, 13 November 2026). Put in a ScrollView with {@code Gravity.CENTER_HORIZONTAL}, it stays one centred column on a phone on its side and on a tablet.
 */
final class NarrowColumn extends LinearLayout {
    private final int maxWidthPx;

    NarrowColumn(Context context, int maxWidthDp) {
        super(context);
        setOrientation(VERTICAL);
        maxWidthPx = Ui.dp(context, maxWidthDp);
    }

    @Override protected void onMeasure(int widthSpec, int heightSpec) {
        if (View.MeasureSpec.getMode(widthSpec) != View.MeasureSpec.UNSPECIFIED && View.MeasureSpec.getSize(widthSpec) > maxWidthPx) {
            widthSpec = View.MeasureSpec.makeMeasureSpec(maxWidthPx, View.MeasureSpec.EXACTLY);
        }
        super.onMeasure(widthSpec, heightSpec);
    }
}
