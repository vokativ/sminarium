package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.drawable.GradientDrawable;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;

/**
 * The "which agent" list of the two New task screens: agents the phone has confirmed are signed in first, then a labelled "Not sure yet" group
 * for the ones whose sign-in the phone cannot confirm (Antigravity has no status command, a Linux-mode agent has not been checked). An agent
 * that is signed out is never offered. Each row has the harness tile, the plain name, a state badge with its word, and, when chosen, a check,
 * a {@link Ui#BORDER_STRONG} outline and the {@link Ui#SELECTION_FILL} (the wash alone is not enough). The words come from the caller.
 */
final class AgentChooser {
    /** Where an agent's sign-in stands for this list: confirmed, not known (the "Not sure yet" group), or known to be signed out (listed, never chosen). */
    enum State { CONFIRMED, UNSURE, SIGNED_OUT }

    /**
     * One agent in the list. {@code id} is what the screen sends; {@code harness} picks the tile; {@code state} is the sign-in fact; {@code note}, when not
     * null, replaces the state's word (a check's result, with its age); {@code checking}: its check is running now.
     */
    static final class Entry {
        final String id, harness, name;
        final State state;
        final String note;
        final boolean checking, recheck;
        /** One more muted line under the state (a plain note about this agent), or null. */
        String line;
        /** When the agent's last task ran (issue #110), or null: a second muted line. */
        String lastTask;
        /** A button under the notes that changes a setting of this agent (Continue in the Claude app), or null. */
        String actionLabel, actionDescription;
        View.OnClickListener action;

        Entry with(String line) { this.line = line; return this; }

        Entry action(String label, String description, View.OnClickListener listener) { this.actionLabel = label; this.actionDescription = description; this.action = listener; return this; }

        Entry lastTask(String text) { this.lastTask = text; return this; }

        Entry(String id, String harness, String name, boolean confirmed) { this(id, harness, name, confirmed ? State.CONFIRMED : State.UNSURE, null, false, false); }

        /** {@code recheck}: a confirmed agent that was confirmed by a check gets its Check button too, so an old result can be asked again. */
        Entry(String id, String harness, String name, State state, String note, boolean checking, boolean recheck) {
            this.id = id; this.harness = harness; this.name = name; this.state = state; this.note = note; this.checking = checking; this.recheck = recheck;
        }

        boolean confirmed() { return state == State.CONFIRMED; }
    }

    interface Listener { void chosen(String id); }

    /** The "Check" button of a row whose sign-in is not confirmed (Linux mode: the device runs the agent's own sign-in command when asked, never by itself; also on a result that was found by an earlier check). */
    interface Checker { void check(String id); }

    private final Context context;
    private final List<Entry> entries;
    private final Listener listener;
    private final Checker checker;
    private final List<View> rows = new ArrayList<>();
    private String selected;

    private AgentChooser(Context context, List<Entry> entries, String selected, Listener listener, Checker checker) {
        this.context = context; this.entries = entries; this.selected = selected; this.listener = listener; this.checker = checker;
    }

    /** The list, with {@code selected} (an entry id) chosen; the first confirmed entry (else the first one that can be chosen) when it is not among them. */
    static LinearLayout build(Context context, List<Entry> entries, String selected, Listener listener) {
        return build(context, entries, selected, listener, null);
    }

    /** As above, with a "Check" button on every row whose sign-in is not confirmed when {@code checker} is not null. */
    static LinearLayout build(Context context, List<Entry> entries, String selected, Listener listener, Checker checker) {
        String pick = null;
        for (Entry entry : entries) if (entry.id.equals(selected) && entry.state != State.SIGNED_OUT) pick = selected;
        for (Entry entry : entries) if (pick == null && entry.confirmed()) pick = entry.id;
        for (Entry entry : entries) if (pick == null && entry.state != State.SIGNED_OUT) pick = entry.id;
        AgentChooser chooser = new AgentChooser(context, entries, pick, listener, checker);
        return chooser.view();
    }

    private LinearLayout view() {
        LinearLayout list = Ui.column(context);
        String[] headings = {null, Wording.NOT_SURE_YET, Wording.NOT_SIGNED_IN_GROUP};
        for (int pass = 0; pass < 3; pass++) {
            boolean headed = false;
            for (Entry entry : entries) {
                if (entry.state.ordinal() != pass) continue;
                if (headings[pass] != null && !headed) {
                    headed = true;
                    TextView title = Ui.text(context, headings[pass], Ui.SP_BODY, Ui.TEXT, true);
                    title.setAccessibilityHeading(true);
                    list.addView(title, Ui.wide(context, 16));
                    if (pass == 1 && checker != null) list.addView(Ui.text(context, Wording.CHECK_NOTE, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(context, 4));
                }
                list.addView(row(entry), Ui.wide(context, 8));
            }
        }
        return list;
    }

    private static String wordOf(Entry entry) {
        if (entry.note != null) return entry.note;
        return entry.state == State.CONFIRMED ? Wording.ACCOUNT_SIGNED_IN : entry.state == State.UNSURE ? Wording.ACCOUNT_NOT_CONFIRMED : Wording.ACCOUNT_SIGNED_OUT;
    }

    private View row(final Entry entry) {
        final LinearLayout row = Ui.row(context);
        final boolean chooseable = entry.state != State.SIGNED_OUT;
        row.setMinimumHeight(Ui.dp(context, 64));
        int pad = Ui.dp(context, 10);
        row.setPadding(pad, pad, pad, pad);
        row.setClickable(chooseable);
        row.setFocusable(chooseable);
        row.addView(Glyphs.mark(context, entry.harness, 44));
        LinearLayout words = Ui.column(context);
        words.setPadding(Ui.dp(context, 12), 0, Ui.dp(context, 8), 0);
        words.addView(Ui.text(context, entry.name, Ui.SP_BODY, Ui.TEXT, true));
        LinearLayout state = Ui.row(context);
        state.addView(Glyphs.badge(context, entry.state == State.CONFIRMED ? Glyphs.State.SIGNED_IN : entry.state == State.UNSURE ? Glyphs.State.NOT_CONFIRMED : Glyphs.State.NOT_SIGNED_IN, 16));
        final String word = entry.checking ? Wording.ACCOUNT_CHECKING : wordOf(entry);
        TextView said = Ui.text(context, word, Ui.SP_SECONDARY, entry.state == State.CONFIRMED ? Ui.GOOD : Ui.MUTED, false);
        said.setPadding(Ui.dp(context, 6), 0, 0, 0);
        state.addView(said);
        words.addView(state, Ui.wide(context, 2));
        if (entry.line != null) words.addView(Ui.text(context, entry.line, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(context, 2));
        if (entry.actionLabel != null) { // a setting that belongs to this agent, changed without choosing it (the tap on the rest of the card still chooses)
            android.widget.Button change = Ui.button(context, Ui.Kind.OUTLINE, entry.actionLabel, entry.action);
            change.setTextSize(13);
            if (entry.actionDescription != null) change.setContentDescription(entry.actionDescription);
            words.addView(change, new LinearLayout.LayoutParams(android.view.ViewGroup.LayoutParams.WRAP_CONTENT, android.view.ViewGroup.LayoutParams.WRAP_CONTENT));
        }
        if (entry.lastTask != null) words.addView(Ui.text(context, entry.lastTask, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(context, 2));
        row.addView(words, new LinearLayout.LayoutParams(0, android.view.ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (checker != null && !entry.checking && (entry.state != State.CONFIRMED || entry.recheck)) {
            android.widget.Button check = Ui.button(context, Ui.Kind.OUTLINE, Wording.CHECK_BUTTON, new View.OnClickListener() {
                @Override public void onClick(View view) { checker.check(entry.id); }
            });
            check.setContentDescription(Wording.checkDescription(entry.name));
            row.addView(check);
        }
        View tick = Glyphs.tick(context, 24); // the check: selection is never the wash alone
        tick.setTag("tick");
        if (chooseable) row.addView(tick);
        row.setTag(entry.id);
        if (chooseable) {
            row.setAccessibilityDelegate(new View.AccessibilityDelegate() {
                @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(RadioButton.class.getName());
                    info.setCheckable(true);
                    info.setChecked(entry.id.equals(selected));
                    info.setText(Wording.nameAndState(entry.name, word));
                }
            });
            row.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { selected = entry.id; paint(); listener.chosen(entry.id); }
            });
        } else {
            row.setContentDescription(Wording.nameAndState(entry.name, word));
        }
        rows.add(row);
        paint();
        return row;
    }

    private void paint() {
        for (View row : rows) {
            boolean on = row.getTag().equals(selected);
            GradientDrawable shape = new GradientDrawable();
            shape.setColor(on ? Ui.SELECTION_FILL : Ui.SURFACE);
            shape.setCornerRadius(Ui.dp(context, Ui.RADIUS_CARD));
            shape.setStroke(Ui.dp(context, on ? 2 : 1), Ui.BORDER_STRONG);
            row.setBackground(shape);
            View tick = row.findViewWithTag("tick");
            if (tick != null) tick.setVisibility(on ? View.VISIBLE : View.INVISIBLE);
            row.sendAccessibilityEvent(android.view.accessibility.AccessibilityEvent.TYPE_VIEW_SELECTED);
        }
    }
}
