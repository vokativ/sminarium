package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Dialog;
import android.content.DialogInterface;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * The screens of "How I like to work" ({@link Preferences}): the bottom pull-out with the switchable list (a line is edited in place; Add a
 * preference; Start again), the same pull-out read-only for one task's frozen snapshot ("Sent with this task"), the home card and the line
 * on "New task". Every line is shown and edited as literal text. Words are in {@link PreferencesWording}.
 */
final class PreferencesViews {
    private PreferencesViews() { }

    /** The editable list over the current screen; {@code changed} runs when it is closed. */
    static void edit(Activity activity, Runnable changed) { new Sheet(activity, AcpApp.preferences(activity), null, changed).show(); }

    /** What one task was sent, read-only: the frozen text, never the live list. */
    static void sent(Activity activity, String frozen) { new Sheet(activity, null, frozen, null).show(); }

    /**
     * The open state of home's Preferences row (after the first task finished well, until the user answers), or null while it is not due: what
     * the offer is and its two buttons, with no frame of its own (the row is the frame). {@code changed} runs after an answer.
     */
    static View offer(final Activity activity, final Runnable changed) {
        final Preferences prefs = AcpApp.preferences(activity);
        if (!prefs.cardVisible()) return null;
        LinearLayout box = Ui.column(activity);
        box.addView(marked(activity, PreferencesWording.PAD_CARD_BODY, Ui.SP_BODY, Ui.TEXT, false));
        LinearLayout buttons = Ui.row(activity);
        Button review = Ui.button(activity, Ui.Kind.TONAL, PreferencesWording.PAD_REVIEW, new View.OnClickListener() {
            @Override public void onClick(View view) {
                prefs.dismissCard();
                edit(activity, changed);
                changed.run();
            }
        });
        buttons.addView(review);
        buttons.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, PreferencesWording.PAD_NOT_NOW, new View.OnClickListener() {
            @Override public void onClick(View view) { prefs.dismissCard(); changed.run(); }
        }));
        box.addView(buttons, Ui.wide(activity, 8));
        return box;
    }

    /** "Your preferences are on · Edit" under the message box of New task; the words follow the list after it is edited. */
    static TextView line(final Activity activity) {
        final TextView line = Ui.text(activity, PreferencesWording.padLine(AcpApp.preferences(activity).anyOn()), Ui.SP_SECONDARY, Ui.LINK, false);
        line.setMinHeight(Ui.dp(activity, Ui.TARGET));
        line.setGravity(Gravity.CENTER_VERTICAL);
        line.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                edit(activity, new Runnable() { @Override public void run() { line.setText(PreferencesWording.padLine(AcpApp.preferences(activity).anyOn())); } });
            }
        });
        return line;
    }

    private static final class Sheet {
        private final Activity activity;
        private final Preferences prefs; // null: the read-only view of a frozen text
        private final String frozen;
        private final Runnable changed;
        private final Dialog dialog;
        private final LinearLayout body;
        /** The line being edited: its index, or {@link #ADDING}; -1 for none. */
        private int editing = -1;
        private boolean helpOpen;
        private static final int ADDING = -2;

        Sheet(Activity activity, Preferences prefs, String frozen, Runnable changed) {
            this.activity = activity; this.prefs = prefs; this.frozen = frozen; this.changed = changed;
            dialog = new Dialog(activity);
            dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
            ScrollView scroll = new ScrollView(activity);
            body = Ui.column(activity);
            int pad = Ui.dp(activity, 20);
            body.setPadding(pad, pad, pad, pad);
            scroll.addView(body);
            scroll.setBackground(top(activity));
            dialog.setContentView(scroll);
            Window window = dialog.getWindow();
            if (window != null) {
                window.setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                window.setGravity(Gravity.BOTTOM);
                window.setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(Color.TRANSPARENT));
                window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            }
            dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
                @Override public void onDismiss(DialogInterface d) { if (Sheet.this.changed != null) Sheet.this.changed.run(); }
            });
        }

        void show() { render(); dialog.show(); }

        private static GradientDrawable top(Activity activity) {
            GradientDrawable shape = new GradientDrawable();
            shape.setColor(Ui.SURFACE);
            float r = Ui.dp(activity, Ui.RADIUS_CARD + 4);
            shape.setCornerRadii(new float[] {r, r, r, r, 0, 0, 0, 0});
            return shape;
        }

        private void render() {
            body.removeAllViews();
            TextView title = Ui.text(activity, prefs == null ? AcpWording.PAD_SENT_TITLE : PreferencesWording.PAD_TITLE, Ui.SP_TITLE, Ui.TEXT, true);
            AcpViews.heading(title);
            body.addView(title);
            if (prefs == null) {
                renderSent();
            } else {
                body.addView(marked(activity, PreferencesWording.PAD_SUBTITLE, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(activity, 4));
                body.addView(Ui.text(activity, PreferencesWording.PAD_SCOPE, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(activity, 2));
                renderRules();
            }
            body.addView(Ui.button(activity, Ui.Kind.OUTLINE, PreferencesWording.PAD_CLOSE, new View.OnClickListener() { @Override public void onClick(View view) { dialog.dismiss(); } }), Ui.wide(activity, 8));
        }

        private void renderSent() {
            if (frozen == null || frozen.isEmpty()) {
                body.addView(Ui.text(activity, PreferencesWording.PAD_SENT_NONE, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(activity, 8));
                return;
            }
            for (String line : frozen.split("\n")) body.addView(literal(line, Ui.TEXT), Ui.wide(activity, 8));
            body.addView(Ui.text(activity, PreferencesWording.PAD_SENT_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(activity, 12));
            body.addView(marked(activity, PreferencesWording.PAD_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(activity, 8));
        }

        private TextView literal(String text, int color) {
            TextView view = Ui.text(activity, text, Ui.SP_BODY, color, false); // a TextView shows what it is given: no links, no imports
            view.setTextIsSelectable(false);
            return view;
        }

        private void renderRules() {
            final List<Preferences.Rule> rules = new ArrayList<>(prefs.rules());
            // R4-19: the lines in groups, each group under its own small heading; the lines keep their place in the list (the indexes below).
            for (String group : PreferencesWording.GROUPS) {
                boolean headed = false;
                for (int i = 0; i < rules.size(); i++) {
                    if (!group.equals(Preferences.group(rules.get(i).text))) continue;
                    if (!headed) {
                        TextView heading = Ui.text(activity, group, Ui.SP_SECONDARY, Ui.MUTED, true);
                        AcpViews.heading(heading);
                        body.addView(heading, Ui.wide(activity, 14));
                        headed = true;
                    }
                    ruleRow(rules.get(i), i);
                }
            }
            renderListEnd(rules);
        }

        /** One line: its switch, its words, and a chevron that says the words can be tapped to change them (R4-20). */
        private void ruleRow(final Preferences.Rule rule, final int index) {
            if (editing == index) { body.addView(editor(rule.text, index), Ui.wide(activity, 8)); return; }
            LinearLayout row = Ui.row(activity);
            row.setGravity(Gravity.CENTER_VERTICAL);
            Switch on = new Switch(activity);
            on.setChecked(rule.on);
            on.setContentDescription(PreferencesWording.PAD_SWITCH + ": " + rule.text);
            on.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
                @Override public void onCheckedChanged(CompoundButton button, boolean checked) {
                    if (checked == rule.on) return;
                    Preferences.Problem problem = prefs.toggle(index);
                    if (problem != null) problemNote(problem);
                    render();
                }
            });
            row.addView(on, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, Ui.dp(activity, Ui.TARGET)));
            TextView text = literal(rule.text, rule.on ? Ui.TEXT : Ui.MUTED);
            text.setMinHeight(Ui.dp(activity, Ui.TARGET));
            text.setGravity(Gravity.CENTER_VERTICAL);
            text.setMaxLines(2);
            text.setEllipsize(android.text.TextUtils.TruncateAt.END);
            text.setContentDescription(PreferencesWording.PAD_EDIT_DESCRIPTION + ": " + rule.text);
            View.OnClickListener edit = new View.OnClickListener() { @Override public void onClick(View view) { editing = index; render(); } };
            text.setOnClickListener(edit);
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            params.leftMargin = Ui.dp(activity, 8);
            row.addView(text, params);
            View chevron = Glyphs.icon(activity, Glyphs.Icon.CHEVRON, Ui.MUTED);
            chevron.setOnClickListener(edit);
            row.addView(chevron);
            body.addView(row, Ui.wide(activity, 4));
        }

        private void renderListEnd(List<Preferences.Rule> rules) {
            if (editing == ADDING) body.addView(editor("", ADDING), Ui.wide(activity, 8));
            int bytes = 0;
            for (Preferences.Rule rule : rules) bytes += rule.text.getBytes(StandardCharsets.UTF_8).length + 1;
            if (rules.size() >= Preferences.MAX_RULES - 2 || bytes > Preferences.MAX_BYTES * 3 / 4) {
                body.addView(Ui.text(activity, PreferencesWording.padCounter(rules.size(), bytes), Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(activity, 8));
            }
            if (editing == -1) {
                Button add = Ui.button(activity, Ui.Kind.PRIMARY, PreferencesWording.PAD_ADD, new View.OnClickListener() {
                    @Override public void onClick(View view) {
                        if (prefs.rules().size() >= Preferences.MAX_RULES) { problemNote(Preferences.Problem.TOO_MANY); return; }
                        editing = ADDING;
                        render();
                    }
                });
                body.addView(add, Ui.wide(activity, 12));
            }
            body.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, PreferencesWording.PAD_RESTART, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    new AlertDialog.Builder(activity).setMessage(PreferencesWording.PAD_RESTART_ASK)
                        .setPositiveButton(PreferencesWording.PAD_RESTART, new DialogInterface.OnClickListener() {
                            @Override public void onClick(DialogInterface d, int w) {
                                Preferences.Problem problem = prefs.restart();
                                editing = -1;
                                if (problem != null) problemNote(problem);
                                render();
                            }
                        }).setNegativeButton(Wording.CANCEL, null).show();
                }
            }), Ui.wide(activity, 4));
            body.addView(marked(activity, PreferencesWording.PAD_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(activity, 12));
            // R4-15: the rest of the old disclaimer, one tap away.
            final TextView more = Ui.text(activity, PreferencesWording.PAD_HELP_MORE, Ui.SP_SECONDARY, Ui.MUTED, false);
            more.setVisibility(helpOpen ? View.VISIBLE : View.GONE);
            if (!helpOpen) body.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, PreferencesWording.PAD_HELP_MORE_BUTTON, new View.OnClickListener() {
                @Override public void onClick(View view) { helpOpen = true; render(); }
            }), Ui.wide(activity, 2));
            body.addView(more, Ui.wide(activity, 4));
            body.addView(Ui.text(activity, PreferencesWording.PAD_WHERE, Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(activity, 12)); // R4-20: where to find them again
        }

        private void problemNote(Preferences.Problem problem) {
            android.widget.Toast.makeText(activity, PreferencesWording.padProblem(problem), android.widget.Toast.LENGTH_LONG).show();
        }

        /** One line in an edit box: Save, Remove (an existing line), Cancel. Typed text is plain text; a secret-looking line asks first. */
        private View editor(String text, final int index) {
            LinearLayout box = Ui.column(activity);
            final EditText field = new EditText(activity);
            field.setHint(PreferencesWording.PAD_ADD_HINT);
            field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
            field.setText(text);
            field.setSelection(field.getText().length());
            field.setMinLines(2);
            field.setGravity(Gravity.TOP);
            final TextView problem = Ui.text(activity, "", Ui.SP_SECONDARY, Ui.BAD, false);
            problem.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            box.addView(field);
            box.addView(problem);
            LinearLayout buttons = Ui.row(activity);
            Button save = Ui.button(activity, Ui.Kind.PRIMARY, PreferencesWording.PAD_SAVE, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    final String value = Preferences.clean(field.getText().toString());
                    if (value.isEmpty()) { problem.setText(PreferencesWording.PAD_EMPTY); return; }
                    if (value.length() > Preferences.MAX_CHARS) { problem.setText(PreferencesWording.PAD_TOO_LONG); return; }
                    if (Preferences.looksSecret(value)) {
                        new AlertDialog.Builder(activity).setMessage(PreferencesWording.PAD_SECRET_ASK)
                            .setPositiveButton(PreferencesWording.PAD_SAVE_ANYWAY, new DialogInterface.OnClickListener() {
                                @Override public void onClick(DialogInterface d, int w) { store(value, index, problem); }
                            }).setNegativeButton(Wording.CANCEL, null).show();
                        return;
                    }
                    store(value, index, problem);
                }
            });
            buttons.addView(save);
            if (index >= 0) buttons.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, PreferencesWording.PAD_REMOVE, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    Preferences.Problem result = prefs.remove(index);
                    if (result != null) { problem.setText(PreferencesWording.padProblem(result)); return; }
                    editing = -1;
                    render();
                }
            }));
            buttons.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, Wording.CANCEL, new View.OnClickListener() { @Override public void onClick(View view) { editing = -1; render(); } }));
            box.addView(buttons, Ui.wide(activity, 4));
            return box;
        }

        private void store(String value, int index, TextView problem) {
            Preferences.Problem result = index == ADDING ? prefs.add(value) : prefs.edit(index, value);
            if (result != null) { problem.setText(PreferencesWording.padProblem(result)); return; }
            editing = -1;
            render();
        }
    }

    /** A text line with Marked's mark-up (**bold**, line breaks): one idea per line, the key words bold (R6-04). */
    private static android.widget.TextView marked(Activity activity, String text, int sp, int color, boolean bold) {
        android.widget.TextView view = Ui.text(activity, "", sp, color, bold);
        view.setText(Ui.marked(text));
        return view;
    }
}
