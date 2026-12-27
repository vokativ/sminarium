package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.os.Handler;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;

/**
 * The board's group and row views, shared by the board and the home screen so a task looks and acts the same in both: a search box, agent filter pills,
 * a tinted group with its band, rows with the title, the host's reason in the group's word colour, one relative time and, where the user can act, an explicit
 * button (Answer for a permission or a question), plus the shared Open/Delete menu. Muted text never sits on a band; the group's word colour does. Every
 * word is in {@link AcpWording}.
 */
final class BoardViews {
    /** What a tap on a row does; the screen that shows the rows decides. */
    interface Host {
        void open(AcpBoard.Row row);

        void menu(AcpBoard.Row row);
    }

    /** Listener notified when the search query text changes from user input. */
    interface SearchListener {
        void onQueryChanged(String query);
    }

    /** Listener notified when an agent filter chip is tapped (empty string means All). */
    interface AgentChosen {
        void onAgent(String harness);
    }

    /** Callback after deleting a session from the shared row menu. */
    interface DeleteDone {
        void onDone(String info, String error);
    }

    /** Persistent search bar wrapper with silent programmatic reset support. */
    static final class SearchBar {
        final LinearLayout view;
        final EditText input;
        final TextView clear;
        private boolean suppressing;

        SearchBar(LinearLayout view, EditText input, TextView clear) {
            this.view = view;
            this.input = input;
            this.clear = clear;
        }

        void setQuerySilent(String text) {
            suppressing = true;
            try {
                String value = text == null ? "" : text;
                input.setText(value);
                if (clear != null) clear.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
            } finally {
                suppressing = false;
            }
        }

        String query() { return input.getText() == null ? "" : input.getText().toString(); }
    }

    /** A time label that the screen refreshes every second. */
    static final class TimeView {
        final TextView view;
        final AcpBoard.Row row;

        TimeView(TextView view, AcpBoard.Row row) { this.view = view; this.row = row; }

        /** The age, set only when its words change: a setText of the same words still reports a content change to accessibility, and once a
         *  second that kept Android 11 and 12's uiautomator from ever seeing the screen idle (9 December 2026, API 30 and 31 emulators). */
        void show(long now, double skewSeconds) {
            String text = timeText(row, now, skewSeconds);
            if (!text.contentEquals(view.getText())) view.setText(text);
        }
    }

    private BoardViews() { }

    /** Builds a persistent pill search bar with clear button and IME search hide handling. */
    static SearchBar searchBar(final Activity activity, String initialQuery, final SearchListener listener) {
        LinearLayout box = Ui.row(activity);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Ui.SURFACE);
        shape.setCornerRadius(Ui.dp(activity, 24));
        shape.setStroke(Ui.dp(activity, 1), Ui.BORDER_STRONG);
        box.setBackground(shape);

        final EditText input = new EditText(activity);
        input.setHint(AcpWording.BOARD_SEARCH_HINT);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT);
        input.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        input.setTextSize(Ui.SP_BODY);
        input.setTextColor(Ui.TEXT);
        input.setHintTextColor(Ui.MUTED);
        input.setBackground(null);
        input.setMinHeight(Ui.dp(activity, Ui.TARGET));
        input.setPadding(Ui.dp(activity, 16), 0, Ui.dp(activity, 8), 0);
        input.setContentDescription(AcpWording.BOARD_SEARCH_HINT);
        if (initialQuery != null && !initialQuery.isEmpty()) input.setText(initialQuery);
        box.addView(input, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        final TextView clear = Ui.text(activity, AcpWording.BOARD_SEARCH_CLEAR_SYMBOL, 22, Ui.MUTED, false);
        clear.setGravity(Gravity.CENTER);
        clear.setMinWidth(Ui.dp(activity, Ui.TARGET));
        clear.setMinHeight(Ui.dp(activity, Ui.TARGET));
        clear.setContentDescription(AcpWording.BOARD_SEARCH_CLEAR);
        clear.setClickable(true);
        clear.setFocusable(true);
        clear.setVisibility(initialQuery == null || initialQuery.isEmpty() ? View.GONE : View.VISIBLE);
        box.addView(clear);

        final SearchBar bar = new SearchBar(box, input, clear);
        input.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) { }
            @Override public void onTextChanged(CharSequence s, int start, int before, int count) { }
            @Override public void afterTextChanged(Editable s) {
                clear.setVisibility(s.length() == 0 ? View.GONE : View.VISIBLE);
                if (!bar.suppressing && listener != null) listener.onQueryChanged(s.toString());
            }
        });
        input.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override public boolean onEditorAction(TextView view, int actionId, KeyEvent event) {
                InputMethodManager imm = (InputMethodManager) activity.getSystemService(Context.INPUT_METHOD_SERVICE);
                if (imm != null) imm.hideSoftInputFromWindow(view.getWindowToken(), 0);
                return true;
            }
        });
        clear.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                input.setText("");
            }
        });
        return bar;
    }

    /** Populates a horizontal chip row with All (N) and per-agent filter pills. */
    static void fillAgentChips(Activity activity, LinearLayout row, int totalCount, List<AcpBoard.AgentCount> agents, String selectedHarness, final AgentChosen onChosen) {
        row.removeAllViews();
        String want = selectedHarness == null ? "" : selectedHarness;
        addAgentChip(activity, row, "", AcpWording.filterAll(totalCount), want.isEmpty(), onChosen);
        boolean seenSelected = want.isEmpty();
        if (agents != null) {
            for (AcpBoard.AgentCount entry : agents) {
                boolean selected = want.equals(entry.harness);
                if (selected) seenSelected = true;
                addAgentChip(activity, row, entry.harness, AcpWording.harnessName(entry.harness), selected, onChosen);
            }
        }
        if (!seenSelected) {
            addAgentChip(activity, row, want, AcpWording.harnessName(want), true, onChosen);
        }
    }

    private static void addAgentChip(Activity activity, LinearLayout row, final String harness, String label, final boolean selected, final AgentChosen onChosen) {
        LinearLayout chip = Ui.row(activity);
        chip.setGravity(Gravity.CENTER_VERTICAL);
        chip.setSelected(selected);
        chip.setClickable(true);
        chip.setFocusable(true);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(selected ? Ui.ACCENT : Ui.SURFACE);
        shape.setCornerRadius(Ui.dp(activity, 16));
        shape.setStroke(Ui.dp(activity, 1), selected ? Ui.ACCENT : Ui.BORDER_STRONG);
        chip.setBackground(new InsetDrawable(shape, 0, Ui.dp(activity, 8), 0, Ui.dp(activity, 8)));
        chip.setMinimumHeight(Ui.dp(activity, Ui.TARGET));
        chip.setPadding(Ui.dp(activity, 14), 0, Ui.dp(activity, 14), 0);
        chip.setContentDescription(AcpWording.filterChipDescription(label, selected));
        if (!harness.isEmpty()) {
            View mark = Glyphs.mark(activity, harness, 18);
            mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            LinearLayout.LayoutParams mp = new LinearLayout.LayoutParams(Ui.dp(activity, 18), Ui.dp(activity, 18));
            mp.rightMargin = Ui.dp(activity, 6);
            chip.addView(mark, mp);
        }
        TextView text = Ui.text(activity, label, 13, selected ? Ui.ON_ACCENT : Ui.TEXT, selected);
        text.setSingleLine(true);
        chip.addView(text);
        chip.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (onChosen != null) onChosen.onAgent(selected && !harness.isEmpty() ? "" : harness);
            }
        });
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.rightMargin = Ui.dp(activity, 6);
        row.addView(chip, params);
    }

    /** Shows the shared Open / Delete menu for a conversation row, including async delete confirmation and takeover handling. */
    static void showMenu(final Activity activity, final Handler main, final ExecutorService worker,
                         final Map<String, List<Map<String, Object>>> sessions, final AcpRecords records,
                         final AcpBoard.Row row, final Runnable openRow, final DeleteDone onDone) {
        if (row.legacy) return;
        String[] items = {AcpWording.OPEN, AcpWording.deleteSession(AcpApp.deviceName(activity))};
        new AlertDialog.Builder(activity).setTitle(row.title).setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                if (which == 0) {
                    if (openRow != null) openRow.run();
                } else {
                    askDelete(activity, main, worker, sessions, records, row, onDone);
                }
            }
        }).show();
    }

    private static void askDelete(final Activity activity, final Handler main, final ExecutorService worker,
                                  final Map<String, List<Map<String, Object>>> sessions, final AcpRecords records,
                                  final AcpBoard.Row row, final DeleteDone onDone) {
        final AcpDeleteDialog dialog = AcpDeleteDialog.show(activity, false, row.harness, new AcpDeleteDialog.Chosen() {
            @Override public void delete(boolean keepHarnessCopy) {
                deleteSession(activity, main, worker, sessions, records, row, keepHarnessCopy, false, onDone);
            }
        });
        worker.submit(new Runnable() {
            @Override public void run() {
                boolean can;
                try {
                    can = AcpValues.bool(AcpValues.map(AcpApp.link(activity, row.backend).snapshot(row.id), "adapter"), "deletes_harness_copy", false);
                } catch (IOException unknown) {
                    can = false;
                }
                final boolean canAsk = can;
                main.post(new Runnable() { @Override public void run() { if (canAsk && !activity.isDestroyed()) dialog.allowHarnessCopy(); } });
            }
        });
    }

    private static void deleteSession(final Activity activity, final Handler main, final ExecutorService worker,
                                      final Map<String, List<Map<String, Object>>> sessions, final AcpRecords records,
                                      final AcpBoard.Row row, final boolean keepHarnessCopy, final boolean takeOver, final DeleteDone onDone) {
        Map<String, Object> listed = null;
        List<Map<String, Object>> list = sessions == null ? null : sessions.get(row.backend);
        if (list != null) {
            for (Map<String, Object> session : list) {
                if (row.id.equals(AcpValues.str(session, "id"))) { listed = session; break; }
            }
        }
        final Map<String, Object> gone = listed;
        worker.submit(new Runnable() {
            @Override public void run() {
                if (gone != null) AcpApp.keepLastTask(activity, row.backend, gone);
                String told = null;
                boolean controlled = false;
                try {
                    AcpLink acp = AcpApp.link(activity, row.backend);
                    Map<String, Object> answer = acp.deleteSession(row.id, keepHarnessCopy, takeOver, AcpApp.phoneName());
                    told = AcpWording.deleteResult(row.harness, AcpValues.str(answer, "harness_copy"), AcpValues.str(answer, "harness_copy_reason"), keepHarnessCopy, AcpApp.deviceName(activity));
                } catch (AcpLink.NotController other) {
                    controlled = true;
                } catch (IOException failed) {
                    told = null;
                }
                final String result = told;
                final boolean askTakeover = controlled;
                main.post(new Runnable() {
                    @Override public void run() {
                        if (askTakeover) {
                            if (!activity.isDestroyed()) {
                                new AlertDialog.Builder(activity).setTitle(row.title).setMessage(AcpWording.DELETE_NEEDS_TAKEOVER)
                                    .setPositiveButton(AcpWording.TAKE_OVER_AND_DELETE, new DialogInterface.OnClickListener() {
                                        @Override public void onClick(DialogInterface d, int w) {
                                            deleteSession(activity, main, worker, sessions, records, row, keepHarnessCopy, true, onDone);
                                        }
                                    }).setNegativeButton(Wording.CANCEL, null).show();
                            }
                            return;
                        }
                        if (result != null) {
                            if (records != null) records.forget(row.key);
                            AcpApp.dropTimeline(row.key);
                            AcpOpen.background(new Runnable() { @Override public void run() { AcpOutputsProvider.purgeSession(activity, row.backend, row.id); } });
                        }
                        if (onDone != null && !activity.isDestroyed()) onDone.onDone(result == null ? "" : result, result == null ? AcpWording.DELETE_FAILED : "");
                    }
                });
            }
        });
    }

    static String timeText(AcpBoard.Row row, long now, double skewSeconds) {
        String relative = AcpBoard.relative(AcpBoard.ageSeconds(row, now, skewSeconds));
        return row.unseen ? AcpWording.finishedAgo(relative) : relative;
    }

    private static String timeSpoken(AcpBoard.Row row, long now, double skewSeconds) {
        return AcpWording.spokenAge(AcpBoard.ageSeconds(row, now, skewSeconds), row.unseen);
    }

    /**
     * One group. {@code toggle} is what the header does when tapped (null: the group cannot be folded); {@code open} says whether the rows show.
     * The time labels of the rows are added to {@code times}. {@code tagLinux} says both backends are listed, so a row names its own.
     */
    static View group(Activity activity, AcpBoard.Group group, List<AcpBoard.Row> rows, boolean open, final Runnable toggle, boolean tagLinux, double skewSeconds, List<TimeView> times, Host host) {
        return group(activity, group, rows, open, toggle, tagLinux, false, skewSeconds, times, host);
    }

    /** As above; {@code shields} puts the agent's mark in front of each row (All tasks, when tasks of more than one agent are listed: R6-38). */
    static View group(Activity activity, AcpBoard.Group group, List<AcpBoard.Row> rows, boolean open, final Runnable toggle, boolean tagLinux, boolean shields, double skewSeconds, List<TimeView> times, Host host) {
        int tint, band, word;
        switch (group) {
            case NEEDS_YOU: tint = Ui.NEEDS_TINT; band = Ui.NEEDS_BAND; word = Ui.NEEDS_WORD; break;
            case WORKING: tint = Ui.WORKING_TINT; band = Ui.WORKING_BAND; word = Ui.WORKING_WORD; break;
            case DIDNT_FINISH: tint = Ui.DIDNT_TINT; band = Ui.DIDNT_BAND; word = Ui.DIDNT_WORD; break;
            default: tint = Ui.DONE_TINT; band = Ui.DONE_BAND; word = Ui.DONE_WORD;
        }
        LinearLayout box = Ui.column(activity);
        box.setBackground(AcpViews.fill(activity, tint, Ui.RADIUS_CARD));
        LinearLayout header = Ui.row(activity);
        header.setBackground(AcpViews.fill(activity, band, Ui.RADIUS_CARD));
        header.setMinimumHeight(Ui.dp(activity, Ui.TARGET));
        int pad = Ui.dp(activity, 14);
        header.setPadding(pad, 0, pad, 0);
        header.addView(Ui.text(activity, AcpWording.groupName(group), Ui.SP_BODY, word, true));
        header.addView(Ui.text(activity, "  " + rows.size(), Ui.SP_SECONDARY, word, true));
        View spacer = new View(activity);
        header.addView(spacer, new LinearLayout.LayoutParams(0, 1, 1f));
        if (toggle != null) header.addView(Ui.text(activity, open ? "\u25b4" : "\u25be", Ui.SP_BODY, word, true));
        header.setContentDescription(AcpWording.groupDescription(group, rows.size(), toggle != null, open));
        AcpViews.heading(header);
        if (toggle != null) {
            header.setClickable(true);
            header.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { toggle.run(); } });
        }
        box.addView(header, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        if (open) {
            boolean first = true, laneShown = false;
            for (AcpBoard.Row row : rows) {
                if (!first) {
                    View line = new View(activity);
                    line.setBackgroundColor(Ui.DECORATIVE_BORDER);
                    line.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                    box.addView(line, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1));
                }
                first = false;
                if (row.reason == AcpBoard.Reason.MAYBE_WAITING && !laneShown) { // the tier 2 sub-lane of Needs you (only with the promotion switch on): its own label, below the rows that asked
                    laneShown = true;
                    TextView lane = Ui.text(activity, AcpWording.ASKS_LANE, Ui.SP_SECONDARY, word, true);
                    lane.setPadding(pad, Ui.dp(activity, 10), pad, Ui.dp(activity, 2));
                    AcpViews.heading(lane);
                    box.addView(lane);
                }
                box.addView(row(activity, row, word, tagLinux, shields, skewSeconds, times, host));
            }
        }
        return box;
    }

    private static View row(Activity activity, final AcpBoard.Row row, int word, boolean tagLinux, boolean shield, double skewSeconds, List<TimeView> times, final Host host) {
        LinearLayout line = Ui.row(activity);
        line.setMinimumHeight(Ui.dp(activity, 56));
        int pad = Ui.dp(activity, 14);
        line.setPadding(pad / 2, pad / 2, pad, pad / 2);
        FrameLayout gutter = new FrameLayout(activity);
        View dot = null;
        if (row.unseen) dot = AcpViews.dot(activity, Ui.DONE_WORD, AcpWording.UNOPENED, false);
        else if (row.group == AcpBoard.Group.WORKING && row.running) dot = AcpViews.dot(activity, Ui.WORKING_WORD, AcpWording.RUNNING_MARK, true);
        if (dot != null) gutter.addView(dot, new FrameLayout.LayoutParams(Ui.dp(activity, 12), Ui.dp(activity, 12), Gravity.CENTER));
        gutter.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
        line.addView(gutter, new LinearLayout.LayoutParams(Ui.dp(activity, 22), ViewGroup.LayoutParams.WRAP_CONTENT));
        if (shield && !row.harness.isEmpty()) { // which agent has this task, at a glance; a reader hears it in the row's description
            View mark = Glyphs.mark(activity, row.harness, 32);
            mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            LinearLayout.LayoutParams markParams = new LinearLayout.LayoutParams(Ui.dp(activity, 32), Ui.dp(activity, 32));
            markParams.rightMargin = Ui.dp(activity, 10);
            line.addView(mark, markParams);
        }
        LinearLayout middle = Ui.column(activity);
        LinearLayout first = Ui.row(activity);
        first.setGravity(Gravity.TOP);
        TextView title = Ui.text(activity, row.title, Ui.SP_BODY, Ui.TEXT, true);
        title.setMaxLines(3);
        first.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        // The time is on a tinted row, not on a band: muted is allowed here, but an unopened result is ink and bold.
        TextView time = Ui.text(activity, "", 13, row.unseen ? Ui.TEXT : Ui.MUTED, row.unseen);
        time.setPadding(Ui.dp(activity, 8), 0, 0, 0);
        times.add(new TimeView(time, row));
        first.addView(time);
        middle.addView(first);
        String reason = AcpWording.reason(row.reason, AcpWording.harnessName(row.harness), row.detail, AcpApp.deviceName(activity));
        if (tagLinux && AcpLink.VM.equals(row.backend)) reason = reason.isEmpty() ? AcpWording.LINUX_MODE_TAG : reason + " \u00b7 " + AcpWording.LINUX_MODE_TAG; // both backends listed: say which one this is
        if (row.waiting > 0) reason = reason.isEmpty() ? AcpWording.waiting(row.waiting) : reason + " \u00b7 " + AcpWording.waiting(row.waiting);
        String action = AcpWording.rowAction(row.reason);
        boolean button = row.group == AcpBoard.Group.NEEDS_YOU && !action.isEmpty();
        if (!reason.isEmpty() || button) {
            LinearLayout second = Ui.row(activity);
            int reasonInk = row.group == AcpBoard.Group.DIDNT_FINISH ? Ui.DIDNT_WORD : row.group == AcpBoard.Group.NEEDS_YOU ? Ui.NEEDS_WORD : Ui.MUTED;
            TextView why = Ui.text(activity, reason, 13, reasonInk, false);
            second.addView(why, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            if (button) {
                Button act = Ui.button(activity, Ui.Kind.TONAL, action, new View.OnClickListener() { @Override public void onClick(View view) { host.open(row); } });
                second.addView(act);
            }
            middle.addView(second, Ui.wide(activity, 2));
        }
        line.addView(middle, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        line.setClickable(true);
        line.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { host.open(row); } });
        line.setOnLongClickListener(new View.OnLongClickListener() { @Override public boolean onLongClick(View view) { host.menu(row); return true; } });
        String when = timeSpoken(row, System.currentTimeMillis(), skewSeconds);
        line.setContentDescription(shield && !row.harness.isEmpty() ? AcpWording.rowDescription(row.title, AcpWording.harnessName(row.harness), AcpWording.groupName(row.group), reason, when, row.unseen)
            : AcpWording.rowDescription(row.title, AcpWording.groupName(row.group), reason, when, row.unseen));
        return line;
    }
}
