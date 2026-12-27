package com.vokativ.phoneagent.authlab;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.content.pm.PackageManager;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;

import java.io.IOException;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The spare device's main screen (note 34 sections 5.2 and 6.3 to 6.4; docs/PHONE_CLIENT.md section 6): it opens on every launch after the first run.
 * One sentence first (the verdict, in the notice's words, with one filled button only when there is a fix), then the Tasks band (three counts, no titles),
 * Phones (last contact, Unpair, Pair a phone), Sign-ins (every agent with its honest state), Staying on (Always on, Notifications, Battery and memory,
 * Screen lock) and Away from home (read only). Landscape draws two columns, portrait one. Settings and about is its own screen.
 *
 * It shows no address, port, code, task title or account name, and no green "Connected.". It reads the app's own state in this process (HostRead) every few
 * seconds while it is on screen and never polls a phone. Every word is in {@link HostWording} (or {@link Wording} where the first run shares it).
 *
 * Lab: {@code --es scene <name>} (HostScenes, adb only) draws a made-up state and changes nothing; no extra is the real thing.
 */
public final class HostActivity extends Activity {
    private static final long TICK_MILLIS = 3000;
    private static final int NOTIFICATIONS_REQUEST = 3;
    private static final int PAGE_MAX_DP = 1100;
    static final String UNPAIRED_LAST = "unpaired_last";

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private FrameLayout frame;
    private LinearLayout page;
    private SharedPreferences prefs;
    private String scene; // lab only
    private HostSnapshot shown; // what the page was drawn from
    private static final Object LIVE = new Object();
    private final List<TextView> builtLive = new ArrayList<>(); // the live texts of the page build() just made
    private List<TextView> live = new ArrayList<>(); // the live texts of the page on screen
    private String signature = "";
    private boolean reading, resumed;
    private long askedAt;
    private String alwaysOnProblem;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences(Role.PREFS, MODE_PRIVATE);
        scene = getIntent().getStringExtra("scene");
        if (scene == null && !(Role.ROLE_DEVICE.equals(prefs.getString(Role.ROLE, null)) && prefs.getInt(Role.STEP, 1) == FirstRunActivity.STEP_PAIR)) {
            // Not set up as the spare device yet (a notification tap, an old shortcut): the first run is the place for it.
            startActivity(new Intent(this, FirstRunActivity.class));
            finish();
            return;
        }
        ScrollView scroll = new ScrollView(this);
        frame = new FrameLayout(this);
        scroll.addView(frame, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        askedAt = System.currentTimeMillis();
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        if (frame == null) return;
        if (scene == null) AlwaysOn.startIfEnabled(this, "open");
        refresh();
    }

    @Override protected void onPause() {
        resumed = false;
        main.removeCallbacks(ticker);
        super.onPause();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        if (shown != null) { signature = ""; draw(shown); }
    }

    private final Runnable ticker = new Runnable() { @Override public void run() { refresh(); } };

    /** Reads the facts off the main thread, draws them when they changed, and asks again in a few seconds while the screen is on. */
    private void refresh() {
        main.removeCallbacks(ticker);
        if (reading || !resumed) return;
        reading = true;
        final Context app = getApplicationContext();
        final long asked = askedAt;
        worker.submit(new Runnable() { @Override public void run() {
            HostSnapshot read = null;
            try {
                read = scene != null ? HostScenes.make(scene, System.currentTimeMillis()) : HostRead.read(app, asked);
            } catch (RuntimeException unreadable) {
                read = null;
            }
            final HostSnapshot snapshot = read;
            main.post(new Runnable() { @Override public void run() {
                reading = false;
                if (snapshot != null && !isDestroyed()) {
                    snapshot.unpairedLast = snapshot.unpairedLast || (snapshot.phones.isEmpty() && prefs.getBoolean(UNPAIRED_LAST, false));
                    if (!snapshot.phones.isEmpty() && prefs.getBoolean(UNPAIRED_LAST, false)) prefs.edit().remove(UNPAIRED_LAST).apply();
                    draw(snapshot);
                }
                if (resumed) main.postDelayed(ticker, TICK_MILLIS);
            } });
        } });
    }

    // --- drawing ------------------------------------------------------------------------------------------------------------------------

    private boolean landscape() { return getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE; }

    /**
     * Builds the page off to the side and swaps it in only when its words changed, so a tap is never lost to a redraw that says the same. The live numbers
     * (memory, battery, "2 min ago") are not part of that comparison: a number that moves every few seconds would replace every control under the user's finger
     * (focus lost, a press on Unpair cancelled). They are copied into the page that is on screen instead, in place. The ordered phone ids are part of the
     * comparison: each Unpair button is bound to its phone's id, so a different set of phones (even with the same words) is a new page, never a reused one.
     */
    private void draw(HostSnapshot snapshot) {
        LinearLayout built = build(snapshot);
        StringBuilder key = new StringBuilder(textOf(built));
        for (PairingStore.Phone phone : snapshot.phones) key.append('#').append(phone.id);
        String text = key.toString();
        if (page != null && text.equals(signature) && live.size() == builtLive.size()) {
            for (int i = 0; i < live.size(); i++) { // the same words mean the same live views, in the same order
                TextView on = live.get(i), fresh = builtLive.get(i);
                if (!on.getText().toString().equals(fresh.getText().toString())) on.setText(fresh.getText());
                if (on.getCurrentTextColor() != fresh.getCurrentTextColor()) on.setTextColor(fresh.getCurrentTextColor());
            }
            builtLive.clear(); // the built page is dropped: its views must not stay held
            shown = snapshot;
            return;
        }
        signature = text;
        shown = snapshot;
        live = new ArrayList<>(builtLive);
        builtLive.clear();
        frame.removeAllViews();
        int max = Ui.dp(this, PAGE_MAX_DP);
        boolean capped = getResources().getDisplayMetrics().widthPixels > max;
        FrameLayout.LayoutParams params = new FrameLayout.LayoutParams(capped ? max : ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        if (capped) params.gravity = Gravity.CENTER_HORIZONTAL;
        page = built;
        frame.addView(built, params);
    }

    /** Marks a text whose words move on their own (memory, battery, a time ago): the page's key holds that it is there, not what it says; draw() updates it in place. */
    private TextView live(TextView view) {
        view.setTag(LIVE);
        builtLive.add(view);
        return view;
    }

    private static String textOf(View view) {
        StringBuilder out = new StringBuilder();
        if (view instanceof TextView) {
            if (view.getTag() == LIVE) out.append('~');
            else out.append(((TextView) view).getText());
            out.append(view instanceof Switch && ((Switch) view).isChecked() ? '1' : '0').append('|');
        }
        if (view instanceof ViewGroup) for (int i = 0; i < ((ViewGroup) view).getChildCount(); i++) out.append(textOf(((ViewGroup) view).getChildAt(i)));
        return out.toString();
    }

    private LinearLayout build(HostSnapshot s) {
        builtLive.clear();
        LinearLayout root = Ui.column(this);
        int pad = Ui.dp(this, 20);
        root.setPadding(pad, pad, pad, pad);
        HostStatus.Verdict verdict = HostStatus.verdict(s.facts);
        root.addView(header(s));
        root.addView(verdictView(s, verdict), Ui.wide(this, 12));
        root.addView(tasks(s), Ui.wide(this, 16));
        if (landscape()) {
            LinearLayout columns = new LinearLayout(this);
            columns.setOrientation(LinearLayout.HORIZONTAL);
            columns.setBaselineAligned(false);
            LinearLayout left = Ui.column(this), right = Ui.column(this);
            left.addView(phones(s), Ui.wide(this, 0));
            left.addView(signIns(s), Ui.wide(this, 16));
            right.addView(stayingOn(s, verdict), Ui.wide(this, 0));
            right.addView(away(s), Ui.wide(this, 16));
            columns.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            LinearLayout.LayoutParams rightParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            rightParams.leftMargin = Ui.dp(this, 16);
            columns.addView(right, rightParams);
            root.addView(columns, Ui.wide(this, 16));
        } else {
            root.addView(phones(s), Ui.wide(this, 16));
            root.addView(signIns(s), Ui.wide(this, 16));
            root.addView(stayingOn(s, verdict), Ui.wide(this, 16));
            root.addView(away(s), Ui.wide(this, 16));
        }
        return root;
    }

    private View header(HostSnapshot s) {
        LinearLayout row = Ui.row(this);
        TextView title = Ui.text(this, HostWording.title(s.device), 26, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        row.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        String battery = HostWording.battery(s.facts.battery, s.facts.charging);
        if (!battery.isEmpty()) {
            TextView level = live(Ui.text(this, battery, Ui.SP_SECONDARY, HostStatus.batteryLow(s.facts.battery, s.facts.charging) ? Ui.BAD : Ui.MUTED, false));
            level.setPadding(0, 0, Ui.dp(this, 8), 0);
            row.addView(level);
        }
        row.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, HostWording.SETTINGS, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(HostActivity.this, HostSettingsActivity.class)); }
        }));
        return row;
    }

    private View verdictView(HostSnapshot s, HostStatus.Verdict verdict) {
        LinearLayout card = Ui.card(this);
        LinearLayout row = Ui.row(this);
        row.setGravity(Gravity.TOP);
        row.addView(verdictMark(verdict), markParams());
        LinearLayout words = Ui.column(this);
        int level = s.facts.battery == null ? -1 : s.facts.battery;
        String headline = HostWording.verdict(verdict.kind, s.workingAgent, s.facts.needsYou == null ? 0 : s.facts.needsYou, level < 0 ? null : level, s.workingSince, ZoneId.systemDefault());
        TextView head = Ui.text(this, headline, 22, Ui.TEXT, true);
        if (verdict.kind == HostStatus.Kind.BATTERY_LOW) live(head); // "Battery is at 14 %." moves with the level
        head.setAccessibilityHeading(true);
        words.addView(head);
        String detail = HostWording.verdictDetail(verdict.kind);
        if (!detail.isEmpty()) words.addView(Ui.text(this, detail, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 4));
        String capacity = HostWording.verdictCapacity(verdict.kind, s.freeMemKb);
        if (!capacity.isEmpty()) words.addView(live(Ui.text(this, capacity, Ui.SP_SECONDARY, Ui.MUTED, false)), Ui.wide(this, 4));
        row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        card.addView(row);
        if (verdict.fix != HostStatus.Fix.NONE) {
            final HostStatus.Fix fix = verdict.fix;
            card.addView(Ui.button(this, Ui.Kind.PRIMARY, HostWording.fix(fix), new View.OnClickListener() {
                @Override public void onClick(View view) { fix(fix); }
            }), Ui.wide(this, 12));
        }
        return card;
    }

    private View verdictMark(HostStatus.Verdict verdict) {
        if (verdict.problem()) return problemMark();
        if (verdict.kind == HostStatus.Kind.READY) return Glyphs.badge(this, Glyphs.State.SIGNED_IN, 24);
        return Ui.dot(this, Ui.WORKING_WORD, ""); // working, checking, starting
    }

    private LinearLayout.LayoutParams markParams() {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(Ui.dp(this, 28), Ui.dp(this, 28));
        params.topMargin = Ui.dp(this, 2);
        params.rightMargin = Ui.dp(this, 12);
        params.gravity = Gravity.CENTER;
        return params;
    }

    /** An amber disc with a "!" in it: the shape (not the colour) says something needs a look. */
    private View problemMark() {
        TextView mark = Ui.text(this, HostWording.PROBLEM_MARK, 16, Ui.NEEDS_WORD, true);
        mark.setGravity(Gravity.CENTER);
        GradientDrawable disc = new GradientDrawable();
        disc.setShape(GradientDrawable.OVAL);
        disc.setColor(Ui.NEEDS_BAND);
        mark.setBackground(disc);
        mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        return mark;
    }

    private LinearLayout section(String heading, String count) { return section(heading, count, Ui.MUTED); }

    /** A section: a card with a heading and, right-aligned, a short count. */
    private LinearLayout section(String heading, String count, int countColor) {
        LinearLayout card = Ui.card(this);
        LinearLayout row = Ui.row(this);
        TextView title = Ui.text(this, heading, Ui.SP_HEADING, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        row.addView(title, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        if (count != null && !count.isEmpty()) { // the count takes what the heading leaves and wraps on the right, so a long one ("3 active · 2 in line · up to 3 at once") never crushes the heading
            TextView right = Ui.text(this, count, Ui.SP_SECONDARY, countColor, false);
            right.setGravity(Gravity.END);
            LinearLayout.LayoutParams rightParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            rightParams.leftMargin = Ui.dp(this, 8);
            row.addView(right, rightParams);
        }
        card.addView(row);
        return card;
    }

    /**
     * Tasks: the phone's four groups as four tiles, with the same words and the same numbers, finished tasks included (owner, 20 November 2026, #141 R7-02: the
     * card said 0 while the phone listed 5 finished ones). "Working on it" counts the ones waiting in line too, as the phone's board does.
     */
    private View tasks(HostSnapshot s) {
        HostTasks.Band band = s.band;
        LinearLayout card = section(HostWording.TASKS, HostWording.tasksCapacity(band.holdingSlot, band.inLine, s.maxTasks));
        LinearLayout tiles = new LinearLayout(this);
        tiles.setOrientation(LinearLayout.HORIZONTAL);
        tiles.setBaselineAligned(false);
        AcpBoard.Group[] groups = {AcpBoard.Group.NEEDS_YOU, AcpBoard.Group.WORKING, AcpBoard.Group.DIDNT_FINISH, AcpBoard.Group.DONE};
        Integer[] counts = {band.needsYou, band.workingOnIt(), band.didntFinish, band.done};
        for (int i = 0; i < groups.length; i++) {
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
            if (i > 0) params.leftMargin = Ui.dp(this, 8);
            tiles.addView(taskTile(groups[i], counts[i]), params);
        }
        card.addView(tiles, Ui.wide(this, 10));
        boolean unreadable = band.needsYou == null;
        String waiting = unreadable ? HostWording.TASKS_UNREADABLE : HostWording.inLineNote(band.inLine);
        if (!waiting.isEmpty()) card.addView(Ui.text(this, waiting, Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(this, 8));
        boolean mentionLinux = LinuxMode.OFFERED && HostStatus.mentionLinux(s.linuxSupported ? LinuxCapability.State.SUPPORTED : LinuxCapability.State.UNSUPPORTED, s.linuxEnrolled);
        card.addView(Ui.text(this, HostWording.taskNote(mentionLinux, band.linuxCounted), Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, waiting.isEmpty() ? 8 : 4));
        return card;
    }

    /** One group's tile: its number big, its name under it, in the board's colours for that group (the word colour is the one that may sit on the tint). */
    private View taskTile(AcpBoard.Group group, Integer count) {
        int tint, word;
        switch (group) {
            case NEEDS_YOU: tint = Ui.NEEDS_TINT; word = Ui.NEEDS_WORD; break;
            case WORKING: tint = Ui.WORKING_TINT; word = Ui.WORKING_WORD; break;
            case DIDNT_FINISH: tint = Ui.DIDNT_TINT; word = Ui.DIDNT_WORD; break;
            default: tint = Ui.DONE_TINT; word = Ui.DONE_WORD; break;
        }
        LinearLayout tile = Ui.column(this);
        tile.setGravity(Gravity.CENTER_HORIZONTAL);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(tint);
        shape.setCornerRadius(Ui.dp(this, Ui.RADIUS_BUTTON));
        tile.setBackground(shape);
        int pad = Ui.dp(this, 10);
        tile.setPadding(Ui.dp(this, 4), pad, Ui.dp(this, 4), pad);
        String label = AcpWording.groupName(group);
        tile.setContentDescription(HostWording.tileSpoken(label, count));
        TextView number = Ui.text(this, HostWording.tileNumber(count), 26, word, true);
        number.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        number.setGravity(Gravity.CENTER);
        tile.addView(number);
        TextView name = Ui.text(this, label, Ui.SP_SECONDARY, word, false);
        name.setGravity(Gravity.CENTER);
        name.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        tile.addView(name);
        return tile;
    }

    private View phones(final HostSnapshot s) {
        LinearLayout card = section(HostWording.PHONES, HostWording.phonesCount(s.phones.size()));
        if (s.unpairedLast && s.phones.isEmpty()) card.addView(Ui.text(this, HostWording.UNPAIRED_LAST, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 8));
        for (int i = 0; i < s.phones.size(); i++) {
            if (i > 0) {
                View divider = new View(this);
                divider.setBackgroundColor(Ui.DECORATIVE_BORDER);
                divider.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                LinearLayout.LayoutParams dpParams = Ui.wide(this, 8);
                dpParams.height = Math.max(1, Ui.dp(this, 1));
                card.addView(divider, dpParams);
            }
            final PairingStore.Phone phone = s.phones.get(i);
            LinearLayout row = Ui.row(this);
            LinearLayout who = Ui.column(this);
            LinearLayout nameRow = Ui.row(this);
            nameRow.addView(Ui.text(this, HostWording.phoneDisplayName(phone.name), Ui.SP_BODY, Ui.TEXT, true));
            String modelTag = HostWording.phoneModelTag(phone.name);
            if (!modelTag.isEmpty()) {
                TextView tag = Ui.text(this, modelTag, 13, Ui.MUTED, false);
                tag.setPadding(Ui.dp(this, 6), 0, 0, 0);
                nameRow.addView(tag);
            }
            who.addView(nameRow);
            who.addView(live(Ui.text(this, HostWording.lastContact(phone.lastContactMillis, s.now, ZoneId.systemDefault(), Locale.getDefault()), 13, Ui.MUTED, false)));
            row.addView(who, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            row.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.UNPAIR, new View.OnClickListener() {
                @Override public void onClick(View view) { confirmUnpair(phone, s.phones.size() == 1); }
            }));
            card.addView(row, Ui.wide(this, 8));
        }
        card.addView(Ui.button(this, Ui.Kind.TONAL, HostWording.PAIR_A_PHONE, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(HostActivity.this, PairActivity.class)); }
        }), Ui.wide(this, 12));
        return card;
    }

    private View signIns(HostSnapshot s) {
        int[] counts = s.signInCounts();
        LinearLayout card = section(HostWording.SIGN_INS, s.signInsReadable ? HostWording.signInSummary(counts[0], counts[1]) : null);
        if (!s.signInsReadable) {
            card.addView(Ui.text(this, HostWording.SIGN_INS_UNREADABLE, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 8));
        } else {
            int hidden = 0;
            for (HostSnapshot.SignInRow row : s.signIns) {
                if (row.state == HostStatus.SignIn.NOT_SIGNED_IN) { hidden++; continue; }
                card.addView(signInRow(row, s.now), Ui.wide(this, 8));
            }
            if (hidden > 0) card.addView(Ui.text(this, HostWording.signInFold(hidden, hidden < s.signIns.size()), Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(this, 10));
            card.addView(legend(), Ui.wide(this, 10));
        }
        if (LinuxMode.OFFERED && s.linuxEnrolled) card.addView(Ui.text(this, HostWording.LINUX_SIGN_INS, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 8));
        card.addView(Ui.text(this, Wording.BRAND_DISCLAIMER, Ui.SP_CAPTION, Ui.MUTED, false), Ui.wide(this, 10));
        return card;
    }

    private View signInRow(HostSnapshot.SignInRow row, long now) {
        LinearLayout line = Ui.row(this);
        View mark = Glyphs.mark(this, row.harness, 36);
        line.addView(mark);
        LinearLayout who = Ui.column(this);
        who.addView(Ui.text(this, row.name, Ui.SP_BODY, Ui.TEXT, false));
        if (row.checked != null) who.addView(live(Ui.text(this, Wording.checkedAgo(Math.max(0, (long) (now / 1000.0 - row.checked))), 13, Ui.MUTED, false)));
        LinearLayout.LayoutParams whoParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        whoParams.leftMargin = Ui.dp(this, 12);
        line.addView(who, whoParams);
        line.addView(Glyphs.badge(this, row.state == HostStatus.SignIn.CONFIRMED ? Glyphs.State.SIGNED_IN
            : row.state == HostStatus.SignIn.NOT_CONFIRMED ? Glyphs.State.NOT_CONFIRMED : Glyphs.State.NOT_SIGNED_IN, 18));
        TextView word = Ui.text(this, row.state == HostStatus.SignIn.CONFIRMED ? HostWording.SIGN_IN_CONFIRMED
            : row.state == HostStatus.SignIn.NOT_CONFIRMED ? HostWording.SIGN_IN_NOT_CONFIRMED : HostWording.SIGN_IN_UNREADABLE, Ui.SP_SECONDARY, Ui.TEXT, false);
        word.setPadding(Ui.dp(this, 8), 0, 0, 0);
        line.addView(word);
        return line;
    }

    /** The legend: each badge shape with its words (a state is never colour alone). */
    private View legend() {
        LinearLayout line = Ui.row(this);
        Glyphs.State[] shapes = {Glyphs.State.SIGNED_IN, Glyphs.State.NOT_CONFIRMED, Glyphs.State.NOT_SIGNED_IN};
        String[] words = {HostWording.LEGEND_CONFIRMED, HostWording.LEGEND_NOT_CONFIRMED, HostWording.LEGEND_NOT_SIGNED_IN};
        for (int i = 0; i < shapes.length; i++) {
            line.addView(Glyphs.badge(this, shapes[i], 14));
            TextView word = Ui.text(this, words[i], Ui.SP_CAPTION, Ui.MUTED, false);
            word.setPadding(Ui.dp(this, 4), 0, Ui.dp(this, 12), 0);
            line.addView(word);
        }
        return line;
    }

    private View stayingOn(final HostSnapshot s, HostStatus.Verdict verdict) {
        final HostStatus.Facts f = s.facts;
        HostStatus.AlwaysOnState state = HostStatus.alwaysOnState(f);
        boolean notifications = !Boolean.FALSE.equals(f.notificationsEnabled);
        boolean limited = f.backgroundRestricted || Boolean.TRUE.equals(f.lowPowerStandby);
        boolean alwaysFine = state == HostStatus.AlwaysOnState.READY || state == HostStatus.AlwaysOnState.WORKING;
        int fine = (alwaysFine ? 1 : 0) + (notifications && f.notificationsEnabled != null ? 1 : 0) + (limited ? 0 : 1) + (s.lockSecure ? 1 : 0);
        LinearLayout card = section(HostWording.STAYING_ON, HostWording.stayingCount(fine, 4), fine == 4 ? Ui.GOOD : Ui.MUTED);

        // Always on: a switch with its state in words; Start when it is not running.
        final Switch toggle = new Switch(this);
        toggle.setText(HostWording.ALWAYS_ON);
        toggle.setTextSize(18);
        toggle.setChecked(f.alwaysOn);
        card.addView(toggle, Ui.wide(this, 10));
        toggle.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(CompoundButton view, boolean on) { switchAlwaysOn(view, on, s.facts.sessionRunning); }
        });
        card.addView(Ui.text(this, HostWording.alwaysOn(state, f.alwaysOn), Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));
        if (state == HostStatus.AlwaysOnState.NOT_RUNNING || state == HostStatus.AlwaysOnState.REFUSED) {
            card.addView(Ui.button(this, verdict.fix == HostStatus.Fix.START ? Ui.Kind.OUTLINE : Ui.Kind.PRIMARY, HostWording.START, new View.OnClickListener() {
                @Override public void onClick(View view) { fix(HostStatus.Fix.START); }
            }), Ui.wide(this, 8));
        }
        if (alwaysOnProblem != null) card.addView(Ui.text(this, alwaysOnProblem, Ui.SP_SECONDARY, Ui.BAD, false), Ui.wide(this, 4));
        card.addView(Ui.text(this, HostWording.ANDROID_STOP, Ui.SP_CAPTION, Ui.MUTED, false), Ui.wide(this, 4));
        if (s.autostartSuspected) {
            card.addView(Ui.text(this, Wording.AUTOSTART, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 6));
        }

        // Notifications.
        String notificationValue = f.notificationsEnabled == null ? HostWording.UNKNOWN : f.notificationsEnabled ? HostWording.OK_ALLOWED : HostWording.NOTIFICATIONS_BLOCKED;
        card.addView(linkRow(f.notificationsEnabled == null || f.notificationsEnabled, HostWording.NOTIFICATIONS, notificationValue, new View.OnClickListener() {
            @Override public void onClick(View view) { fix(HostStatus.Fix.NOTIFICATION_SETTINGS); }
        }), Ui.wide(this, 2));
        if (Boolean.FALSE.equals(f.notificationsEnabled)) card.addView(Ui.text(this, HostWording.NOTIFICATIONS_OFF_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));

        // Battery and memory: the limit that applies, with its own sentence and link. No battery-exemption request (ALWAYS_ON_SERVICE.md section 4).
        final boolean standby = !f.backgroundRestricted && Boolean.TRUE.equals(f.lowPowerStandby);
        String limit = f.backgroundRestricted ? HostWording.LIMITED : standby ? HostWording.LOW_POWER_STANDBY : HostWording.NOT_LIMITED;
        card.addView(linkRow(!limited, HostWording.BATTERY_AND_MEMORY, limit, new View.OnClickListener() {
            @Override public void onClick(View view) { fix(standby ? HostStatus.Fix.BATTERY_SETTINGS : HostStatus.Fix.APP_SETTINGS); }
        }), Ui.wide(this, 2));
        if (f.backgroundRestricted) card.addView(Ui.text(this, HostWording.RESTRICTED_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));
        if (Boolean.TRUE.equals(f.lowPowerStandby)) card.addView(Ui.text(this, HostWording.LOW_POWER_STANDBY_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));

        // Screen lock: the first run's own chain.
        card.addView(linkRow(s.lockSecure, HostWording.SCREEN_LOCK, s.lockSecure ? HostWording.LOCK_SET : HostWording.LOCK_UNSET, new View.OnClickListener() {
            @Override public void onClick(View view) { openScreenLock(s.lockSecure); }
        }), Ui.wide(this, 2));
        if (!s.lockSecure) card.addView(Ui.text(this, HostWording.LOCK_UNSET_HELP, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));
        return card;
    }

    /** One status row: a mark (check, or an amber "!"), the name, and its value with an arrow; the whole row opens Android's own page. */
    private View linkRow(boolean fine, String label, String value, View.OnClickListener open) {
        LinearLayout row = Ui.row(this);
        row.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        row.setBackground(Ui.ripple(this));
        row.setClickable(true);
        row.setOnClickListener(open);
        row.setContentDescription(HostWording.described(label, value));
        View mark = fine ? Glyphs.badge(this, Glyphs.State.SIGNED_IN, 20) : problemMark();
        row.addView(mark, new LinearLayout.LayoutParams(Ui.dp(this, 20), Ui.dp(this, 20)));
        TextView name = Ui.text(this, label, Ui.SP_BODY, Ui.TEXT, false);
        name.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams nameParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        nameParams.leftMargin = Ui.dp(this, 12);
        row.addView(name, nameParams);
        TextView state = Ui.text(this, HostWording.withChevron(value), Ui.SP_SECONDARY, Ui.MUTED, false);
        state.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        row.addView(state);
        return row;
    }

    /** The Away card: where Tailscale stands on this device, and the way to the guide (AwayHost; owner, 20 November 2026, #141 R7-05 to R7-08). */
    private View away(HostSnapshot s) {
        LinearLayout card = section(HostWording.AWAY, null);
        AwayHost.fill(this, card, scene);
        return card;
    }

    // --- actions --------------------------------------------------------------------------------------------------------------------------

    private void fix(HostStatus.Fix fix) {
        switch (fix) {
            case TURN_ON: case START: applyAlwaysOn(true); break;
            case APP_SETTINGS: open(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()))); break;
            case BATTERY_SETTINGS: openBatterySettings(); break;
            case NOTIFICATION_SETTINGS: open(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName())); break;
            case PAIR: startActivity(new Intent(this, PairActivity.class)); break;
            default: break;
        }
    }

    /**
     * Android's battery page. Low Power Standby's own page is tried first ({@code android.settings.LOW_POWER_STANDBY_SETTINGS}, if this Android has an
     * activity for it); else the battery saver page; else Settings. The words say "battery settings", never a page this device may not have (note 34 section 9).
     */
    private void openBatterySettings() {
        String[] actions = {"android.settings.LOW_POWER_STANDBY_SETTINGS", Settings.ACTION_BATTERY_SAVER_SETTINGS, Settings.ACTION_SETTINGS};
        for (String action : actions) if (open(new Intent(action))) return;
    }

    private void openScreenLock(boolean secure) {
        if (secure) { open(new Intent(Settings.ACTION_SECURITY_SETTINGS)); return; }
        if (!ScreenLock.open(this)) alwaysOnProblem = Wording.LOCK_NO_SETTINGS;
    }

    private boolean open(Intent intent) {
        try {
            startActivity(intent);
            return true;
        } catch (ActivityNotFoundException | SecurityException missing) {
            return false;
        }
    }

    /** The switch was turned: off while a task works asks first (the task finishes, then nothing keeps the agents ready). */
    private void switchAlwaysOn(final CompoundButton view, final boolean on, boolean working) {
        if (!on && working) {
            new AlertDialog.Builder(this)
                .setMessage(HostWording.TURN_OFF_WHILE_WORKING)
                .setPositiveButton(HostWording.TURN_OFF, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) { applyAlwaysOn(false); }
                })
                .setNegativeButton(Wording.CANCEL, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) { signature = ""; refresh(); }
                })
                .setOnCancelListener(new DialogInterface.OnCancelListener() {
                    @Override public void onCancel(DialogInterface dialog) { signature = ""; refresh(); }
                })
                .show();
            return;
        }
        applyAlwaysOn(on);
    }

    private void applyAlwaysOn(final boolean on) {
        if (scene != null) { signature = ""; refresh(); return; } // a made-up scene changes nothing
        if (on && Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATIONS_REQUEST);
        }
        askedAt = System.currentTimeMillis();
        final Context app = getApplicationContext();
        worker.submit(new Runnable() { @Override public void run() {
            final boolean saved = AlwaysOn.setEnabled(app, on); // storage IO: off the main thread
            main.post(new Runnable() { @Override public void run() {
                alwaysOnProblem = saved ? null : Wording.ALWAYS_ON_FAILED;
                signature = "";
                refresh();
            } });
        } });
    }

    private void confirmUnpair(final PairingStore.Phone phone, final boolean last) {
        new AlertDialog.Builder(this)
            .setMessage(Wording.unpairConfirm(phone.name, shown == null ? "" : shown.device))
            .setPositiveButton(Wording.UNPAIR, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) {
                    if (scene != null) return;
                    final Context app = getApplicationContext();
                    worker.submit(new Runnable() { @Override public void run() {
                        boolean removed = false;
                        try { removed = HostRead.unpair(app, phone.id); } catch (IOException ignored) { /* the list shows what is still paired */ }
                        if (removed && last) prefs.edit().putBoolean(UNPAIRED_LAST, true).apply();
                        main.post(new Runnable() { @Override public void run() { signature = ""; refresh(); } });
                    } });
                }
            })
            .setNegativeButton(Wording.CANCEL, null)
            .show();
    }
}
