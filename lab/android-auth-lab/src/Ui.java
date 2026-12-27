package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Small view builders shared by the phone client's screens (the app has no layout resources: the build links only the manifest).
 * They take their text from the caller and hold none of their own; the words are in {@link Wording}.
 */
final class Ui {
    // Palette C, "warm neutral + teal" (chosen by the owner on 7 November 2026). Light mode only: there is no dark theme.
    // The roles and the pairs that are allowed are in private-artifacts/ux-audit/approaches/palette/README.md "Role restrictions":
    //  - muted text never sits on a group band (use that group's word colour or ink);
    //  - teal means "primary action", never approval: success always carries a check mark and words;
    //  - amber is the "Needs you" family only, never an action colour;
    //  - an edge that identifies a control (input, outline button, selected item) is BORDER_STRONG; DECORATIVE_BORDER is for separators only;
    //  - focus is an ink ring with a surface-coloured gap; selected is SURFACE2 fill + ink check + BORDER_STRONG outline;
    //  - DISABLED_INK is for genuinely inactive controls only.
    static final int PAGE = Color.rgb(0xf8, 0xf6, 0xf1), SURFACE = Color.rgb(0xff, 0xfe, 0xfa), SURFACE2 = Color.rgb(0xee, 0xea, 0xe2),
        TEXT = Color.rgb(0x24, 0x25, 0x1f), MUTED = Color.rgb(0x62, 0x62, 0x57),
        ACCENT = Color.rgb(0x00, 0x6b, 0x63), ON_ACCENT = Color.WHITE, LINK = Color.rgb(0x07, 0x5d, 0x78),
        GOOD = Color.rgb(0x32, 0x63, 0x2e), BAD = Color.rgb(0xa8, 0x2c, 0x26),
        BORDER_STRONG = Color.rgb(0x71, 0x69, 0x5d), DECORATIVE_BORDER = Color.rgb(0xde, 0xda, 0xcf),
        CODE_BG = Color.rgb(0xee, 0xec, 0xe4), USER_BG = Color.rgb(0xe1, 0xef, 0xeb), TABLE_HEADER = Color.rgb(0xee, 0xea, 0xe2),
        TOOL_BG = Color.rgb(0xf3, 0xf1, 0xea), ADD_BG = Color.rgb(0xe7, 0xef, 0xdc), DEL_BG = Color.rgb(0xf6, 0xe3, 0xdd),
        DISABLED_INK = Color.rgb(0x91, 0x8f, 0x85), FOCUS = TEXT, SELECTION_FILL = SURFACE2, SELECTION_INK = TEXT,
        GOOD_SURFACE = Color.rgb(0xed, 0xf2, 0xe4), BAD_SURFACE = Color.rgb(0xf9, 0xeb, 0xe5),
        // The board's four groups: tint (row), band (heading), word (text on both).
        NEEDS_TINT = Color.rgb(0xff, 0xf2, 0xd8), NEEDS_BAND = Color.rgb(0xf2, 0xde, 0xaf), NEEDS_WORD = Color.rgb(0x70, 0x48, 0x00),
        WORKING_TINT = Color.rgb(0xe9, 0xef, 0xf8), WORKING_BAND = Color.rgb(0xd5, 0xe0, 0xf0), WORKING_WORD = Color.rgb(0x34, 0x54, 0x77),
        DIDNT_TINT = Color.rgb(0xf9, 0xeb, 0xe5), DIDNT_BAND = Color.rgb(0xef, 0xcf, 0xc5), DIDNT_WORD = Color.rgb(0x87, 0x33, 0x29),
        DONE_TINT = Color.rgb(0xed, 0xf2, 0xe4), DONE_BAND = Color.rgb(0xdb, 0xe5, 0xcb), DONE_WORD = Color.rgb(0x40, 0x5d, 0x2c);

    /** The type scale in sp: a screen title, a section heading, body text, secondary text and a caption. */
    static final int SP_TITLE = 24, SP_HEADING = 18, SP_BODY = 16, SP_SECONDARY = 14, SP_CAPTION = 12;
    /** Radii in dp: buttons and inputs, cards and panels. */
    static final int RADIUS_BUTTON = 14, RADIUS_CARD = 16;
    /** The smallest touch target in dp. */
    static final int TARGET = 48;

    /** Which of the four button looks: one filled primary per screen, then tonal, outline and text for the rest. */
    /** DANGER: an outline in the error red, for the one step that removes something (Sign out). */
    enum Kind { PRIMARY, TONAL, OUTLINE, TEXT_ONLY, DANGER }

    private Ui() { }

    static int dp(Context context, int value) { return Math.round(value * context.getResources().getDisplayMetrics().density); }

    /**
     * Keeps the screen out of every screenshot, screen recording, recent-apps thumbnail and cast (FLAG_SECURE): for each activity that can show a pairing offer, its QR, its short code or
     * a code being typed. Android enforces it at the compositor, so no observer of the display (adb screencap, a capture app) can hold the credential, whatever happens around the capture.
     * Call it first in onCreate, before the content is set. tests/test_phone_client_test.py checks that PairActivity and ScanActivity do, and that no other activity draws a QR.
     */
    static void secure(android.app.Activity activity) {
        activity.getWindow().setFlags(android.view.WindowManager.LayoutParams.FLAG_SECURE, android.view.WindowManager.LayoutParams.FLAG_SECURE);
    }

    /**
     * Edge-to-edge (targetSdk 35+): keeps the view's own padding and adds the system bars, the display cutout and the keyboard on top,
     * so the title is not under the status bar and the prompt box is not under the keyboard.
     */
    static void fitSystemBars(final View root) {
        // The screens are light: dark status and navigation bar icons, or the clock is white on white. Set once the view is on a window.
        root.addOnAttachStateChangeListener(new View.OnAttachStateChangeListener() {
            @Override public void onViewAttachedToWindow(View view) {
                view.getRootView().setForceDarkAllowed(false); // the whole window, its decor and background too
                if (android.os.Build.VERSION.SDK_INT < 30) { // Android 10, the client's minSdk (D24): no WindowInsetsController yet
                    View decor = view.getRootView();
                    decor.setSystemUiVisibility(decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
                    return;
                }
                android.view.WindowInsetsController controller = view.getWindowInsetsController();
                if (controller != null) {
                    int bars = android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                    controller.setSystemBarsAppearance(bars, bars);
                }
            }

            @Override public void onViewDetachedFromWindow(View view) { }
        });
        root.setBackgroundColor(PAGE);
        root.setForceDarkAllowed(false); // light mode only: a system 'force dark' must not invert the palette
        final int left = root.getPaddingLeft(), top = root.getPaddingTop(), right = root.getPaddingRight(), bottom = root.getPaddingBottom();
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override public WindowInsets onApplyWindowInsets(View view, WindowInsets insets) {
                if (android.os.Build.VERSION.SDK_INT < 30) { // Android 10: the system window insets hold the bars and the keyboard
                    Insets old = insets.getSystemWindowInsets();
                    view.setPadding(left + old.left, top + old.top, right + old.right, bottom + old.bottom);
                    return insets.consumeSystemWindowInsets();
                }
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
                view.setPadding(left + bars.left, top + bars.top, right + bars.right, bottom + Math.max(bars.bottom, keyboard.bottom));
                return WindowInsets.CONSUMED;
            }
        });
        root.requestApplyInsets();
    }

    static LinearLayout column(Context context) {
        LinearLayout column = new LinearLayout(context);
        column.setOrientation(LinearLayout.VERTICAL);
        return column;
    }

    static LinearLayout row(Context context) {
        LinearLayout row = new LinearLayout(context);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        return row;
    }

    static LinearLayout.LayoutParams wide(Context context, int topMarginDp) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.topMargin = dp(context, topMarginDp);
        return params;
    }

    /** A text line; {@code sp} is the size, {@code color} one of the constants above. */
    static TextView text(Context context, String value, int sp, int color, boolean bold) {
        TextView view = new TextView(context);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        if (bold) view.setTypeface(Typeface.DEFAULT_BOLD);
        return view;
    }

    /** Words with Marked's mark-up ({@code **bold**}, line breaks) as styled text: the marks gone, the marked parts bold (issue #125, R4-04). */
    static CharSequence marked(String value) {
        android.text.SpannableString out = new android.text.SpannableString(Marked.plain(value));
        for (int[] range : Marked.bold(value)) out.setSpan(new android.text.style.StyleSpan(Typeface.BOLD), range[0], range[1], android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        return out;
    }

    static Button button(Context context, Kind kind, String label, View.OnClickListener onClick) {
        Button button = new Button(context);
        button.setText(label);
        button.setAllCaps(false);
        button.setOnClickListener(onClick);
        button.setMinHeight(dp(context, TARGET));
        button.setMinimumHeight(dp(context, TARGET));
        button.setStateListAnimator(null);
        button.setTypeface(Typeface.DEFAULT_BOLD);
        style(context, button, kind);
        return button;
    }

    /** (Re)applies a kind's look to a button: fill, outline, text colours, the focus ring and the press ripple. */
    static void style(Context context, Button button, Kind kind) {
        boolean edged = kind == Kind.OUTLINE || kind == Kind.DANGER;
        int fill = kind == Kind.PRIMARY ? ACCENT : kind == Kind.TONAL ? SURFACE2 : edged ? SURFACE : Color.TRANSPARENT;
        int ink = kind == Kind.PRIMARY ? ON_ACCENT : kind == Kind.TEXT_ONLY ? ACCENT : kind == Kind.DANGER ? BAD : TEXT;
        button.setTextColor(new android.content.res.ColorStateList(new int[][] { { -android.R.attr.state_enabled }, {} }, new int[] { DISABLED_INK, ink }));
        GradientDrawable idle = shape(context, fill, kind == Kind.DANGER ? BAD : edged ? BORDER_STRONG : Color.TRANSPARENT, edged ? 2 : 0);
        // A disabled outline button keeps the pale edge on purpose: an inactive control is exempt from the 3:1 rule (palette README, disabledInk).
        GradientDrawable off = shape(context, kind == Kind.TEXT_ONLY ? Color.TRANSPARENT : SURFACE2, edged ? DECORATIVE_BORDER : Color.TRANSPARENT, edged ? 2 : 0);
        android.graphics.drawable.StateListDrawable states = new android.graphics.drawable.StateListDrawable();
        states.addState(new int[] { -android.R.attr.state_enabled }, off);
        states.addState(new int[] { android.R.attr.state_focused }, focusRing(context, idle));
        states.addState(new int[] {}, idle);
        GradientDrawable mask = shape(context, Color.BLACK, Color.TRANSPARENT, 0);
        int press = Color.argb(0x30, 0x24, 0x25, 0x1f);
        button.setBackground(new android.graphics.drawable.RippleDrawable(android.content.res.ColorStateList.valueOf(press), states, mask));
        int h = dp(context, 16);
        button.setPadding(h, 0, h, 0);
    }

    /** A press ripple over nothing, for a row that is tappable but not a button. */
    static android.graphics.drawable.Drawable ripple(Context context) {
        return new android.graphics.drawable.RippleDrawable(android.content.res.ColorStateList.valueOf(Color.argb(0x30, 0x24, 0x25, 0x1f)), null,
            shape(context, Color.BLACK, Color.TRANSPARENT, 0));
    }

    private static GradientDrawable shape(Context context, int fill, int stroke, int strokeDp) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(fill);
        shape.setCornerRadius(dp(context, RADIUS_BUTTON));
        if (strokeDp > 0) shape.setStroke(dp(context, strokeDp), stroke);
        return shape;
    }

    /** The focus look: the control, then an ink ring with a surface-coloured gap between them (a flush ring on teal would be 2.4:1). */
    private static android.graphics.drawable.Drawable focusRing(Context context, GradientDrawable control) {
        GradientDrawable ring = new GradientDrawable();
        ring.setColor(Color.TRANSPARENT);
        ring.setCornerRadius(dp(context, RADIUS_BUTTON));
        ring.setStroke(dp(context, 2), FOCUS);
        GradientDrawable gap = new GradientDrawable();
        gap.setColor(Color.TRANSPARENT);
        gap.setCornerRadius(dp(context, RADIUS_BUTTON - 2));
        gap.setStroke(dp(context, 2), SURFACE);
        // Inside the button's own bounds (a parent clips what is drawn outside them): ring at the edge, then the gap, then the control.
        android.graphics.drawable.LayerDrawable layers = new android.graphics.drawable.LayerDrawable(new android.graphics.drawable.Drawable[] { ring, gap, control });
        // Ring 1 dp in, gap 3 dp in, control 4 dp in: each stroke is 2 dp, so the ring (1-3 dp) is not covered by the gap (3-5 dp, under the control from 4 dp).
        layers.setLayerInset(0, dp(context, 1), dp(context, 1), dp(context, 1), dp(context, 1));
        layers.setLayerInset(1, dp(context, 3), dp(context, 3), dp(context, 3), dp(context, 3));
        layers.setLayerInset(2, dp(context, 4), dp(context, 4), dp(context, 4), dp(context, 4));
        return layers;
    }

    /** A filled circle, the connection dot. */
    static View dot(Context context, int color, String description) {
        View view = new View(context);
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        shape.setColor(color);
        view.setBackground(shape);
        view.setContentDescription(description);
        view.setLayoutParams(new LinearLayout.LayoutParams(dp(context, 14), dp(context, 14)));
        return view;
    }

    /** A rounded surface panel with a hairline edge, to hold one card. */
    static LinearLayout card(Context context) {
        LinearLayout card = column(context);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(SURFACE);
        shape.setCornerRadius(dp(context, RADIUS_CARD));
        shape.setStroke(dp(context, 1), DECORATIVE_BORDER);
        card.setBackground(shape);
        int pad = dp(context, 16);
        card.setPadding(pad, pad, pad, pad);
        return card;
    }
}
