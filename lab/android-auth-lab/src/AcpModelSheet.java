package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.Dialog;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Styled Model & Thinking Effort bottom sheet (D94): grouped model cards, inline Effort scale, and per-agent default memory.
 * Works both while the agent is live and while the task is Resting (parked).
 */
final class AcpModelSheet {
    interface Callback {
        void apply(String modelValue, boolean modelChanged, String effortValue, boolean effortChanged, boolean saveAsDefault);
    }

    private AcpModelSheet() { }

    static void show(Activity activity, final String harnessId, String harnessName, Map<String, Object> modelOption,
            final AcpThinking levels, boolean resting, String savedDefaultModel, final Callback callback) {
        final List<AcpModes.Choice> choices = AcpModes.choices(modelOption);
        if (choices.isEmpty()) return;

        final String currentModel = AcpValues.str(modelOption, "currentValue");
        String initialModel = currentModel;
        boolean matched = false;
        for (AcpModes.Choice c : choices) if (c.value.equals(initialModel)) { matched = true; break; }
        if (!matched) initialModel = choices.get(0).value;

        final String[] pickedModel = { initialModel };
        final String[] pickedModelName = { nameFor(choices, initialModel) };
        final String initialEffort = levels == null ? "" : (levels.isAuto ? levels.auto.value : (levels.current >= 0 ? levels.value(levels.current) : ""));
        final String[] pickedEffort = { initialEffort };
        final boolean[] pickedEffortAuto = { levels != null && levels.isAuto };

        LinearLayout sheet = Ui.column(activity);
        sheet.setBackground(AcpViews.sheetSurface(activity));
        int hPad = Ui.dp(activity, 16), tPad = Ui.dp(activity, 10), bPad = Ui.dp(activity, 16);
        sheet.setPadding(hPad, tPad, hPad, bPad);
        sheet.addView(AcpViews.sheetGrabber(activity));

        final Dialog[] holder = new Dialog[1];

        // Header
        LinearLayout header = Ui.row(activity);
        header.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout titles = Ui.column(activity);
        TextView titleView = Ui.text(activity, AcpWording.modelSheetTitle(harnessName), Ui.SP_HEADING, Ui.TEXT, true);
        AcpViews.heading(titleView);
        titles.addView(titleView);
        TextView subView = Ui.text(activity, resting ? AcpWording.MODEL_SHEET_RESTING_SUBTITLE : AcpWording.MODEL_SHEET_SUBTITLE, Ui.SP_CAPTION, Ui.MUTED, false);
        titles.addView(subView, Ui.wide(activity, 2));
        header.addView(titles, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        header.addView(AcpViews.sheetCloseButton(activity, AcpWording.OPEN_CLOSE, new View.OnClickListener() {
            @Override public void onClick(View view) { if (holder[0] != null) holder[0].dismiss(); }
        }));
        sheet.addView(header);

        // Scrollable options + effort + default toggle (reserveDp keeps header & Apply visible on landscape phones)
        AcpViews.SheetScroll scroller = new AcpViews.SheetScroll(activity, 68, 230);
        LinearLayout body = Ui.column(activity);
        body.setPadding(0, Ui.dp(activity, 8), 0, Ui.dp(activity, 8));

        final boolean[] userTouchedDefault = { false };
        final boolean[] updatingDefault = { false };
        final CheckBox defaultBox = new CheckBox(activity);
        defaultBox.setChecked(savedDefaultModel != null && savedDefaultModel.equals(pickedModel[0]));
        defaultBox.setMinHeight(Ui.dp(activity, Ui.TARGET));
        defaultBox.setTextSize(14);
        defaultBox.setTextColor(Ui.TEXT);
        defaultBox.setText(AcpWording.modelDefaultToggle(pickedModelName[0], harnessName));
        defaultBox.setOnCheckedChangeListener(new android.widget.CompoundButton.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(android.widget.CompoundButton buttonView, boolean isChecked) {
                if (!updatingDefault[0]) userTouchedDefault[0] = true;
            }
        });

        final List<LinearLayout> cards = new ArrayList<>();
        final List<TextView> checks = new ArrayList<>();
        final String hName = harnessName;
        final Runnable refreshCards = new Runnable() {
            @Override public void run() {
                for (int i = 0; i < choices.size(); i++) {
                    boolean selected = choices.get(i).value.equals(pickedModel[0]);
                    cards.get(i).setSelected(selected);
                    cards.get(i).setBackground(AcpViews.fillStroke(cards.get(i).getContext(),
                        selected ? Ui.USER_BG : Ui.PAGE, selected ? Ui.ACCENT : Ui.DECORATIVE_BORDER, 12, selected ? 2 : 1));
                    checks.get(i).setVisibility(selected ? View.VISIBLE : View.INVISIBLE);
                }
                defaultBox.setText(AcpWording.modelDefaultToggle(pickedModelName[0], hName));
                if (!userTouchedDefault[0]) {
                    updatingDefault[0] = true;
                    defaultBox.setChecked(savedDefaultModel != null && savedDefaultModel.equals(pickedModel[0]));
                    updatingDefault[0] = false;
                }
            }
        };

        String lastGroup = "";
        for (int i = 0; i < choices.size(); i++) {
            final AcpModes.Choice choice = choices.get(i);
            if (!choice.group.isEmpty() && !choice.group.equals(lastGroup)) {
                lastGroup = choice.group;
                TextView grp = Ui.text(activity, choice.group.toUpperCase(java.util.Locale.ROOT), 11, Ui.MUTED, true);
                grp.setPadding(Ui.dp(activity, 2), Ui.dp(activity, 8), 0, Ui.dp(activity, 2));
                body.addView(grp);
            }
            LinearLayout card = Ui.row(activity);
            card.setGravity(Gravity.CENTER_VERTICAL);
            card.setMinimumHeight(Ui.dp(activity, 52));
            int cPad = Ui.dp(activity, 12);
            card.setPadding(cPad, Ui.dp(activity, 8), cPad, Ui.dp(activity, 8));
            card.setClickable(true);
            card.setFocusable(true);

            LinearLayout words = Ui.column(activity);
            words.addView(Ui.text(activity, choice.name, 15, Ui.TEXT, true));
            if (!choice.description.isEmpty()) words.addView(Ui.text(activity, choice.description, 12, Ui.MUTED, false), Ui.wide(activity, 2));
            card.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

            TextView check = Ui.text(activity, "\u2713", 16, Ui.ACCENT, true);
            check.setPadding(Ui.dp(activity, 8), 0, 0, 0);
            check.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            card.addView(check);

            cards.add(card);
            checks.add(check);
            card.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) {
                    pickedModel[0] = choice.value;
                    pickedModelName[0] = choice.name;
                    refreshCards.run();
                }
            });
            body.addView(card, Ui.wide(activity, 6));
        }
        refreshCards.run();

        if (levels != null) {
            TextView effortLabel = Ui.text(activity, levels.label.toUpperCase(java.util.Locale.ROOT), 11, Ui.MUTED, true);
            effortLabel.setPadding(Ui.dp(activity, 2), Ui.dp(activity, 12), 0, Ui.dp(activity, 4));
            body.addView(effortLabel);
            final TextView caption = Ui.text(activity, pickedEffortAuto[0] ? AcpWording.thinkingDefaultNote() : levels.explain(), 12, Ui.MUTED, false);
            View pills = AcpViews.effortPills(activity, levels, levels.current, levels.isAuto, true, new AcpViews.EffortPick() {
                @Override public void pick(String value, int stopIndex, boolean isAuto) {
                    pickedEffort[0] = value;
                    pickedEffortAuto[0] = isAuto;
                    caption.setText(isAuto ? AcpWording.thinkingDefaultNote() : levels.explain());
                }
            });
            body.addView(pills, Ui.wide(activity, 0));
            body.addView(caption, Ui.wide(activity, 4));
        }

        if (harnessId != null && !harnessId.isEmpty()) {
            LinearLayout defaultWrap = AcpViews.panel(activity, Ui.PAGE, 8);
            defaultWrap.setBackground(AcpViews.fillStroke(activity, Ui.PAGE, Ui.DECORATIVE_BORDER, 12, 1));
            defaultWrap.addView(defaultBox);
            body.addView(defaultWrap, Ui.wide(activity, 10));
        }

        scroller.addView(body);
        sheet.addView(scroller, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        View.OnClickListener onApply = new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (holder[0] != null) holder[0].dismiss();
                boolean mChanged = !pickedModel[0].equals(currentModel);
                boolean eChanged = levels != null && !pickedEffort[0].isEmpty() && !pickedEffort[0].equals(initialEffort);
                callback.apply(pickedModel[0], mChanged, pickedEffort[0], eChanged, harnessId != null && !harnessId.isEmpty() && defaultBox.isChecked());
            }
        };
        Button apply = resting
            ? Ui.button(activity, Ui.Kind.PRIMARY, AcpWording.MODEL_SAVE_RESTING, onApply)
            : Ui.button(activity, Ui.Kind.PRIMARY, AcpWording.MODEL_APPLY, onApply);
        sheet.addView(apply, Ui.wide(activity, 10));

        holder[0] = AcpViews.showBottomSheet(activity, sheet, bPad);
    }

    private static String nameFor(List<AcpModes.Choice> choices, String value) {
        for (AcpModes.Choice c : choices) if (c.value.equals(value)) return c.name;
        return choices.get(0).name;
    }
}
