package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.Dialog;
import android.content.Context;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The "✦ Superpowers" bottom sheet (D94): holds Brain (Model + Effort), Superpowers & safety tiles
 * (Live Browser, Permissions, Claude app sync, Preferences, Extra commands, extra options), Task actions,
 * and a quiet context/usage + Report/Delete footer while leaving the top conversation header & reply visible.
 */
final class AcpSuperpowersSheet {
    static final class State {
        String harnessName, deviceName, sessionId, workDir;
        String modelLabel;
        boolean modelTappable, modelNeedsChoice;
        AcpThinking levels;
        boolean levelsEnabled;
        boolean browserAvailable, browserOpen, browserHasPage;
        boolean vibeApplies, vibeEnabled, vibeWide, vibeBlanket, vibeSome, hasMode;
        /** The broker holds a mode the agent did not confirm, other than the one shown (a refused change): the tile offers keeping the shown one. */
        boolean vibeKeep;
        String modeName;
        boolean hasContinue;
        String continueState, continueText, continueButtonLabel;
        /** True when the Claude app tile offers "Turn on" (the task is off): the tile's tap asks for exactly this state. */
        boolean continueTurnOn;
        boolean hasCommands, hasLastTurn, canBranch;
        String usageText, turnUsageText;
        List<Map<String, Object>> extraOptions = new ArrayList<>();
    }

    interface Callbacks {
        void openModelSheet();
        void chooseEffort(String value);
        void toggleBrowser();
        /** The tile named the permission it offers: {@code toWide} true is wide permission, false is asking first. */
        void setVibeWide(boolean toWide);
        /** The tile offers keeping the shown mode: said again, it replaces the pending one. */
        void keepVibeMode();
        void openModePicker();
        /** The tile named the state it offers: {@code turnOn} true is Turn on, false is Turn off. */
        void setContinue(boolean turnOn);
        void retryContinue();
        void openPreferences();
        void openCommands();
        void openOption(Map<String, Object> option);
        void openFiles();
        void openWorkspacePath();
        void branch();
        void freeUp();
        void refresh();
        void report();
        void delete();
    }

    private AcpSuperpowersSheet() { }

    static void show(Activity activity, final State st, final Callbacks cb) {
        final Dialog[] holder = new Dialog[1];

        LinearLayout sheet = Ui.column(activity);
        sheet.setBackground(AcpViews.sheetSurface(activity));
        int hPad = Ui.dp(activity, 14), tPad = Ui.dp(activity, 8), bPad = Ui.dp(activity, 10);
        sheet.setPadding(hPad, tPad, hPad, bPad);
        sheet.addView(AcpViews.sheetGrabber(activity));

        // Header
        LinearLayout top = Ui.row(activity);
        top.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout titleWrap = Ui.row(activity);
        titleWrap.setGravity(Gravity.CENTER_VERTICAL);
        titleWrap.addView(Ui.text(activity, AcpWording.SUPERPOWERS, 16, Ui.ACCENT, true));
        String meta = joinMeta(st.harnessName, st.deviceName);
        if (!meta.isEmpty()) {
            TextView sub = Ui.text(activity, " \u00b7 " + meta, 12, Ui.MUTED, false);
            sub.setMaxLines(1);
            sub.setEllipsize(android.text.TextUtils.TruncateAt.END);
            titleWrap.addView(sub);
        }
        top.addView(titleWrap, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        top.addView(AcpViews.sheetCloseButton(activity, AcpWording.SUPERPOWERS_CLOSE, new View.OnClickListener() {
            @Override public void onClick(View view) { if (holder[0] != null) holder[0].dismiss(); }
        }));
        sheet.addView(top);

        // Scrollable sheet body (~58% cap with reserve keeps dimmed chat context above and pinned footer visible in portrait & landscape)
        AcpViews.SheetScroll scroller = new AcpViews.SheetScroll(activity, 58, 220);
        LinearLayout body = Ui.column(activity);
        body.setPadding(0, Ui.dp(activity, 4), 0, Ui.dp(activity, 4));

        if (st.modelLabel != null || st.levels != null) {
            body.addView(sectionLabel(activity, AcpWording.SECTION_BRAIN));
            body.addView(buildBrainBox(activity, st, cb, holder));
        }

        // Superpowers & safety grid
        List<View> tiles = new ArrayList<>();
        if (st.browserAvailable) {
            String sub = st.browserOpen ? AcpWording.TILE_BROWSER_OPEN : st.browserHasPage ? AcpWording.TILE_BROWSER_ACTIVE : AcpWording.TILE_BROWSER_IDLE;
            tiles.add(buildTile(activity, AcpWording.TILE_BROWSER, sub, st.browserOpen || st.browserHasPage,
                AcpWording.TILE_BROWSER + ". " + sub, new Runnable() { @Override public void run() { cb.toggleBrowser(); } }, holder));
        }
        if (st.vibeApplies) {
            String cur = AcpWording.vibeState(st.vibeWide, st.vibeBlanket, st.vibeSome);
            String act = st.vibeKeep ? AcpWording.VIBE_KEEP : AcpWording.vibeSwitchLabel(st.vibeWide);
            final boolean toWide = !st.vibeWide; // what the tile says, fixed now: the mode may have changed by the time it is tapped
            final boolean keep = st.vibeKeep;
            tiles.add(buildTile(activity, AcpWording.TILE_PERMISSIONS, cur + " \u00b7 " + act, st.vibeWide, st.vibeEnabled,
                keep ? AcpWording.vibeKeepDescription(cur) : AcpWording.vibeSwitchDescription(st.vibeWide),
                new Runnable() { @Override public void run() { if (keep) cb.keepVibeMode(); else cb.setVibeWide(toWide); } }, holder));
        } else if (st.hasMode) {
            tiles.add(buildTile(activity, AcpWording.TILE_PERMISSIONS, st.modeName, false,
                AcpWording.modeChipDescription(st.modeName), new Runnable() { @Override public void run() { cb.openModePicker(); } }, holder));
        }
        if (st.hasContinue) {
            boolean lit = "connected".equals(st.continueState) || "connecting".equals(st.continueState) || "waiting".equals(st.continueState);
            boolean enabled = !"turning_off".equals(st.continueState);
            String sub = st.continueButtonLabel == null ? st.continueText : st.continueText + "\n" + st.continueButtonLabel;
            String desc = st.continueButtonLabel == null ? st.continueText : st.continueText + ". " + st.continueButtonLabel;
            final boolean turnOn = st.continueTurnOn; // what the tile says, fixed now
            tiles.add(buildTile(activity, AcpWording.TILE_CLAUDE_APP, sub, lit, enabled,
                desc, new Runnable() { @Override public void run() { cb.setContinue(turnOn); } }, holder));
        }
        tiles.add(buildTile(activity, AcpWording.PAD_SENT_TITLE, AcpWording.PREFS_SENT_LINE, false,
            AcpWording.PAD_SENT_TITLE + ". " + AcpWording.PREFS_SENT_LINE, new Runnable() { @Override public void run() { cb.openPreferences(); } }, holder));
        if (st.hasCommands) {
            tiles.add(buildTile(activity, AcpWording.TILE_COMMANDS, AcpWording.COMMANDS_EXPLAIN, false,
                AcpWording.COMMANDS_DESCRIPTION, new Runnable() { @Override public void run() { cb.openCommands(); } }, holder));
        }

        if (!tiles.isEmpty() || !st.extraOptions.isEmpty()) {
            body.addView(sectionLabel(activity, AcpWording.SECTION_SUPERPOWERS));
            addGrid(activity, body, tiles);
            if ("not_connected".equals(st.continueState)) {
                Button retry = Ui.button(activity, Ui.Kind.OUTLINE, AcpWording.CONTINUE_BUTTON_AGAIN, new View.OnClickListener() {
                    @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.retryContinue(); } }); }
                });
                body.addView(retry, Ui.wide(activity, 6));
            }
            for (final Map<String, Object> opt : st.extraOptions) {
                body.addView(buildExtraOptionRow(activity, opt, cb, holder), Ui.wide(activity, 6));
            }
        }

        // Task actions
        body.addView(sectionLabel(activity, AcpWording.SECTION_OPERATIONS));
        List<View> ops = new ArrayList<>();
        if (st.hasLastTurn) {
            ops.add(buildOpButton(activity, AcpWording.OP_FILES, AcpWording.FILES + ". " + AcpWording.FILES_LINE,
                new Runnable() { @Override public void run() { cb.openFiles(); } }, holder));
        }
        if (st.canBranch) {
            ops.add(buildOpButton(activity, AcpWording.OP_BRANCH, AcpWording.BRANCH + ". " + AcpWording.BRANCH_LINE,
                new Runnable() { @Override public void run() { cb.branch(); } }, holder));
        }
        ops.add(buildOpButton(activity, AcpWording.OP_FREE_UP, AcpWording.pauseSession(st.deviceName) + ". " + AcpWording.pauseLine(st.deviceName),
            new Runnable() { @Override public void run() { cb.freeUp(); } }, holder));
        ops.add(buildOpButton(activity, AcpWording.REFRESH_SESSION, AcpWording.REFRESH_SESSION + ". " + AcpWording.refreshLine(st.deviceName),
            new Runnable() { @Override public void run() { cb.refresh(); } }, holder));
        addGrid(activity, body, ops);

        if (st.workDir != null && !st.workDir.isEmpty()) {
            String described = AcpPaths.describe(st.workDir, st.workDir, st.sessionId);
            TextView pathRow = Ui.text(activity, AcpWording.WORKS_ROW + (described.isEmpty() ? "" : " \u00b7 " + described), 13, Ui.TEXT, false);
            pathRow.setMinHeight(Ui.dp(activity, Ui.TARGET));
            pathRow.setGravity(Gravity.CENTER_VERTICAL);
            pathRow.setPadding(Ui.dp(activity, 12), Ui.dp(activity, 8), Ui.dp(activity, 12), Ui.dp(activity, 8));
            pathRow.setBackground(AcpViews.fillStroke(activity, Ui.SURFACE2, Ui.DECORATIVE_BORDER, 10, 1));
            pathRow.setContentDescription(AcpWording.WORKS_ROW + ". " + AcpWording.worksLine(st.deviceName));
            pathRow.setClickable(true);
            pathRow.setFocusable(true);
            pathRow.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.openWorkspacePath(); } }); }
            });
            body.addView(pathRow, Ui.wide(activity, 6));
        }

        boolean hasUsage = st.usageText != null && !st.usageText.isEmpty();
        if (hasUsage) {
            body.addView(Ui.text(activity, st.usageText, 12, Ui.MUTED, false), Ui.wide(activity, 8));
        }
        if (st.turnUsageText != null && !st.turnUsageText.isEmpty()) {
            body.addView(Ui.text(activity, AcpWording.USAGE_ROW + " \u00b7 " + st.turnUsageText, 12, Ui.MUTED, false), Ui.wide(activity, hasUsage ? 2 : 8));
        }

        scroller.addView(body);
        sheet.addView(scroller, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Pinned footer: hairline + Report + Delete (always full 48 dp height, never clipped by SheetScroll)
        View line = new View(activity);
        line.setBackgroundColor(Ui.DECORATIVE_BORDER);
        line.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(activity, 1));
        lp.topMargin = Ui.dp(activity, 6);
        sheet.addView(line, lp);

        LinearLayout footerActions = Ui.row(activity);
        footerActions.setGravity(Gravity.CENTER_VERTICAL);
        Button reportBtn = Ui.button(activity, Ui.Kind.TEXT_ONLY, AcpWording.OP_REPORT, new View.OnClickListener() {
            @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.report(); } }); }
        });
        reportBtn.setTextColor(Ui.MUTED);
        reportBtn.setContentDescription(AcpWording.REPORT_SESSION);
        Button deleteBtn = Ui.button(activity, Ui.Kind.TEXT_ONLY, AcpWording.OP_DELETE, new View.OnClickListener() {
            @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.delete(); } }); }
        });
        deleteBtn.setTextColor(Ui.BAD);
        deleteBtn.setContentDescription(AcpWording.deleteSession(st.deviceName));
        footerActions.addView(reportBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        footerActions.addView(deleteBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        sheet.addView(footerActions, Ui.wide(activity, 4));
        holder[0] = AcpViews.showBottomSheet(activity, sheet, bPad);
    }

    private static View buildBrainBox(final Activity activity, final State st, final Callbacks cb, final Dialog[] holder) {
        LinearLayout brain = Ui.column(activity);
        brain.setBackground(AcpViews.fillStroke(activity, Ui.PAGE, Ui.DECORATIVE_BORDER, 12, 1));
        int pad = Ui.dp(activity, 10);
        brain.setPadding(pad, pad, pad, pad);

        if (st.modelLabel != null) {
            LinearLayout row = Ui.row(activity);
            row.setGravity(Gravity.CENTER_VERTICAL);
            TextView modelWord = Ui.text(activity, AcpWording.MODEL + ": ", 13, Ui.MUTED, false);
            TextView modelVal = Ui.text(activity, st.modelLabel, 14, st.modelNeedsChoice ? Ui.NEEDS_WORD : Ui.TEXT, true);
            modelVal.setMaxLines(1);
            modelVal.setEllipsize(android.text.TextUtils.TruncateAt.END);
            row.addView(modelWord);
            row.addView(modelVal, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

            Button change = Ui.button(activity, Ui.Kind.OUTLINE, AcpWording.CHANGE + " \u25be", new View.OnClickListener() {
                @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.openModelSheet(); } }); }
            });
            change.setTextSize(13);
            change.setEnabled(st.modelTappable);
            change.setContentDescription(AcpWording.MODEL_CHANGE_DESCRIPTION);
            row.addView(change);
            brain.addView(row);
        }

        if (st.levels != null) {
            final TextView effortLine = Ui.text(activity, effortHeadline(st.levels, st.levels.current, st.levels.isAuto), 13, Ui.TEXT, true);
            final TextView caption = Ui.text(activity, st.levels.isAuto ? AcpWording.thinkingDefaultNote() : st.levels.explain(), 11, Ui.MUTED, false);
            View pills = AcpViews.effortPills(activity, st.levels, st.levels.current, st.levels.isAuto, st.levelsEnabled, new AcpViews.EffortPick() {
                @Override public void pick(String value, int stopIndex, boolean isAuto) {
                    effortLine.setText(effortHeadline(st.levels, stopIndex, isAuto));
                    caption.setText(isAuto ? AcpWording.thinkingDefaultNote() : st.levels.explain());
                    cb.chooseEffort(value);
                }
            });
            brain.addView(effortLine, Ui.wide(activity, st.modelLabel != null ? 8 : 0));
            brain.addView(pills, Ui.wide(activity, 4));
            brain.addView(caption, Ui.wide(activity, 4));
        }
        return brain;
    }

    private static String effortHeadline(AcpThinking t, int idx, boolean isAuto) {
        if (isAuto && t.auto != null) return AcpWording.thinkingLine(t.label, t.auto.name);
        return idx < 0 ? AcpWording.thinkingLine(t.label, AcpWording.NOT_CHOSEN) : AcpWording.thinkingLine(t.label, t.longName(idx));
    }

    private static View buildTile(Context context, String title, String subtitle, boolean lit, String desc, final Runnable action, final Dialog[] holder) {
        return buildTile(context, title, subtitle, lit, true, desc, action, holder);
    }

    private static View buildTile(Context context, String title, String subtitle, boolean lit, boolean enabled, String desc, final Runnable action, final Dialog[] holder) {
        LinearLayout tile = Ui.column(context);
        tile.setMinimumHeight(Ui.dp(context, 56));
        int pad = Ui.dp(context, 10);
        tile.setPadding(pad, Ui.dp(context, 8), pad, Ui.dp(context, 8));
        int bg = !enabled ? Ui.SURFACE2 : lit ? Ui.USER_BG : Ui.PAGE;
        int stroke = !enabled ? Ui.DECORATIVE_BORDER : lit ? Ui.ACCENT : Ui.DECORATIVE_BORDER;
        tile.setBackground(AcpViews.fillStroke(context, bg, stroke, 12, enabled && lit ? 2 : 1));
        tile.addView(Ui.text(context, title, 13, enabled ? Ui.TEXT : Ui.DISABLED_INK, true));
        TextView sub = Ui.text(context, subtitle == null ? "" : subtitle, 11, !enabled ? Ui.DISABLED_INK : lit ? Ui.ACCENT : Ui.MUTED, enabled && lit);
        sub.setMaxLines(3);
        sub.setEllipsize(android.text.TextUtils.TruncateAt.END);
        tile.addView(sub, Ui.wide(context, 2));
        tile.setContentDescription(desc);
        tile.setEnabled(enabled);
        tile.setClickable(enabled);
        tile.setFocusable(true);
        if (enabled) {
            tile.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { dismissAnd(holder[0], action); }
            });
        }
        return tile;
    }

    private static View buildExtraOptionRow(Context context, final Map<String, Object> opt, final Callbacks cb, final Dialog[] holder) {
        String label = AcpValues.str(opt, "name").isEmpty() ? AcpValues.str(opt, "id") : AcpValues.str(opt, "name");
        String val = AcpModes.isBoolean(opt)
            ? (Boolean.TRUE.equals(opt.get("currentValue")) ? AcpWording.ON : AcpWording.OFF)
            : (AcpValues.str(opt, "currentValue").isEmpty() ? AcpWording.NOT_CHOSEN : AcpModes.currentName(opt));
        LinearLayout row = Ui.row(context);
        row.setMinimumHeight(Ui.dp(context, Ui.TARGET));
        int pad = Ui.dp(context, 10);
        row.setPadding(pad, Ui.dp(context, 6), pad, Ui.dp(context, 6));
        row.setBackground(AcpViews.fillStroke(context, Ui.PAGE, Ui.DECORATIVE_BORDER, 10, 1));
        row.addView(Ui.text(context, AcpWording.settingRow(label, val), 13, Ui.TEXT, true), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(Ui.text(context, "\u25be", 13, Ui.MUTED, false));
        row.setContentDescription(AcpWording.optionChipDescription(label, val));
        row.setClickable(true);
        row.setFocusable(true);
        row.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) { dismissAnd(holder[0], new Runnable() { @Override public void run() { cb.openOption(opt); } }); }
        });
        return row;
    }

    private static View buildOpButton(Context context, String label, String desc, final Runnable action, final Dialog[] holder) {
        Button b = Ui.button(context, Ui.Kind.TONAL, label, new View.OnClickListener() {
            @Override public void onClick(View view) { dismissAnd(holder[0], action); }
        });
        b.setTextSize(13);
        b.setContentDescription(desc);
        return b;
    }

    private static void addGrid(Context context, LinearLayout parent, List<View> items) {
        int gap = Ui.dp(context, 6);
        for (int i = 0; i < items.size(); i += 2) {
            LinearLayout row = Ui.row(context);
            row.setBaselineAligned(false);
            View left = items.get(i);
            LinearLayout.LayoutParams lpLeft = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
            boolean hasRight = i + 1 < items.size();
            if (hasRight) lpLeft.rightMargin = gap;
            row.addView(left, lpLeft);
            if (hasRight) {
                LinearLayout.LayoutParams lpRight = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
                row.addView(items.get(i + 1), lpRight);
            }
            parent.addView(row, Ui.wide(context, i == 0 ? 4 : 6));
        }
    }

    private static TextView sectionLabel(Context context, String label) {
        TextView view = Ui.text(context, label.toUpperCase(java.util.Locale.ROOT), 11, Ui.MUTED, true);
        view.setPadding(Ui.dp(context, 2), Ui.dp(context, 8), 0, Ui.dp(context, 2));
        return view;
    }

    private static String joinMeta(String harness, String device) {
        String h = harness == null ? "" : harness.trim();
        String d = (device == null || device.trim().isEmpty()) ? "" : device.trim();
        return h.isEmpty() ? d : d.isEmpty() ? h : h + " \u00b7 " + d;
    }

    private static void dismissAnd(Dialog dialog, Runnable action) {
        if (dialog != null) dialog.dismiss();
        action.run();
    }
}
