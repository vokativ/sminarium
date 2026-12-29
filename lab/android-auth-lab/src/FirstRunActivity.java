package com.vokativ.phoneagent.authlab;

import android.Manifest;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.content.pm.PackageManager;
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

import org.json.JSONObject;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The first screens of the app (docs/PHONE_CLIENT.md section 6, phase A; the flow is docs/PHONE_FLOW.md part 1 and 2). The launcher
 * activity. A1 asks what the device is for; "My phone" goes to {@link PhoneActivity} and stays there on later launches. "My agent
 * device" continues here: A2 explains Always on and switches it on, A3 asks about a screen lock (with a direct Set a screen lock button), the app step
 * shows a store-link QR (PLACEHOLDER) for the phone you carry, then step 4 is {@link PairActivity} (the pairing QR). Once the step is "pair" every later
 * launch opens {@link HostActivity}, the spare device's dashboard (note 34): this activity then only forwards. Landscape draws the code beside its words (issue #118).
 *
 * Back goes to the previous step (owner, 20 November 2026, #139 R5-04): step 1 to the role question, step 2 to step 1, and so on; on the role question it
 * leaves the app. The steps are states of this one activity, so Back is handled here ({@link BackStepActivity}: the platform back API, predictive back included).
 *
 * Every word is in {@link Wording}. Resetting the onboarding for tests is routed via AuthLabActivity action=reset_first_run (DUMP protected).
 */
public final class FirstRunActivity extends BackStepActivity {
    // STEP_APP was added after STEP_PAIR (stored as 4 on devices already set up), so it keeps the number 5; the order is
    // role, always on, lock, app, pair.
    private static final int STEP_ROLE = 1, STEP_ALWAYS_ON = 2, STEP_LOCK = 3, NOTIFICATIONS_REQUEST = 3;
    /** "Get the app": the step before pairing (PairActivity's Back returns to it). */
    static final int STEP_APP = 5;
    /** The stored step of a device that finished the first run's last step (pairing): the dashboard opens from here on. */
    static final int STEP_PAIR = 4;
    /** The Google Play build only, between the role question and step 1: {@link AgentsActivity} picks and downloads the agents. */
    static final int STEP_AGENTS = 6;
    /** The widest the content gets, so lines stay readable and the block sits in the middle of a wide screen: the role question, sideways; every other screen. */
    private static final int ROLE_LANDSCAPE_MAX_DP = 960, CONTENT_MAX_DP = 760;
    /** The narrowest a role half's column gets when there is room: its words fit on one or two lines and its button label on one. */
    private static final int ROLE_COLUMN_MIN_DP = 320;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LinearLayout content;
    private boolean introSeen; // step 1: the user is past the intro, on the screen with the switch
    private boolean switchingRole;
    private LinearLayout out; // where title(), paragraph(), note(), button() and steps() add: content, or a landscape pane
    private SharedPreferences prefs;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences(Role.PREFS, MODE_PRIVATE);
        if (Role.ROLE_PHONE.equals(prefs.getString(Role.ROLE, null))) { startPhone(); return; }
        if (Role.ROLE_DEVICE.equals(prefs.getString(Role.ROLE, null)) && step() == STEP_PAIR) { // set up before: the dashboard is the app's main screen
            startActivity(new Intent(this, HostActivity.class));
            finish();
            return;
        }
        if (Role.ROLE_DEVICE.equals(prefs.getString(Role.ROLE, null)) && step() == STEP_AGENTS) { startAgents(); return; } // closed during the download: go on there
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true); // the role question, sideways, sits in the middle of the screen
        FrameLayout frame = new FrameLayout(this);
        content = Ui.column(this);
        int pad = Ui.dp(this, 20);
        content.setPadding(pad, pad, pad, pad);
        frame.addView(content, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        scroll.addView(frame, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        render();
    }

    @Override protected void onBackStep() { previous(); }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
    }

    @Override protected void onResume() {
        super.onResume();
        if (content == null) return;
        AlwaysOn.startIfEnabled(this, "open");
        if (step() == STEP_LOCK) render(); // the user may have set a lock or changed the battery setting meanwhile
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    private int step() { return prefs.getInt(Role.STEP, STEP_ROLE); }

    private void go(int step) {
        prefs.edit().putInt(Role.STEP, step).apply();
        if (step == STEP_AGENTS) { startAgents(); return; }
        if (step == STEP_PAIR) { // the last step is its own screen, step 4 of 4; Done there lands on the dashboard
            startActivity(new Intent(this, PairActivity.class).putExtra("first_run", true));
            finish();
            return;
        }
        render();
    }

    private void startAgents() {
        startActivity(new Intent(this, AgentsActivity.class).putExtra(AgentsActivity.FIRST_RUN, true));
        finish();
    }

    /** The agents are here: the setup goes on at step 1. */
    static void afterAgents(Context context) {
        context.getSharedPreferences(Role.PREFS, MODE_PRIVATE).edit().putInt(Role.STEP, STEP_ALWAYS_ON).apply();
        context.startActivity(new Intent(context, FirstRunActivity.class));
    }

    private void startPhone() {
        startActivity(new Intent(this, PhoneActivity.class));
        finish();
    }

    // --- the steps ----------------------------------------------------------------------------------------------------------------

    private void render() {
        content.removeAllViews();
        ((View) content.getParent().getParent()).scrollTo(0, 0); // every page (a step, its intro, Back) opens at its top, wherever the last was scrolled
        out = content;
        int step = step();
        switch (step) {
            case STEP_ALWAYS_ON: renderAlwaysOn(); break;
            case STEP_LOCK: renderLock(); break;
            case STEP_APP: renderApp(); break;
            default: renderRole(); break;
        }
        boolean role = step != STEP_ALWAYS_ON && step != STEP_LOCK && step != STEP_APP;
        place(role);
        backStep(!role); // the role question is the first screen: Back there leaves the app
    }

    /** Back to the screen before this one; the role question is the first screen, where no back step is declared and Android leaves the app. */
    private void previous() {
        switch (step()) {
            case STEP_ALWAYS_ON:
                if (introSeen) { introSeen = false; render(); return; }
                prefs.edit().remove(Role.ROLE).putInt(Role.STEP, STEP_ROLE).apply(); // the question is asked again from scratch
                render();
                break;
            case STEP_LOCK: introSeen = true; go(STEP_ALWAYS_ON); break; // back on the screen with the switch
            case STEP_APP: go(STEP_LOCK); break;
            default: finish(); break;
        }
    }

    /** The width of the block: capped and centred on a wide screen (the role question, sideways, also in the middle of the height). */
    private void place(boolean role) {
        int max = Ui.dp(this, role && landscape() ? ROLE_LANDSCAPE_MAX_DP : CONTENT_MAX_DP);
        boolean capped = getResources().getDisplayMetrics().widthPixels > max;
        FrameLayout.LayoutParams params = new FrameLayout.LayoutParams(capped ? max : ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.gravity = (capped ? Gravity.CENTER_HORIZONTAL : 0) | (role && landscape() ? Gravity.CENTER_VERTICAL : Gravity.TOP);
        content.setLayoutParams(params);
    }

    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        if (content == null || isPhoneRole()) return;
        render();
    }

    private boolean isPhoneRole() { return Role.ROLE_PHONE.equals(prefs.getString(Role.ROLE, null)); }

    /** The top of a setup step: Back, "Step N of 4" and the four steps drawn as circles on a line, each named (R1-07, R5-04). */
    private void steps(int n) {
        out.addView(FirstRunArt.stepHeader(this, n, new View.OnClickListener() { @Override public void onClick(View view) { previous(); } }), Ui.wide(this, 0));
    }

    private void title(String text) {
        TextView heading = Ui.text(this, text, 26, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        out.addView(heading, Ui.wide(this, 12));
    }

    /** A paragraph; words in {@code **stars**} come out bold (Marked), so a key word can stand out. */
    private void paragraph(String text) { paragraph(text, 16); }

    private void paragraph(String text, int sp) {
        TextView view = Ui.text(this, "", sp, Ui.TEXT, false);
        view.setText(Ui.marked(text));
        out.addView(view, Ui.wide(this, 12));
    }

    private void note(String text) { out.addView(Ui.text(this, text, 14, Ui.MUTED, false), Ui.wide(this, 8)); }

    private void button(Ui.Kind kind, String label, View.OnClickListener onClick) { out.addView(Ui.button(this, kind, label, onClick), Ui.wide(this, 12)); }

    /**
     * A1: what is this device for. The two halves each carry their picture (R1-01; docs/ART_STYLE.md), their words and their own button. Upright they sit
     * one under the other, using the height (owner, 20 November 2026, #140 R6-02); sideways they sit side by side as one block in the middle (R6-03).
     */
    private void renderRole() {
        title(Wording.ROLE_TITLE);
        paragraph(Wording.ROLE_GLOSS);
        final boolean upright = !landscape();
        final int gap = Ui.dp(this, upright ? 8 : 12);
        View.OnClickListener device = new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (switchingRole) return;
                prefs.edit().putString(Role.ROLE, Role.ROLE_DEVICE).apply(); introSeen = false; go(ModuleStore.needsDownload(FirstRunActivity.this) ? STEP_AGENTS : STEP_ALWAYS_ON);
            }
        };
        View.OnClickListener phone = new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (switchingRole) return;
                switchingRole = true;
                final Context app = getApplicationContext();
                new Thread(new Runnable() {
                    @Override public void run() {
                        final boolean stopped = JobSessions.stop(app);
                        if (stopped) app.getSharedPreferences(Role.PREFS, Context.MODE_PRIVATE).edit().putString(Role.ROLE, Role.ROLE_PHONE).commit();
                        main.post(new Runnable() {
                            @Override public void run() {
                                switchingRole = false;
                                if (!stopped) {
                                    if (!isFinishing() && !isDestroyed()) {
                                        new android.app.AlertDialog.Builder(FirstRunActivity.this)
                                            .setMessage(Wording.ALWAYS_ON_FAILED)
                                            .setPositiveButton(android.R.string.ok, null)
                                            .show();
                                    }
                                    return;
                                }
                                if (isFinishing() || isDestroyed()) return;
                                startPhone();
                            }
                        });
                    }
                }, "host-stop").start();
            }
        };
        LinearLayout first = roleHalf(true, Wording.ROLE_ART_DEVICE,
            ModuleStore.needsDownload(this) ? PartsWording.roleCaption(Wording.ROLE_DEVICE_CAPTION) : Wording.ROLE_DEVICE_CAPTION, Wording.ROLE_DEVICE, device);
        LinearLayout second = roleHalf(false, Wording.ROLE_ART_PHONE, Wording.ROLE_PHONE_CAPTION, Wording.ROLE_PHONE, phone);
        // Each half is one column as wide as the wider picture, and at least wide enough for its words on one or two lines and its button label on one:
        // picture, words and button share its middle line. Upright the columns are stacked, sideways they sit side by side, and the pair is centred on
        // the screen (owner, 23 November 2026, #139 R5-02).
        int screen = Math.min(getResources().getDisplayMetrics().widthPixels, Ui.dp(this, upright ? CONTENT_MAX_DP : ROLE_LANDSCAPE_MAX_DP)) - Ui.dp(this, 40);
        int room = upright ? screen : (screen - gap) / 2;
        final int width = Math.min(room, Math.max(Ui.dp(this, ROLE_COLUMN_MIN_DP), Math.max(pictureWidth(first, room), pictureWidth(second, room))));
        // The row's real width is known only when it is measured (system-bar insets and padding come off it): the columns never ask for more.
        // Sideways both captions take the height of the taller one, so the pictures, the words and the buttons line up across the two columns.
        LinearLayout halves = new LinearLayout(this) {
            @Override protected void onMeasure(int widthSpec, int heightSpec) {
                int column = Math.min(width, upright ? MeasureSpec.getSize(widthSpec) : (MeasureSpec.getSize(widthSpec) - gap) / 2);
                for (int i = 0; i < getChildCount(); i++) getChildAt(i).getLayoutParams().width = column;
                super.onMeasure(widthSpec, heightSpec);
                if (upright) return;
                int tallest = 0;
                for (int i = 0; i < getChildCount(); i++) tallest = Math.max(tallest, caption(i).getMeasuredHeight());
                boolean changed = false;
                for (int i = 0; i < getChildCount(); i++) {
                    if (caption(i).getMinHeight() != tallest && caption(i).getMeasuredHeight() != tallest) { caption(i).setMinHeight(tallest); changed = true; }
                }
                if (changed) super.onMeasure(widthSpec, heightSpec);
            }

            private TextView caption(int half) { return (TextView) ((LinearLayout) getChildAt(half)).getChildAt(1); }
        };
        halves.setOrientation(upright ? LinearLayout.VERTICAL : LinearLayout.HORIZONTAL);
        halves.setGravity(Gravity.CENTER_HORIZONTAL | Gravity.TOP);
        LinearLayout.LayoutParams one = new LinearLayout.LayoutParams(width, ViewGroup.LayoutParams.WRAP_CONTENT), two = new LinearLayout.LayoutParams(width, ViewGroup.LayoutParams.WRAP_CONTENT);
        if (upright) two.topMargin = gap; else two.leftMargin = gap;
        halves.addView(first, one);
        halves.addView(second, two);
        content.addView(halves, Ui.wide(this, 16));
        button(Ui.Kind.TEXT_ONLY, Wording.LICENCES_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(FirstRunActivity.this, LicencesActivity.class)); }
        });
        button(Ui.Kind.TEXT_ONLY, Wording.PRIVACY_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpBrowser.privacy(FirstRunActivity.this); }
        });
    }

    private static int pictureWidth(LinearLayout half, int room) { return ((Art.Picture) half.getChildAt(0)).widthIn(room); }

    private LinearLayout roleHalf(boolean device, String artDescription, String caption, String label, View.OnClickListener onClick) {
        LinearLayout half = Ui.column(this);
        Art.Picture art = new Art.Picture(this, device ? Art.ROLE_DEVICE : Art.ROLE_PHONE, artDescription, 400, true);
        int height = getResources().getDisplayMetrics().heightPixels;
        // Upright the picture shrinks so both halves and their buttons stay in view: the room left by the words and two buttons (about 520 dp), split
        // between the two pictures, at most a third of the height each. Sideways on a phone (about 410 dp high) the picture stays large, 38% of the height (30% before) but leaving about 250 dp for the bars, title, introduction and the first line of the words,
        // and the page scrolls to the words and buttons, the top of the words showing under the picture as the cue (owner, 24 November 2026); a tablet on its side keeps 3/10 of its height.
        boolean phoneSideways = landscape() && height < Ui.dp(this, 600);
        art.setMaxHeight(phoneSideways ? Math.max(Ui.dp(this, 64), Math.min(height * 38 / 100, height - Ui.dp(this, 250))) : landscape() ? height * 3 / 10
                : Math.min(height / 3, Math.max(Ui.dp(this, 110), (height - Ui.dp(this, 520)) / 2)));
        // The picture and the words are only as wide as what they draw and sit in the middle of the column, over the full-width button.
        half.addView(art, centred(0));
        TextView words = new TextView(this) {
            /** Only as wide as the longest line: a wrapped text would otherwise take the whole width offered, and its bounds would hide its alignment. */
            @Override protected void onMeasure(int widthSpec, int heightSpec) {
                super.onMeasure(widthSpec, heightSpec);
                if (getLayout() == null || getLayout().getLineCount() < 2) return;
                float longest = 0;
                for (int line = 0; line < getLayout().getLineCount(); line++) longest = Math.max(longest, getLayout().getLineWidth(line));
                int fitted = (int) Math.ceil(longest) + getCompoundPaddingLeft() + getCompoundPaddingRight();
                if (fitted < getMeasuredWidth()) super.onMeasure(MeasureSpec.makeMeasureSpec(fitted, MeasureSpec.EXACTLY), heightSpec);
            }
        };
        words.setText(caption);
        words.setTextSize(14);
        words.setTextColor(Ui.MUTED);
        words.setGravity(Gravity.CENTER_HORIZONTAL | Gravity.TOP);
        half.addView(words, centred(8));
        half.addView(Ui.button(this, Ui.Kind.TONAL, label, onClick), Ui.wide(this, 12));
        return half;
    }

    private LinearLayout.LayoutParams centred(int topMarginDp) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.gravity = Gravity.CENTER_HORIZONTAL;
        params.topMargin = Ui.dp(this, topMarginDp);
        return params;
    }

    /** A2: what keeping the device running does and why (an intro screen), then the switch (owner, 21 November 2026); the step stays "1 of 4". */
    private void renderAlwaysOn() {
        steps(1);
        if (!introSeen) {
            title(Wording.ALWAYS_ON_TITLE);
            renderWhy();
            button(Ui.Kind.PRIMARY, Wording.CONTINUE, new View.OnClickListener() {
                @Override public void onClick(View view) { introSeen = true; render(); }
            });
            return;
        }
        title(Wording.ALWAYS_ON_SWITCH_TITLE);
        paragraph(Wording.NOTIFICATION_REASON);
        final TextView technical = Ui.text(this, Wording.NOTIFICATION_TECH, 14, Ui.MUTED, false);
        technical.setVisibility(View.GONE);
        final Button fold = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.disclosure(Wording.NOTIFICATION_TECH_TITLE, false), null);
        fold.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                boolean open = technical.getVisibility() != View.VISIBLE;
                technical.setVisibility(open ? View.VISIBLE : View.GONE);
                fold.setText(Wording.disclosure(Wording.NOTIFICATION_TECH_TITLE, open));
            }
        });
        content.addView(fold, Ui.wide(this, 0));
        content.addView(technical, Ui.wide(this, 4));
        final Switch toggle = new Switch(this);
        toggle.setText(Wording.ALWAYS_ON_SWITCH);
        toggle.setTextSize(18);
        toggle.setChecked(AlwaysOn.isEnabled());
        content.addView(toggle, Ui.wide(this, 16));
        // The notice again at the switch, where the choice is made (R5-09, R5-11), and what each position means.
        TextView notice = Ui.text(this, "", 16, Ui.TEXT, false);
        notice.setText(Ui.marked(Wording.ALWAYS_ON_SWITCH_NOTE));
        content.addView(notice, Ui.wide(this, 8));
        final TextView meaning = Ui.text(this, toggle.isChecked() ? Wording.ALWAYS_ON_NOW_ON : Wording.ALWAYS_ON_NOW_OFF, 14, Ui.MUTED, false);
        content.addView(meaning, Ui.wide(this, 4));
        final boolean[] reverting = {false};
        toggle.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(final CompoundButton view, final boolean on) {
                if (reverting[0]) return;
                meaning.setText(on ? Wording.ALWAYS_ON_NOW_ON : Wording.ALWAYS_ON_NOW_OFF);
                if (on && Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATIONS_REQUEST); // the reason is on screen
                }
                final Context app = getApplicationContext();
                worker.submit(new Runnable() { @Override public void run() {
                    final boolean saved = AlwaysOn.setEnabled(app, on); // storage IO: off the main thread
                    main.post(new Runnable() { @Override public void run() {
                        if (saved) return;
                        reverting[0] = true;
                        view.setChecked(!on);
                        meaning.setText(!on ? Wording.ALWAYS_ON_NOW_ON : Wording.ALWAYS_ON_NOW_OFF);
                        reverting[0] = false;
                        note(Wording.ALWAYS_ON_FAILED);
                    } });
                } });
            }
        });
        button(Ui.Kind.PRIMARY, Wording.CONTINUE, new View.OnClickListener() { @Override public void onClick(View view) { go(STEP_LOCK); } });
    }

    /** What Keep running does and why, one idea per line: the work goes on, what stops it, where to leave the device, how the phone reaches it (R5-05, R5-06). */
    private void renderWhy() {
        int size = 20; // on its own screen the two main lines are large
        paragraph(Wording.ALWAYS_ON, size);
        paragraph(Wording.ALWAYS_ON_WITHOUT, size);
        paragraph(Wording.ALWAYS_ON_HOME);
        paragraph(Wording.ALWAYS_ON_PHONE);
    }

    /** A3: the screen lock, asked as a question; Set a screen lock opens Android's own screen (R1-05); the battery notice only when the app finds a limit. */
    private void renderLock() {
        steps(2);
        title(Wording.SCREEN_LOCK_TITLE);
        paragraph(Wording.SCREEN_LOCK);
        boolean secure = getSystemService(KeyguardManager.class).isDeviceSecure();
        note(secure ? Wording.LOCK_IS_SET : Wording.LOCK_NOT_SET);
        if (!secure) {
            button(Ui.Kind.PRIMARY, Wording.SET_SCREEN_LOCK, new View.OnClickListener() {
                @Override public void onClick(View view) { if (!ScreenLock.open(FirstRunActivity.this)) note(Wording.LOCK_NO_SETTINGS); }
            });
        }
        addLimitNotices();
        button(secure ? Ui.Kind.PRIMARY : Ui.Kind.TEXT_ONLY, secure ? Wording.CONTINUE : Wording.LOCK_DECLINE, new View.OnClickListener() { @Override public void onClick(View view) { go(STEP_APP); } });
    }

    /** The battery text and the way to the app's settings when Android restricts the app; the autostart text when it is suspected. */
    private void addLimitNotices() {
        JSONObject status = AlwaysOn.status(this);
        JSONObject limits = status.optJSONObject("limits");
        if (limits != null && limits.optBoolean("background_restricted", false)) {
            paragraph(Wording.BATTERY_LIMIT);
            button(Ui.Kind.TONAL, Wording.OPEN_APP_SETTINGS, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
                }
            });
        }
        if (status.optBoolean("boot_start_missed_suspected", false)) paragraph(Wording.AUTOSTART);
    }

    /** The step before the QR (R1-07): install the app on the phone you carry. The code opens sminarium.com, which links to the store. */
    private void renderApp() {
        QrView code = appCode(this);
        code.setMaxSide(qrSide());
        if (landscape()) beginPanes(code);
        steps(3);
        title(Wording.APP_TITLE);
        paragraph(Wording.APP_WHY);
        if (!landscape()) content.addView(code, centred());
        note(Wording.APP_ADDRESS);
        button(Ui.Kind.PRIMARY, Wording.APP_DONE, new View.OnClickListener() { @Override public void onClick(View view) { go(STEP_PAIR); } });
        out = content;
    }

    /** The code for {@link Wording#APP_PAGE}, used here and on the pairing screen's "Don't have the app yet?". */
    static QrView appCode(Context context) {
        QrView code = new QrView(context);
        code.setContentDescription(Wording.APP_QR_DESCRIPTION);
        code.setText(Wording.APP_PAGE);
        return code;
    }

    // --- landscape: the picture or code on the left, the words on the right (R1-06) -----------------------------------------------

    private boolean landscape() { return getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE; }

    /** The largest side of a code: the whole of it must be on screen, so in landscape it is bound by the screen's height. */
    private int qrSide() {
        int height = getResources().getDisplayMetrics().heightPixels;
        return landscape() ? Math.max(Ui.dp(this, 160), height - Ui.dp(this, 140)) : Ui.dp(this, 360);
    }

    private LinearLayout.LayoutParams centred() {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.gravity = Gravity.CENTER_HORIZONTAL;
        params.topMargin = Ui.dp(this, 12);
        return params;
    }

    /** Puts {@code left} in a left pane and routes the next helpers (steps, title, paragraph, note, button) to the right pane. */
    private void beginPanes(View left) {
        LinearLayout row = Ui.row(this);
        row.setGravity(Gravity.TOP);
        LinearLayout leftPane = Ui.column(this);
        leftPane.addView(left, centred());
        LinearLayout rightPane = Ui.column(this);
        row.addView(leftPane, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams rightParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        rightParams.leftMargin = Ui.dp(this, 20);
        row.addView(rightPane, rightParams);
        content.addView(row, Ui.wide(this, 0));
        out = rightPane;
    }
}
