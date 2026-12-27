package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.List;
import java.util.Set;

/**
 * How the Away from home guide looks, for both devices ({@link AwayActivity} on the phone, {@link AwayHostGuide} on the spare device): {@link #list} is one
 * scrolling checklist of numbered cards, done steps folded to a line (owner, 21 November 2026). The words are in {@link AwayWording}; the order and state
 * of the steps in {@link AwayGuide}.
 */
final class AwayGuideViews {
    private AwayGuideViews() { }

    /** One step, ready to draw: its number, its words and its content (text, picture, buttons) built by the screen. */
    static final class Panel {
        final AwayGuide.Step step;
        final int number;
        final String title, state;
        final View content;

        Panel(AwayGuide.Step step, int number, String title, String state, View content) {
            this.step = step; this.number = number; this.title = title; this.state = state; this.content = content;
        }
    }

    /** A line of text with {@code **bold**} marks applied. */
    static TextView text(Activity activity, String marked, int sp, int color) {
        TextView view = Ui.text(activity, "", sp, color, false);
        view.setText(Ui.marked(marked));
        return view;
    }

    /** Each line of {@code marked} as its own paragraph, a little apart: one idea per line. */
    static LinearLayout lines(Activity activity, String marked, int sp, int color) {
        LinearLayout box = Ui.column(activity);
        boolean first = true;
        for (String line : marked.split(AwayWording.LINE)) {
            box.addView(text(activity, line, sp, color), Ui.wide(activity, first ? 0 : 6));
            first = false;
        }
        return box;
    }

    /**
     * The intro both screens open with: what this is in four short lines, whether it passed the test, what is true right now (the phone only: {@code liveMarked}, null on the spare device),
     * the two folds (how it works; good to know) and, when the steps the app can check are done and the test has not passed, the shortcut to the test. {@code phone}: the phone's
     * wording or the spare device's ({@code device} is the paired device's name on the phone, unused on the spare device).
     */
    static LinearLayout intro(Activity activity, AwayGuideLayout layout, boolean phone, String device, String statusMarked, int statusColor, String liveMarked, int liveColor, boolean offerJump, final Runnable jump) {
        LinearLayout box = Ui.column(activity);
        box.addView(lines(activity, (phone ? AwayWording.introPhone(device) : AwayWording.INTRO_THIS_DEVICE) + AwayWording.LINE + AwayWording.INTRO_AWAY + AwayWording.LINE + AwayWording.INTRO_TAILSCALE + AwayWording.LINE + AwayWording.INTRO_BOTH,
            Ui.SP_BODY, Ui.TEXT));
        if (statusMarked != null) box.addView(text(activity, statusMarked, Ui.SP_SECONDARY, statusColor), Ui.wide(activity, 10));
        if (liveMarked != null) box.addView(text(activity, liveMarked, Ui.SP_SECONDARY, liveColor), Ui.wide(activity, 6));
        box.addView(fold(activity, AwayWording.howTitle(false), AwayWording.howTitle(true), lines(activity, AwayWording.howLines(phone, device), Ui.SP_BODY, Ui.TEXT), layout.howOpen), Ui.wide(activity, 4));
        LinearLayout good = Ui.column(activity);
        for (String line : new String[] {AwayWording.GOOD_ONE_VPN, AwayWording.GOOD_CONNECTION_REQUEST, AwayWording.GOOD_NOTIFICATIONS, AwayWording.GOOD_COMPANY}) {
            good.addView(text(activity, line, Ui.SP_BODY, Ui.TEXT), Ui.wide(activity, 8));
        }
        box.addView(fold(activity, AwayWording.goodTitle(false), AwayWording.goodTitle(true), good, layout.goodOpen));
        if (offerJump) {
            box.addView(Ui.button(activity, Ui.Kind.TONAL, phone ? AwayWording.JUMP_BUTTON : AwayWording.JUMP_BUTTON_LAST, new View.OnClickListener() {
                @Override public void onClick(View view) { jump.run(); }
            }), Ui.wide(activity, 8));
        }
        return box;
    }

    /** A fold: a text button that shows or hides {@code content}; {@code open[0]} keeps the state across redraws. */
    static View fold(final Activity activity, final String closedTitle, final String openTitle, final View content, final boolean[] open) {
        LinearLayout box = Ui.column(activity);
        content.setVisibility(open[0] ? View.VISIBLE : View.GONE);
        final Button toggle = Ui.button(activity, Ui.Kind.TEXT_ONLY, open[0] ? openTitle : closedTitle, null);
        toggle.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        toggle.setPadding(0, 0, Ui.dp(activity, 16), 0);
        toggle.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                open[0] = !open[0];
                content.setVisibility(open[0] ? View.VISIBLE : View.GONE);
                toggle.setText(open[0] ? openTitle : closedTitle);
            }
        });
        box.addView(toggle);
        box.addView(content);
        return box;
    }

    /** The round number of a step, or a check mark once it is done (the state is also said in words beside it, never by the mark alone). */
    static View badge(Activity activity, int number, boolean done) {
        TextView view = Ui.text(activity, done ? AwayWording.CHECK : Integer.toString(number), Ui.SP_BODY, done ? Ui.GOOD : Ui.TEXT, true);
        view.setGravity(Gravity.CENTER);
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        GradientDrawable disc = new GradientDrawable();
        disc.setShape(GradientDrawable.OVAL);
        disc.setColor(done ? Ui.GOOD_SURFACE : Ui.SURFACE2);
        view.setBackground(disc);
        return view;
    }

    private static int stateColor(AwayGuide.State state) {
        switch (state) {
            case DONE_CHECKED: return Ui.GOOD;
            case TO_DO: return Ui.TEXT;
            case SILENT: return Ui.NEEDS_WORD;
            default: return Ui.MUTED;
        }
    }

    /** The title line of a step: the badge, the title (bold), its state in words under it, and the arrow of a card that opens and closes. */
    private static LinearLayout header(Activity activity, Panel panel, boolean opened) {
        LinearLayout row = Ui.row(activity);
        row.setMinimumHeight(Ui.dp(activity, Ui.TARGET));
        row.addView(badge(activity, panel.number, panel.step.done()), new LinearLayout.LayoutParams(Ui.dp(activity, 32), Ui.dp(activity, 32)));
        LinearLayout words = Ui.column(activity);
        words.addView(Ui.text(activity, panel.title, Ui.SP_BODY, Ui.TEXT, true));
        words.addView(Ui.text(activity, panel.state, Ui.SP_SECONDARY, stateColor(panel.step.state), panel.step.state == AwayGuide.State.DONE_CHECKED), Ui.wide(activity, 1));
        LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        at.leftMargin = Ui.dp(activity, 12);
        row.addView(words, at);
        row.addView(Ui.text(activity, opened ? AwayWording.OPEN_MARK : AwayWording.CLOSED_MARK, Ui.SP_BODY, Ui.MUTED, false));
        return row;
    }

    /**
     * Every step is a numbered card, one after the other (owner, 21 November 2026). The steps in {@code open} show their content, the others only their title line and state, so
     * a step that is done costs one line; a tap on the title line calls {@code toggle} with the step. Returns the last card.
     */
    static View list(Activity activity, LinearLayout into, List<Panel> panels, Set<AwayGuide.Id> open, final Toggle toggle) {
        View last = null;
        for (final Panel panel : panels) {
            boolean opened = open.contains(panel.step.id);
            LinearLayout card = Ui.card(activity);
            LinearLayout head = header(activity, panel, opened);
            head.setClickable(true);
            head.setFocusable(true);
            head.setBackground(Ui.ripple(activity));
            head.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { toggle.toggle(panel.step.id); }
            });
            card.addView(head);
            if (opened) card.addView(panel.content, Ui.wide(activity, 8));
            into.addView(card, Ui.wide(activity, 10));
            last = card;
        }
        return last;
    }

    /** A tap on a card's title line. */
    interface Toggle {
        void toggle(AwayGuide.Id id);
    }
}
