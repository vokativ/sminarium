package com.vokativ.phoneagent.authlab;

import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The daily phone's screen (docs/PHONE_CLIENT.md sections 3A.4, 5, 6; docs/PHONE_FLOW.md parts 3 and 4). It talks to the agent device
 * only through a {@link Link}: the real one over {@link PhoneLink}, or the scripted fake of the screen tests. It shows
 *
 *   - NOT_PAIRED: how to pair and the scan button (ScanActivity returns the code's text; this screen pairs);
 *   - the connection (the four states of 3A.4: a dot, the text and the one button each state has);
 *   - the sign-in cards, one subscription at a time (GET /v1/accounts); a card starts POST /v1/logins after a short guide;
 *   - the sign-in itself: the device code or a paste, a countdown, Cancel; the browser opens as a Custom Tab; the sign-in is
 *     detected by polling GET /v1/logins/<id>, never declared by the user and never by watching the clipboard;
 *   - the health view (GET /v1/health): the connection, each harness's sign-in, the device's battery and charger.
 *
 * Paste-back (PHONE_FLOW.md part 3, owner decision of 22 October 2026): one "Paste" button. The clipboard is read once, on the tap,
 * while this screen is in front (no permission, no monitoring, no offer on return); the text goes to POST /v1/logins/<id>/input and
 * is neither shown nor kept. Every word is in {@link Wording}; a link, a device code and an account state are data from the device.
 */
public final class PhoneActivity extends BackStepActivity {
    private static final int SCAN_REQUEST = 11, SETTINGS_REQUEST = 12;
    private static final long TICK_MILLIS = 1000;
    private static final int REFRESH_TICKS = 30;
    private static final String PROOF_PREFS = "sign_in_proof"; // R2-07: device pin -> a sign-in has worked with it (signInWorked)
    private static final String STARTED_PREFS = "sign_in_started"; // R6-56: device pin -> the agents a sign-in was started for (SignInStarted)

    /**
     * One sign-in choice. {@code provider} is the id the device needs for Pi and Oh My Pi (null for the others); {@code more} puts it under More;
     * {@code mode} is the device's name for the flow (LoginFlows.TABLE), which the guide's pictures and steps follow before the device has answered.
     */
    private static final class Card {
        final String harness, provider, name, with, mode;
        final boolean more;

        Card(String harness, String provider, String name, String with, String mode, boolean more) {
            this.harness = harness; this.provider = provider; this.name = name; this.with = with; this.mode = mode; this.more = more;
        }
    }

    /**
     * Item 10 of the wording drafts, then R2-10 and R2-11 of issue #118: each card is an agent and the account it signs in with ("Claude from
     * Anthropic"); Pi and Oh My Pi are under More; there is no Pi with Claude (Anthropic bills it as extra usage, so a plain subscription fails).
     */
    private static final Card[] CARDS = offered(
        new Card("codex", null, Wording.CODEX, Wording.CODEX_WITH, "device_code", false),
        new Card("claude", null, Wording.CLAUDE_CODE, Wording.CLAUDE_WITH, "paste_code", false),
        new Card("agy", null, Wording.ANTIGRAVITY, Wording.ANTIGRAVITY_WITH, "paste_code", false),
        new Card("pi", "openai", Wording.PI, Wording.PI_WITH, "paste_url", true),
        new Card("omp", "openai-codex", Wording.OH_MY_PI, Wording.OH_MY_PI_WITH, "paste_url", true),
        new Card("vibe", null, Wording.MISTRAL_VIBE, Wording.MISTRAL_VIBE_WITH, "open_link", false));

    /** The cards without the paused harnesses (HarnessModules.PAUSED). */
    private static Card[] offered(Card... all) {
        List<Card> out = new ArrayList<>();
        for (Card card : all) if (!HarnessModules.paused(card.harness)) out.add(card);
        return out.toArray(new Card[0]);
    }

    private static final int MODE_HOME = 0, MODE_SIGN_IN = 1, MODE_SIGN_INS = 2, MODE_SIGNED_IN = 3; // home; one sign-in running; the list of sign-ins; an agent already signed in (R6-57)
    private static final int PHASE_GUIDE = 0, PHASE_RUNNING = 1, PHASE_ENDED = 2;
    /** How long the phone keeps asking a cancelled sign-in whether its processes are gone before it gives up (and starts nothing). */
    private static final long STOP_WAIT_MILLIS = 30_000;
    private static final long STILL_STARTING_MILLIS = 25_000; // R2-18: after this long with no link, the screen says it is still waiting (the device stops the sign-in itself at about 90 s)

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final ExecutorService checker = Executors.newSingleThreadExecutor(); // the sign-in status checks, which wait on the device
    private Link link;
    /** Sign out (docs/PHONE_CLIENT.md 5.5): the button while the screen shows it; the agent just signed out, whose screen then says so; a sign-out is under way. */
    private Button signOutButton;
    private String signedOutHarness;
    private boolean signingOut;
    private boolean resumed, moreShown, polling;
    private final PollPace pace = new PollPace(); // how soon the next sign-in poll comes: fast while the answers change, slower when they do not
    private int ticks;

    // The screen: a header for the connection and a body for the rest.
    private LinearLayout header, body;
    private String headerKey = "", bodyKey = "";
    private String notice;

    // Home.
    private final Map<Card, TextView> cardState = new HashMap<>();
    private final Map<Card, View> cardButton = new HashMap<>(); // the tile of each agent (R4-03): tapped to sign in
    private final Map<Card, android.widget.FrameLayout> cardBadge = new HashMap<>();
    private LinearLayout healthBox;
    private JSONObject accounts, health;
    private LinearLayout moreBox;

    // The sign-in panel.
    private int mode = MODE_HOME, phase = PHASE_GUIDE;
    private Card card;
    private String loginId;
    private int loginGeneration;
    private long loginStartedMillis;
    private boolean needsInput;
    private final SignInLink pageLink = new SignInLink(); // the one-time sign-in link: in memory only, never in the saved state
    private JSONObject lastReply;
    /** The sign-in that holds the device and that the user may stop (R3-02, the device's 409 body), or null. */
    private String busyLoginId;
    /** The harness id of that sign-in, when the device said (6b), or null. */
    private String busyAgent;
    private String lastSentence;
    private TextView prompt, host, countdown, status;
    private boolean pollStatus; // the status line shows "device unreachable" from a failed poll, not a message about a tap
    private Button open, openAgain, paste, cancel, again, back, go, copy, useNow, another;
    private android.widget.ProgressBar busy; // R4-06: turns while the device is being asked (starting) or is finishing
    private TextView codeText, codeHelp, comeBack, pasteLine; // the device code, big, for as long as the sign-in waits (R2-14), and how to paste it (R6-13); the line after the page was opened (R2-15)
    private LinearLayout stepsBox, codeBox, successBox; // the steps with their screenshots (R6-14); the code and its copy button, centred (R6-11); the celebration (R6-16)
    private TextView signInHeading, signInAgent, makerLine; // the agent's name lines, hidden by the celebration; who makes the agent (R6-09)
    private String stepsMode, pasteHelpMode; // the flow the steps on screen are for; the flow the paste is for (what the device accepts)
    private SignInStarted startedSignIns;
    private TextView signedInLine, checkResult; // the signed-in agent's screen: its state line, the answer of Check again
    private Button checkAgainButton;
    private boolean checkingAgain, againFromAgent; // againFromAgent: this guide was opened by "Sign in again"
    private int checkAnswer = -1; // this screen's last Check again answer (CHECK_YES or CHECK_NO); it holds over a lagging account list until the screen is left
    private android.widget.FrameLayout summaryMark;
    private JSONObject liveReply; // the last answer drawn while the sign-in was running
    private String deviceCode; // the code the screen shows, copied to the clipboard when the page opens; in memory only, never in the saved state

    // The task button and the status checks of the sign-ins (once per opening of this screen).
    private static final int CHECKS_IDLE = 0, CHECKS_RUNNING = 1, CHECKS_DONE = 2;
    private static final int CHECK_OVER = 0, CHECK_BUSY = 1, CHECK_ABORTED = 2, CHECK_FAILED = 3, CHECK_YES = 4, CHECK_NO = 5; // YES, NO: this check's own answer
    private static final long CHECK_MILLIS = 2 * 60_000L;
    private static final long BARRIER_SECONDS = 10; // the longest a login waits for this phone's own status check to leave the gate
    private final AtomicBoolean gateUncertain = new AtomicBoolean(); // a status session of this phone may still hold the device's gate
    private LinearLayout setupBoard; // home before a sign-in has worked: the board's entry, there only while the sign-ins are unknown or the link is down
    private TextView titleView; // the home device's name when paired, else Sminarium (home's two forms draw the name inside their framed area instead)
    private LinearLayout dotSlot; // the connection dot, left of the title while paired
    private LinearLayout page, frameDot; // the whole column; the dot inside home's framed area
    private Button settingsButton; // the text button at the right of the title line (R4-18)
    private boolean haveDot;
    private int dotColor;
    private String dotDescription;
    private static final int TAB_TASKS = 0, TAB_DEVICE = 1;

    private LinearLayout attentionBox, shieldBox, prefsRow, awayRow; // the task rows; the shields; the Preferences and Away rows of Set up
    private LinearLayout boardStatusBox, filterChips, footer, newTaskWrap, tabBarWrap, tabTasksView, tabDeviceView, titleRow;
    private View tabDeviceDot;
    private TextView tabTasksLabel, tabDeviceLabel;
    private HorizontalScrollView filterScroll;
    private BoardViews.SearchBar searchBar;
    private ScrollView scroll;
    private TextView summaryText; // the Sign-ins row's count words
    private String shieldKey = "", healthKey = "", filterKey = "", tabKey = "";
    private boolean boardAsked, boardUnread, boardHeard; // the board's feed was asked this pairing; a backend that is on did not answer; the device answered the feed (rows or a refusal)
    // The tasks that need the user or are being worked on, read from the same feed as the board while this screen is in front.
    private final Map<String, java.util.List<Map<String, Object>>> boardSessions = new HashMap<>();
    private java.util.List<AcpBackends.Backend> boardBackends = new java.util.ArrayList<>();
    private final Set<AcpBoard.Group> collapsed = EnumSet.noneOf(AcpBoard.Group.class);
    private double boardSkew;
    private String attentionKey = "", searchQuery = "", agentFilter = "", boardInfo = "", boardNotice = "";
    private int activeTab = TAB_TASKS;
    private final java.util.List<BoardViews.TimeView> attentionTimes = new java.util.ArrayList<>();
    private AcpRecords records;
    private String awayKey = "";
    private int checks = CHECKS_IDLE;
    private volatile int checkGeneration;
    private Card checking;
    private final Set<Card> tried = new HashSet<>();

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        records = AcpApp.records(this);
        LinearLayout root = Ui.column(this);
        scroll = new ScrollView(this);
        page = new NarrowColumn(this, HomeViews.MAX_WIDTH_DP); // one column at a fixed maximum width, also on a phone on its side
        page.setFocusableInTouchMode(true);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad, pad, pad);
        titleRow = Ui.row(this);
        titleRow.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
        dotSlot = Ui.row(this);
        titleRow.addView(dotSlot);
        TextView title = Ui.text(this, Wording.phoneTitle(null), Ui.SP_TITLE, Ui.TEXT, true);
        titleView = title;
        title.setAccessibilityHeading(true);
        titleRow.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        settingsButton = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.SETTINGS, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivityForResult(new Intent(PhoneActivity.this, PhoneSettingsActivity.class).putExtra(PhoneSettingsActivity.EXTRA_DEVICE, homeDevice()), SETTINGS_REQUEST); }
        });
        settingsButton.setVisibility(View.GONE);
        titleRow.addView(settingsButton);
        page.addView(titleRow);
        header = Ui.column(this);
        page.addView(header, Ui.wide(this, 8));
        body = Ui.column(this);
        page.addView(body, Ui.wide(this, 8));
        scroll.addView(page, new android.widget.FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        root.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        buildFooter(root);
        Ui.fitSystemBars(root);
        setContentView(root);
        startedSignIns = new SignInStarted(new SignInStarted.Store() {
            @Override public String get(String key) { return getSharedPreferences(STARTED_PREFS, MODE_PRIVATE).getString(key, null); }

            @Override public void put(String key, String value) { getSharedPreferences(STARTED_PREFS, MODE_PRIVATE).edit().putString(key, value).apply(); }
        });
        useLink(getIntent());
    }

    private void buildFooter(LinearLayout root) {
        footer = Ui.column(this);
        footer.setGravity(Gravity.CENTER_HORIZONTAL);
        footer.setBackgroundColor(Ui.PAGE);
        footer.setVisibility(View.GONE);

        newTaskWrap = new NarrowColumn(this, HomeViews.MAX_WIDTH_DP);
        int hPad = Ui.dp(this, 20), vPad = Ui.dp(this, 8);
        newTaskWrap.setPadding(hPad, vPad, hPad, vPad);
        newTaskWrap.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.NEW_TASK, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpNewActivity.start(PhoneActivity.this); }
        }));
        LinearLayout.LayoutParams newParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        newParams.gravity = Gravity.CENTER_HORIZONTAL;
        footer.addView(newTaskWrap, newParams);

        View border = new View(this);
        border.setBackgroundColor(Ui.DECORATIVE_BORDER);
        border.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        footer.addView(border, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, Ui.dp(this, 1))));

        tabBarWrap = Ui.column(this);
        tabBarWrap.setBackgroundColor(Ui.SURFACE);
        tabBarWrap.setGravity(Gravity.CENTER_HORIZONTAL);
        NarrowColumn tabCol = new NarrowColumn(this, HomeViews.MAX_WIDTH_DP);
        LinearLayout tabRow = Ui.row(this);
        tabRow.setPadding(Ui.dp(this, 16), Ui.dp(this, 6), Ui.dp(this, 16), Ui.dp(this, 6));

        tabTasksView = buildTabButton(Wording.TAB_TASKS, false, new View.OnClickListener() {
            @Override public void onClick(View view) { selectTab(TAB_TASKS); }
        });
        tabTasksLabel = (TextView) tabTasksView.getChildAt(0);
        LinearLayout.LayoutParams leftParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        leftParams.rightMargin = Ui.dp(this, 6);
        tabRow.addView(tabTasksView, leftParams);

        tabDeviceView = buildTabButton(Wording.TAB_DEVICE, true, new View.OnClickListener() {
            @Override public void onClick(View view) { selectTab(TAB_DEVICE); }
        });
        tabDeviceLabel = (TextView) tabDeviceView.getChildAt(0);
        tabDeviceDot = tabDeviceView.getChildAt(1);
        LinearLayout.LayoutParams rightParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        rightParams.leftMargin = Ui.dp(this, 6);
        tabRow.addView(tabDeviceView, rightParams);

        tabCol.addView(tabRow);
        LinearLayout.LayoutParams colParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        colParams.gravity = Gravity.CENTER_HORIZONTAL;
        tabBarWrap.addView(tabCol, colParams);
        footer.addView(tabBarWrap, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(footer, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
    }

    private LinearLayout buildTabButton(String title, boolean withDot, View.OnClickListener onClick) {
        LinearLayout tab = Ui.row(this);
        tab.setGravity(Gravity.CENTER);
        tab.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        tab.setPadding(Ui.dp(this, 12), Ui.dp(this, 8), Ui.dp(this, 12), Ui.dp(this, 8));
        tab.setClickable(true);
        tab.setFocusable(true);
        tab.setOnClickListener(onClick);
        TextView label = Ui.text(this, title, Ui.SP_SECONDARY, Ui.MUTED, false);
        label.setSingleLine(true);
        label.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        tab.addView(label);
        if (withDot) {
            View dot = new View(this);
            dot.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            dot.setVisibility(View.GONE);
            LinearLayout.LayoutParams dpParams = new LinearLayout.LayoutParams(Ui.dp(this, 8), Ui.dp(this, 8));
            dpParams.leftMargin = Ui.dp(this, 6);
            tab.addView(dot, dpParams);
        }
        return tab;
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent.hasExtra("link")) useLink(intent);
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt("mode", mode);
        out.putInt("phase", phase);
        out.putInt("active_tab", activeTab);
        out.putString("search_query", searchQuery);
        out.putString("agent_filter", agentFilter);
        out.putBoolean("again_from_agent", againFromAgent);
        if (card != null) {
            out.putString("card_harness", card.harness);
            out.putString("card_provider", card.provider);
        }
        out.putString("login_id", loginId);
        out.putInt("login_gen", loginGeneration);
        out.putString("last_sentence", lastSentence);
        out.putString("busy_login", busyLoginId);
        out.putString("busy_agent", busyAgent);
        if (lastReply != null) out.putString("last_reply", lastReply.toString());
        pageLink.save(new SignInLink.Sink() {
            @Override public void putBoolean(String key, boolean value) { out.putBoolean(key, value); }
            @Override public void putString(String key, String value) { out.putString(key, value); }
        });
    }

    @Override protected void onRestoreInstanceState(Bundle saved) {
        super.onRestoreInstanceState(saved);
        if (saved == null) return;
        mode = saved.getInt("mode", MODE_HOME);
        phase = saved.getInt("phase", PHASE_GUIDE);
        activeTab = saved.getInt("active_tab", TAB_TASKS);
        searchQuery = saved.getString("search_query", "");
        agentFilter = saved.getString("agent_filter", "");
        againFromAgent = saved.getBoolean("again_from_agent", false);
        String harness = saved.getString("card_harness");
        String provider = saved.getString("card_provider");
        card = null;
        if (harness != null) {
            for (Card c : CARDS) if (c.harness.equals(harness) && (provider == null ? c.provider == null : provider.equals(c.provider))) card = c;
        }
        // A saved sign-in of an agent this version does not offer (paused, or unknown) has no card: drop its context and show the list.
        boolean stale = SignInRestore.mode(mode, MODE_SIGN_IN, MODE_SIGN_INS, card != null) != mode || SignInRestore.mode(mode, MODE_SIGNED_IN, MODE_SIGN_INS, card != null) != mode;
        if (stale) { mode = MODE_SIGN_INS; phase = PHASE_GUIDE; }
        loginId = stale ? null : saved.getString("login_id");
        loginGeneration = saved.getInt("login_gen", 0);
        lastSentence = stale ? null : saved.getString("last_sentence");
        busyLoginId = saved.getString("busy_login");
        busyAgent = saved.getString("busy_agent");
        String replyText = stale ? null : saved.getString("last_reply");
        if (replyText != null) {
            try { lastReply = new JSONObject(replyText); } catch (JSONException ignored) {}
        }
        pageLink.restore(new SignInLink.Source() {
            @Override public boolean getBoolean(String key, boolean fallback) { return saved.getBoolean(key, fallback); }
        });
        renderBody();
        if (mode == MODE_SIGN_IN && phase == PHASE_RUNNING && loginId != null) {
            pollFresh();
        }
    }

    /** The real link, or the scripted one if a test started this screen with link=scripted (lab extras, set over adb); link=real goes back. */
    private void useLink(Intent intent) {
        if (link != null) { link.setObserver(null); link.stop(); }
        String which = intent.getStringExtra("link");
        if ("scripted".equals(which)) {
            TaskActivity.forget(this); // a test run starts with no task kept from the one before
            AwayActivity.forget(this); // ... and with no away setup, no first success and no reminder
            if (!intent.getBooleanExtra("keep_sign_ins", false)) forgetSignIns(this); // ... and with no sign-in remembered, unless a test checks the memory
            Link.App.script(new ScriptedLink(intent.getStringExtra("state"), intent.getStringExtra("login"), intent.getStringExtra("host"),
                intent.getStringExtra("job"), intent.getStringExtra("away"), intent.getStringExtra("accounts")));
        } else {
            Link.App.useReal(); // no extra, or link=real: a scripted link left by an earlier test run is dropped
        }
        try {
            link = Link.App.get(this);
            if ("scripted".equals(which)) {
                seedHome(intent.getStringExtra("seed"), link.paired());
            } else {
                // Lab only: link=real with away=<tokens> keeps the real connection and judges where the phone is by a scripted network, with the away setup seeded
                // (an emulator cannot be away from home: phone_client_test.py away_unreachable). Any other start puts Android's own network back.
                String awayTokens = intent.getStringExtra("away");
                Link.App.labNetwork(awayTokens == null ? null : ScriptedLink.networkOf(ScriptedLink.tokens(awayTokens)));
                if (awayTokens != null) seedHome(intent.getStringExtra("seed"), link.paired());
            }
        } catch (IOException keyProblem) {
            link = null;
            header.removeAllViews();
            body.removeAllViews();
            body.addView(Ui.text(this, Wording.PAIR_FAILED, 16, Ui.BAD, false));
            return;
        }
        mode = MODE_HOME; headerKey = ""; notice = null; accounts = null; health = null; boardAsked = false; boardUnread = false; boardHeard = false;
        activeTab = TAB_TASKS; searchQuery = ""; agentFilter = ""; filterKey = ""; boardInfo = ""; boardNotice = "";
        collapsed.clear();
        abortChecks();
        tried.clear();
        if (resumed) attach();
        renderAll();
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        if (link == null) return;
        String carried = AcpApp.takeNotice();
        if (carried != null || !boardInfo.isEmpty()) boardInfo = carried == null ? "" : carried;
        boardNotice = ""; // a delete failure is said once; coming back, it is old news and must not sit beside a carried success line
        attach();
        renderAll();
        main.postDelayed(ticker, TICK_MILLIS);
        if (mode != MODE_SIGN_IN) refreshData(); else pollFresh();
    }

    @Override protected void onPause() {
        resumed = false;
        notice = null; // "Paired with ..." is said once: it is gone when this screen is left (R4-18)
        abortChecks();
        main.removeCallbacks(ticker);
        main.removeCallbacks(pollTask);
        if (link != null) { link.setObserver(null); link.stop(); }
        super.onPause();
    }

    @Override protected void onDestroy() {
        checker.shutdownNow();
        worker.shutdownNow();
        super.onDestroy();
    }

    /** Back is a step except on home (the root when no search or Device tab is active) and the unpaired screen; see the Back audit in docs/PHONE_CLIENT.md. */
    @Override protected void onBackStep() {
        if (mode == MODE_SIGN_IN) {
            boolean toAgent = againFromAgent && card != null; // "Sign in again" came from the agent's own screen: Back returns there (e2e, 21 November 2026)
            cancelLogin(); leaveSignIn();
            if (toAgent) { mode = MODE_SIGNED_IN; renderBody(); } // the screen it came from, whatever the account list says now
            return;
        }
        if (mode == MODE_SIGNED_IN) { mode = MODE_SIGN_INS; renderBody(); return; }
        if (mode == MODE_SIGN_INS) { mode = MODE_HOME; renderBody(); return; }
        if (mode == MODE_HOME && "home".equals(bodyKey)) {
            if (activeTab == TAB_TASKS && !searchQuery.trim().isEmpty()) {
                searchQuery = "";
                if (searchBar != null) { searchBar.setQuerySilent(""); searchBar.input.clearFocus(); }
                attentionKey = "";
                updateBackStep();
                updateAttention();
                return;
            }
            if (activeTab == TAB_DEVICE) { selectTab(TAB_TASKS); return; }
        }
        if ("pair".equals(bodyKey)) backToRole(); // R2-03: Back on the pairing screen is the role question again
    }

    private void updateBackStep() {
        boolean hasSearch = "home".equals(bodyKey) && activeTab == TAB_TASKS && !searchQuery.trim().isEmpty();
        boolean deviceTab = "home".equals(bodyKey) && activeTab == TAB_DEVICE;
        backStep(mode != MODE_HOME || "pair".equals(bodyKey) || hasSearch || deviceTab);
    }

    /** The loop runs only while this screen is in front (section 3A.1: in the background the app polls nothing). */
    private void attach() {
        link.setObserver(new PhoneLink.Listener() {
            @Override public void onConnection(PhoneLink.Connection connection) {
                main.post(new Runnable() { @Override public void run() { if (resumed) { refreshView(); updateAttention(); if (connectedNow()) refreshData(); } } });
            }
        });
        link.start();
    }

    private boolean connectedNow() { return link != null && link.connection().state == PhoneLink.State.CONNECTED; }

    // --- the connection (3A.4) -----------------------------------------------------------------------------------------------------

    private void renderAll() {
        updateHeader();
        renderBody();
    }

    /**
     * What the body shows for the connection now: the pairing screen, nothing (unpaired: the header has the button), or home in one of its two
     * forms: "setup" until a sign-in has worked ({@link #signInWorked}), then "home".
     */
    private String bodyKeyNow() {
        if (link.paired() == null) return "pair";
        if (link.connection().state == PhoneLink.State.UNPAIRED) return "unpaired";
        return signInWorked() ? "home" : "setup";
    }

    private static boolean isHome(String key) { return "home".equals(key) || "setup".equals(key); }

    /** The header, and the body if the connection changed what it should show. Called when the link reports a change and once a second. */
    private void refreshView() {
        if (link == null) return;
        PhoneLink.Pairing pairing = link.paired();
        if (pairing == null || link.connection().state == PhoneLink.State.UNPAIRED) { // the shared task record learns of it wherever it is seen
            TaskActivity.record(this).revoked(pairing == null ? null : pairing.devicePin);
        }
        updateHeader();
        if (mode != MODE_SIGN_IN && !bodyKeyNow().equals(bodyKey)) renderBody();
        if (mode == MODE_HOME) { updateSetup(); updateHealth(); updateTimes(); updateSetupBoard(); }
    }

    /** Rebuilt only when the state (or the 30-second or five-minute step of RECONNECTING) changes, so a tap is never lost to a redraw. */
    private void updateHeader() {
        if (link == null) return;
        PhoneLink.Connection connection = link.connection();
        PhoneLink.Pairing pairing = link.paired();
        String shownTitle = Wording.phoneTitle(pairing == null ? null : pairing.deviceName);
        if (!shownTitle.contentEquals(titleView.getText())) titleView.setText(shownTitle);
        // D31 and the owner, 28 October 2026: away from the home Wi-Fi, with internet on this phone, the words point to the away setup after about
        // 30 seconds; with no internet on this phone they say so; on the home Wi-Fi (or unsure) the wait stays 5 minutes. AwaySetup.outage decides.
        AwaySetup.Failure outage = null;
        if (connection.state == PhoneLink.State.RECONNECTING && pairing != null) outage = awayFailure(pairing, System.currentTimeMillis() - connection.sinceMillis);
        boolean longOutage = outage != null;
        AwaySetup.Failure failure = longOutage ? outage : AwaySetup.Failure.ORDINARY;
        boolean hostOff = failure == AwaySetup.Failure.AWAY_DEVICE_TAILSCALE && link.hostTailscaleOff();
        String key = connection.state + (longOutage ? "-long" : "") + (pairing == null ? "-none" : "") + "-" + failure + (hostOff ? "-hostoff" : "");
        if (key.equals(headerKey)) return;
        headerKey = key;
        header.removeAllViews();
        haveDot = false;
        fillDot(dotSlot);
        fillDot(frameDot);
        titleView.setPadding(0, 0, 0, 0);
        if (pairing == null || connection.state == PhoneLink.State.NOT_PAIRED) return;
        String device = pairing.deviceName;
        int color;
        String description;
        switch (connection.state) {
            case CONNECTED: color = Ui.GOOD; description = Wording.STATE_CONNECTED; break;
            case UNPAIRED: color = Ui.BAD; description = Wording.STATE_UNPAIRED; break;
            default: color = Ui.NEEDS_WORD; description = Wording.STATE_RECONNECTING; break;
        }
        haveDot = true; dotColor = color; dotDescription = description; // one line says both: the dot and the device's name, once (owner, 11 November 2026)
        fillDot(dotSlot);
        fillDot(frameDot);
        titleView.setPadding(Ui.dp(this, 10), 0, 0, 0);
        if (connection.state == PhoneLink.State.RECONNECTING) {
            header.addView(Ui.text(this, longOutage ? Wording.longOutage(failure, device, hostOff) : Wording.reconnecting(device), 15, Ui.TEXT, false), Ui.wide(this, 8));
            final String devicePin = pairing.devicePin;
            if (failure == AwaySetup.Failure.AWAY_NEVER_SET_UP || failure == AwaySetup.Failure.ORDINARY_WITH_SETUP_HINT) {
                header.addView(Ui.button(this, Ui.Kind.TONAL, Wording.AWAY_PHONE_TITLE, new View.OnClickListener() {
                    @Override public void onClick(View view) {
                        AwayActivity.setup(PhoneActivity.this).start(devicePin);
                        startActivity(AwayActivity.intent(PhoneActivity.this));
                    }
                }), Ui.wide(this, 4));
            } else if (failure == AwaySetup.Failure.AWAY_SET_UP || failure == AwaySetup.Failure.ORDINARY_WITH_TAILSCALE_HINT) {
                header.addView(Ui.button(this, Ui.Kind.OUTLINE, AwayWording.OPEN_TAILSCALE, new View.OnClickListener() {
                    @Override public void onClick(View view) { AwayViews.openTailscale(PhoneActivity.this); }
                }), Ui.wide(this, 4));
            }
            header.addView(Ui.button(this, Ui.Kind.TONAL, Wording.TRY_NOW, new View.OnClickListener() {
                @Override public void onClick(View view) { link.reconnectNow(); }
            }), Ui.wide(this, 4));
        } else if (connection.state == PhoneLink.State.UNPAIRED) {
            header.addView(Ui.text(this, Wording.UNPAIRED, 15, Ui.TEXT, false), Ui.wide(this, 8));
            header.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.PAIR, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    PhoneLink.Pairing revoked = link.paired();
                    final String revokedPin = revoked == null ? null : revoked.devicePin;
                    worker.submit(new Runnable() { @Override public void run() {
                        TaskActivity.record(PhoneActivity.this).revoked(revokedPin); // a request in flight stays UNKNOWN; pairing again does not send it
                        try { link.forget(); } catch (IOException ignored) { /* the screen shows what the link says next */ }
                        AcpOutputsProvider.purgeBackend(PhoneActivity.this, null); // unpaired: no opened copy of the agent's files stays on this phone
                        main.post(new Runnable() { @Override public void run() { headerKey = ""; renderAll(); } });
                    } });
                }
            }), Ui.wide(this, 4));
        }
    }

    // --- the body: pairing or home -------------------------------------------------------------------------------------------------

    private void renderBody() {
        body.removeAllViews();
        cardState.clear(); cardButton.clear(); cardBadge.clear(); healthBox = null; moreBox = null; attentionBox = null; summaryText = null; shieldBox = null; shieldKey = ""; prefsRow = null; awayRow = null; frameDot = null;
        boardStatusBox = null; filterChips = null; filterScroll = null; searchBar = null; filterKey = "";
        awayKey = ""; attentionKey = ""; healthKey = ""; attentionTimes.clear();
        setupBoard = null;
        placeHeader(page, 1); // the reconnecting header sits under the title line; home moves it into its framed area
        renderBodyNow();
        applyTitle();
        updateBackStep();
    }

    private void renderBodyNow() {
        if (mode == MODE_SIGN_IN) { buildSignIn(); return; }
        if (mode == MODE_SIGN_INS && isHome(bodyKeyNow())) { bodyKey = bodyKeyNow(); buildSignIns(); return; }
        if (mode == MODE_SIGNED_IN && card != null && isHome(bodyKeyNow())) {
            bodyKey = bodyKeyNow();
            if (card.harness.equals(signedOutHarness)) buildSignedOut(); else buildSignedIn();
            return;
        }
        mode = MODE_HOME;
        bodyKey = bodyKeyNow();
        if (!"home".equals(bodyKey)) activeTab = TAB_TASKS; // the tabs exist only on the task-first home: a later return to it opens on Tasks
        switch (bodyKey) {
            case "pair": renderPairing(); break;
            case "home": case "setup": renderHome(); break;
            case "unpaired": renderUnpaired(); break;
            default: break;
        }
    }

    /** Moves the reconnecting header into {@code parent} (the page, or home's framed area) at {@code index}. */
    private void placeHeader(LinearLayout parent, int index) {
        ViewGroup old = (ViewGroup) header.getParent();
        if (old == parent && parent.indexOfChild(header) == index) return;
        if (old != null) old.removeView(header);
        parent.addView(header, Math.min(index, parent.getChildCount()), Ui.wide(this, 8));
    }

    /** The connection dot (colour and words of the state the header last drew) in a slot, or nothing while this phone is not paired. */
    private void fillDot(LinearLayout slot) {
        if (slot == null) return;
        slot.removeAllViews();
        if (haveDot) slot.addView(Ui.dot(this, dotColor, dotDescription));
    }

    /**
     * The title line: on home's two forms the device's name and dot are inside the framed area, so the line holds only Settings, at the right
     * (R4-18); everywhere else (the sign-in screens, the pairing screen, the unpaired page) it keeps the dot and the name, and the unpaired page
     * keeps Settings too. Settings is there only while this phone is paired.
     */
    private void applyTitle() {
        boolean tabbedHome = mode == MODE_HOME && "home".equals(bodyKey);
        if (titleRow != null) titleRow.setVisibility(tabbedHome ? View.GONE : View.VISIBLE);
        boolean homeForm = mode == MODE_HOME && (isHome(bodyKey) || "unpaired".equals(bodyKey));
        boolean paired = link != null && link.paired() != null && link.connection().state != PhoneLink.State.NOT_PAIRED;
        boolean settings = paired && homeForm && !tabbedHome;
        dotSlot.setVisibility(homeForm ? View.GONE : View.VISIBLE);
        titleView.setVisibility(homeForm ? View.GONE : View.VISIBLE);
        settingsButton.setVisibility(settings ? View.VISIBLE : View.GONE);
        updateFooter();
    }

    private void selectTab(int tab) {
        if (activeTab == tab && mode == MODE_HOME && "home".equals(bodyKey)) return;
        activeTab = tab;
        if (scroll != null) scroll.scrollTo(0, 0);
        renderBody();
    }

    private void updateFooter() {
        if (footer == null) return;
        boolean show = mode == MODE_HOME && "home".equals(bodyKey);
        footer.setVisibility(show ? View.VISIBLE : View.GONE);
        if (newTaskWrap != null) newTaskWrap.setVisibility(show && activeTab == TAB_TASKS ? View.VISIBLE : View.GONE);
        if (show) updateTabBadge();
    }

    /** Restyles the two tabs and the attention dot; touches the views only when the tab, or whether an offer waits, changed (it runs every second). */
    private void updateTabBadge() {
        if (tabTasksView == null || tabDeviceView == null) return;
        boolean[] pending = pendingAttention();
        boolean anyPending = pending[0];
        boolean keyDue = pending[1];
        String key = activeTab + "-" + anyPending + "-" + keyDue;
        if (key.equals(tabKey)) return;
        tabKey = key;
        styleTab(tabTasksView, tabTasksLabel, activeTab == TAB_TASKS, Wording.TAB_TASKS, false);
        styleTab(tabDeviceView, tabDeviceLabel, activeTab == TAB_DEVICE, Wording.TAB_DEVICE, anyPending);
        if (tabDeviceDot != null) {
            if (anyPending) {
                GradientDrawable oval = new GradientDrawable();
                oval.setShape(GradientDrawable.OVAL);
                oval.setColor(keyDue ? Ui.NEEDS_WORD : Ui.ACCENT);
                tabDeviceDot.setBackground(oval);
                tabDeviceDot.setVisibility(View.VISIBLE);
            } else {
                tabDeviceDot.setVisibility(View.GONE);
            }
        }
    }

    private void styleTab(LinearLayout tab, TextView label, boolean selected, String title, boolean attention) {
        GradientDrawable pill = new GradientDrawable();
        pill.setCornerRadius(Ui.dp(this, 12));
        pill.setColor(selected ? Ui.USER_BG : android.graphics.Color.TRANSPARENT);
        tab.setBackground(pill);
        label.setTextColor(selected ? Ui.ACCENT : Ui.MUTED);
        label.setTypeface(selected ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        tab.setSelected(selected);
        tab.setContentDescription(Wording.tabDescription(title, selected, attention));
    }

    private boolean[] pendingAttention() {
        if (link == null || !"home".equals(bodyKey)) return new boolean[] {false, false};
        PhoneLink.Pairing pairing = link.paired();
        if (pairing == null) return new boolean[] {false, false};
        String pin = pairing.devicePin;
        AwaySetup setup = AwayActivity.setup(this);
        long now = System.currentTimeMillis();
        boolean keyDue = setup.reminderDue(pin, now);
        boolean awayOffer = setup.cardVisible(pin);
        boolean prefsOffer = AcpApp.preferences(this).cardVisible();
        return new boolean[] {keyDue || awayOffer || prefsOffer, keyDue};
    }

    /** R2-02, R2-03: Back to the role question, what the other device must show first, then the scan. */
    private void renderPairing() {
        Button back = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.BACK_TO_ROLE, new View.OnClickListener() {
            @Override public void onClick(View view) { backToRole(); }
        });
        back.setContentDescription(Wording.BACK_TO_ROLE_DESCRIPTION);
        back.setMinWidth(0); // a text button keeps Android's 88 dp minimum and centres its words: without it the arrow sits indented
        back.setMinimumWidth(0);
        back.setPadding(0, back.getPaddingTop(), Ui.dp(this, 16), back.getPaddingBottom()); // the arrow lines up with the title below it
        body.addView(back, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        TextView heading = Ui.text(this, Wording.PAIR_PHONE_TITLE, 20, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        body.addView(heading, Ui.wide(this, 4));
        TextView first = Ui.text(this, "", 16, Ui.TEXT, false);
        first.setText(Ui.marked(Wording.PAIR_PHONE_FIRST));
        body.addView(first, Ui.wide(this, 8));
        TextView then = Ui.text(this, "", 16, Ui.TEXT, false);
        then.setText(Ui.marked(Wording.PAIR_PHONE_STEPS));
        body.addView(then, Ui.wide(this, 12));
        body.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.SCAN_OR_TYPE, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivityForResult(new Intent(PhoneActivity.this, ScanActivity.class), SCAN_REQUEST); }
        }), Ui.wide(this, 16));
        if (notice != null) body.addView(Ui.text(this, notice, 15, Ui.BAD, false), Ui.wide(this, 12));
        addLicences(24);
    }

    /** The role question again (this phone is not paired, so nothing is lost): the first screen, with no role stored. */
    private void backToRole() {
        Role.forget(PhoneActivity.this);
        startActivity(new Intent(PhoneActivity.this, FirstRunActivity.class));
        finish();
    }

    /** R2-06: the licences are reachable from the foot of the pairing screen and of home (they left home's More menu, which is gone). */
    private void addLicences(int topMarginDp) {
        Button licences = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.LICENCES_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new android.content.Intent(PhoneActivity.this, LicencesActivity.class)); }
        });
        licences.setTextSize(Ui.SP_SECONDARY);
        body.addView(licences, Ui.wide(this, topMarginDp));
        Button privacy = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.PRIVACY_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpBrowser.privacy(PhoneActivity.this); }
        });
        privacy.setTextSize(Ui.SP_SECONDARY);
        body.addView(privacy, Ui.wide(this, 0));
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == SETTINGS_REQUEST) {
            if (result == RESULT_FIRST_USER) { finish(); return; } // Settings started the role question again
            if (result == RESULT_OK && link != null) { abortChecks(); tried.clear(); notice = Wording.refreshed(homeDevice()); renderBody(); refreshData(); } // Refresh: ask the device again, sign-in checks included; home says so (R6-46)
            return;
        }
        if (request != SCAN_REQUEST || result != RESULT_OK || data == null) return;
        if (data.getBooleanExtra(ScanActivity.EXTRA_PAIRED, false)) { // the scan screen paired with a typed short code; the link holds the pairing
            if (link != null && link.paired() != null) afterPairing(link.paired(), null);
            return;
        }
        final String uri = data.getStringExtra(ScanActivity.EXTRA_URI);
        if (uri == null || link == null) return;
        notice = null;
        accounts = null; health = null; boardBackends = new java.util.ArrayList<>(); boardAsked = false; boardUnread = false; boardHeard = false; // what the device answered before belongs to the pairing being replaced
        body.removeAllViews();
        body.addView(Ui.text(this, Wording.PAIRING, 16, Ui.MUTED, false));
        final String name = Build.MODEL == null || Build.MODEL.trim().isEmpty() ? Wording.PHONE_NAME_FALLBACK : Build.MODEL.trim();
        worker.submit(new Runnable() { @Override public void run() {
            String failure = null;
            PhoneLink.Pairing paired = null;
            try { paired = link.pair(uri, name); } catch (IOException failed) { failure = Wording.PAIR_FAILED; }
            final String shownFailure = failure;
            final PhoneLink.Pairing result = paired;
            main.post(new Runnable() { @Override public void run() { afterPairing(result, shownFailure); } });
        } });
    }

    /** The screen after a pairing attempt: "Paired with ..." and the first reads of the device, or the failure sentence. */
    private void afterPairing(PhoneLink.Pairing result, String shownFailure) {
        accounts = null; health = null; boardBackends = new java.util.ArrayList<>(); boardAsked = false; boardUnread = false; boardHeard = false; // what the device answered before belongs to the pairing being replaced
        notice = result != null ? Wording.pairedWith(result.deviceName) : shownFailure;
        boardInfo = ""; boardNotice = ""; searchQuery = ""; agentFilter = ""; filterKey = ""; attentionKey = ""; collapsed.clear(); // the board of the pairing being replaced is not this one's
        if (searchBar != null) searchBar.setQuerySilent("");
        headerKey = "";
        if (result != null) link.start();
        renderAll();
        if (result != null) refreshData();
    }

    /** Area 1's frame with the device line (the dot and the name), optional Settings button, state line, "Paired with ..." and reconnecting header. */
    private LinearLayout deviceFrame(boolean withSettings) {
        LinearLayout frame = Ui.card(this);
        LinearLayout line = Ui.row(this);
        line.setGravity(Gravity.CENTER_VERTICAL);
        frameDot = Ui.row(this);
        fillDot(frameDot);
        line.addView(frameDot);
        TextView name = Ui.text(this, Wording.phoneTitle(homeDevice()), 20, Ui.TEXT, true);
        name.setAccessibilityHeading(true);
        name.setPadding(Ui.dp(this, 10), 0, 0, 0);
        line.addView(name, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (withSettings) {
            line.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.SETTINGS, new View.OnClickListener() {
                @Override public void onClick(View view) { startActivityForResult(new Intent(PhoneActivity.this, PhoneSettingsActivity.class).putExtra(PhoneSettingsActivity.EXTRA_DEVICE, homeDevice()), SETTINGS_REQUEST); }
            }));
        }
        frame.addView(line);
        healthBox = Ui.column(this);
        frame.addView(healthBox, Ui.wide(this, 2));
        if (notice != null) frame.addView(Ui.text(this, notice, 15, Ui.GOOD, true), Ui.wide(this, 6)); // "Paired with ..." says it once; it goes when this screen is left
        placeHeader(frame, frame.getChildCount());
        return frame;
    }

    /** The spare device unpaired this phone: the device line says so, with the filled Pair (in the header); nothing else. */
    private void renderUnpaired() {
        body.addView(deviceFrame(false));
    }

    /**
     * Home (D94): before a sign-in has worked ({@link #signInWorked}, R2-07), a single column with the sign-in card and Away row. Once a sign-in worked,
     * two bottom tabs: Tasks (default: compact device card, search, agent filters, all 4 board groups, pinned New task) and Device & Setup (device health,
     * import shortcut, Sign-ins, Preferences, Away from home).
     */
    private void renderHome() {
        boolean tasks = !"setup".equals(bodyKey);
        if (!tasks) {
            LinearLayout frame = deviceFrame(false);
            addSetupCard(frame);
            body.addView(frame);
            TextView heading = Ui.text(this, Wording.SETUP_TITLE, Ui.SP_SECONDARY, Ui.MUTED, true);
            heading.setAccessibilityHeading(true);
            body.addView(heading, Ui.wide(this, 20));
            LinearLayout setup = Ui.card(this);
            awayRow = Ui.column(this);
            setup.addView(awayRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            body.addView(setup, Ui.wide(this, 6));
            updateSetup();
            updateCards();
            updateHealth();
            return;
        }
        if (activeTab == TAB_DEVICE) {
            renderDeviceTab();
            return;
        }
        renderTasksTab();
    }

    private void renderTasksTab() {
        body.addView(deviceFrame(true));
        boardStatusBox = Ui.column(this);
        body.addView(boardStatusBox, Ui.wide(this, 6));
        renderBoardStatus();
        searchBar = BoardViews.searchBar(this, searchQuery, new BoardViews.SearchListener() {
            @Override public void onQueryChanged(String query) {
                searchQuery = query;
                updateBackStep();
                updateAttention();
            }
        });
        searchBar.view.setVisibility(View.GONE);
        body.addView(searchBar.view, Ui.wide(this, 10));
        filterScroll = new HorizontalScrollView(this);
        filterScroll.setHorizontalScrollBarEnabled(false);
        filterChips = Ui.row(this);
        filterScroll.addView(filterChips);
        filterScroll.setVisibility(View.GONE);
        body.addView(filterScroll, Ui.wide(this, 2));
        attentionBox = Ui.column(this);
        body.addView(attentionBox, Ui.wide(this, 6));
        updateAttention();
        updateHealth();
        updateTabBadge();
    }

    private void renderDeviceTab() {
        LinearLayout top = Ui.row(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        TextView title = Ui.text(this, Wording.TAB_DEVICE, Ui.SP_TITLE, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        top.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        top.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.SETTINGS, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivityForResult(new Intent(PhoneActivity.this, PhoneSettingsActivity.class).putExtra(PhoneSettingsActivity.EXTRA_DEVICE, homeDevice()), SETTINGS_REQUEST); }
        }));
        body.addView(top);
        LinearLayout frame = deviceFrame(false);
        frame.addView(HomeViews.divider(this, 10));
        LinearLayout importRow = Ui.row(this);
        importRow.setGravity(Gravity.CENTER_VERTICAL);
        importRow.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        importRow.setBackground(Ui.ripple(this));
        importRow.setClickable(true);
        importRow.setFocusable(true);
        importRow.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(PhoneActivity.this, AcpImportActivity.class)); }
        });
        TextView importLabel = Ui.text(this, AcpWording.IMPORT_BUTTON, Ui.SP_SECONDARY, Ui.ACCENT, true);
        importRow.addView(importLabel, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        View chevron = Glyphs.icon(this, Glyphs.Icon.CHEVRON, Ui.ACCENT);
        chevron.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        importRow.addView(chevron);
        frame.addView(importRow, Ui.wide(this, 2));
        body.addView(frame, Ui.wide(this, 10));

        TextView heading = Ui.text(this, Wording.SETUP_TITLE, Ui.SP_SECONDARY, Ui.MUTED, true);
        heading.setAccessibilityHeading(true);
        body.addView(heading, Ui.wide(this, 18));
        LinearLayout setup = Ui.card(this);
        setup.addView(signInsRow());
        setup.addView(HomeViews.divider(this, 8));
        prefsRow = Ui.column(this);
        setup.addView(prefsRow, Ui.wide(this, 4));
        setup.addView(HomeViews.divider(this, 8));
        awayRow = Ui.column(this);
        setup.addView(awayRow, Ui.wide(this, 4));
        body.addView(setup, Ui.wide(this, 6));
        updateSetup();
        updateCards();
        updateHealth();
        updateTabBadge();
    }

    private void renderBoardStatus() {
        if (boardStatusBox == null) return;
        boardStatusBox.removeAllViews();
        if (!boardInfo.isEmpty()) boardStatusBox.addView(Ui.text(this, boardInfo, Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(this, 4));
        if (!boardNotice.isEmpty()) boardStatusBox.addView(Ui.text(this, boardNotice, Ui.SP_SECONDARY, Ui.BAD, false), Ui.wide(this, 4));
    }

    /** Home before a sign-in has worked, inside area 1: the sign-in card's words and its one filled button, and the board's entry while the state is not known. */
    private void addSetupCard(LinearLayout frame) {
        TextView heading = Ui.text(this, Wording.SETUP_SIGN_IN_TITLE, Ui.SP_HEADING, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        frame.addView(heading, Ui.wide(this, 12));
        TextView why = Ui.text(this, "", Ui.SP_BODY, Ui.TEXT, false);
        why.setText(Ui.marked(Wording.SETUP_SIGN_IN_WHY));
        frame.addView(why, Ui.wide(this, 6));
        frame.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.SIGN_IN, new View.OnClickListener() {
            @Override public void onClick(View view) { mode = MODE_SIGN_INS; renderBody(); }
        }), Ui.wide(this, 12));
        setupBoard = Ui.column(this);
        frame.addView(setupBoard, Ui.wide(this, 4));
        updateSetupBoard();
    }

    /** The board stays reachable on the setup home while the device cannot be asked or has not answered yet (the tasks may exist; unknown is not "none"). */
    private void updateSetupBoard() {
        if (setupBoard == null) return;
        boolean show = accounts == null || !connectedNow();
        if (show == (setupBoard.getChildCount() > 0)) return; // a tap is never lost to a redraw
        setupBoard.removeAllViews();
        if (show) setupBoard.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_BOARD, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(PhoneActivity.this, AcpBoardActivity.class)); }
        }), Ui.wide(this, 0));
    }

    /**
     * R2-07: whether a sign-in has worked with the paired device, the switch between the two forms of home. Any supported account (every card,
     * the More ones included) that the device reports as worked ({@link SignInProof#worked}), or a Linux mode this phone is enrolled with: its
     * agents sign in inside Linux mode, the way a laptop does (D3), and GET /v1/accounts is the app backend's alone, so the phone cannot see
     * those sign-ins and must not hide New task and the board from them. Once seen, it is remembered for that device (by its pin), so a cold
     * start that is still reconnecting opens on the task-first home. Unknown (no answer yet) and never seen: the setup home.
     */
    private boolean signInWorked() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        if (pairing == null) return false;
        android.content.SharedPreferences proof = getSharedPreferences(PROOF_PREFS, MODE_PRIVATE);
        if (proof.getBoolean(pairing.devicePin, false)) return true;
        if (!accountsShowWorked() && !linuxEnrolled()) return false;
        proof.edit().putBoolean(pairing.devicePin, true).apply();
        return true;
    }

    private boolean accountsShowWorked() {
        if (accounts == null) return false;
        for (Card each : CARDS) {
            JSONObject entry = account(each);
            if (entry != null && SignInProof.worked(each.harness, entry.optString("state", "unknown"), !entry.isNull("checked"))) return true;
        }
        return false;
    }

    /** True if the device's last answer offered Linux mode and this phone is enrolled with it (the board's own list of backends). */
    private boolean linuxEnrolled() {
        for (AcpBackends.Backend backend : boardBackends) if (backend.isVm() && backend.enrolled) return true;
        return false;
    }

    /**
     * The Sign-ins row of the Set-up area (R4-03, R4-18; R6-55, owner, 20 November 2026; 21 November 2026: the count and the signed-in agents' marks, "but try to keep the shields in
     * the same line as the text if possible (will depend on screen width)"): the name, the count in words with a check mark and the arrow to the list; the
     * marks sit beside the count when they fit and wrap under it when they do not ({@link HomeViews.Flow}). The whole row is one button to the list.
     */
    private View signInsRow() {
        LinearLayout box = Ui.column(this);
        View.OnClickListener open = new View.OnClickListener() {
            @Override public void onClick(View view) { mode = MODE_SIGN_INS; notice = null; renderBody(); }
        };
        TextView[] state = new TextView[1];
        summaryMark = new android.widget.FrameLayout(this);
        summaryMark.setLayoutParams(new LinearLayout.LayoutParams(Ui.dp(this, 22), Ui.dp(this, 22)));
        box.addView(HomeViews.rowHeader(this, Wording.SIGN_INS_TITLE, "", Ui.TEXT, false, summaryMark, open, state));
        summaryText = state[0];
        shieldBox = Ui.row(this);
        shieldKey = ""; // a new row is empty: draw the marks again
        shieldBox.setVisibility(View.GONE);
        LinearLayout words = (LinearLayout) summaryText.getParent();
        words.removeView(summaryText);
        HomeViews.Flow flow = new HomeViews.Flow(this, Ui.dp(this, 10));
        flow.addView(summaryText);
        flow.addView(shieldBox);
        words.addView(flow, Ui.wide(this, 1));
        box.setClickable(true);
        box.setFocusable(true);
        box.setOnClickListener(open);
        return box;
    }

    /**
     * The sign-ins: a grid of tiles, one per agent; the advanced agents (Pi, OMP) under More only while they are not signed in (R4-03, owner, 12 November
     * 2026; 24 November 2026: "If somebody signed in, it should be there", so a signed-in agent is always in the main grid).
     * A tile is the agent's mark ({@link Glyphs}: our own monogram, not a vendor logo) with a corner badge (a check when signed in), the account's name, the agent and a short state;
     * the whole tile is the button. Titled "Sign in" and left by "Back to home", so it is not taken for home (R6-19, R6-35).
     */
    private void buildSignIns() {
        TextView heading = Ui.text(this, Wording.SIGN_IN_LIST_TITLE, Ui.SP_TITLE, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        body.addView(heading);
        TextView choices = Ui.text(this, "", 15, Ui.MUTED, false);
        choices.setText(Ui.marked(Wording.SIGN_IN_CHOICES));
        body.addView(choices, Ui.wide(this, 4));
        java.util.List<Card> main = new java.util.ArrayList<>(), more = new java.util.ArrayList<>();
        for (Card each : CARDS) (inMainGrid(each) ? main : more).add(each);
        signInsSplit = signInsSplit();
        body.addView(grid(main), Ui.wide(this, 10));
        if (!more.isEmpty()) {
            body.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.SHOW_MORE_AGENTS, new View.OnClickListener() {
                @Override public void onClick(View view) { moreShown = !moreShown; moreBox.setVisibility(moreShown ? View.VISIBLE : View.GONE); }
            }), Ui.wide(this, 10));
            moreBox = Ui.column(this);
            boolean piMore = false;
            for (Card each : more) if ("pi".equals(each.harness)) piMore = true;
            if (piMore) {
                TextView note = Ui.text(this, "", 14, Ui.MUTED, false);
                note.setText(Ui.marked(Wording.MAKER_PI)); // under "Show more agents": Pi is Earendil's, and OpenAI lists it (R6-08, R6-09)
                moreBox.addView(note);
            }
            moreBox.addView(grid(more), Ui.wide(this, 10));
            moreBox.setVisibility(moreShown ? View.VISIBLE : View.GONE);
            body.addView(moreBox, Ui.wide(this, 6));
        }
        body.addView(Ui.text(this, Wording.BRAND_DISCLAIMER, Ui.SP_CAPTION, Ui.MUTED, false), Ui.wide(this, 8));
        body.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.BACK_TO_HOME, new View.OnClickListener() {
            @Override public void onClick(View view) { activeTab = TAB_TASKS; mode = MODE_HOME; renderBody(); }
        }), Ui.wide(this, 12));
        updateCards();
    }

    /** Main grid: every agent that is signed in, and the others that are not advanced; under More: an advanced agent that is not signed in. */
    private boolean inMainGrid(Card each) {
        if (!each.more) return true;
        JSONObject entry = account(each);
        return entry != null && "signed_in".equals(entry.optString("state"));
    }

    /** The main grid's agents in order: when a new account list moves one in or out, the list is built again. */
    private String signInsSplit() {
        StringBuilder out = new StringBuilder();
        for (Card each : CARDS) if (inMainGrid(each)) out.append(each.harness).append('/').append(each.provider).append(' ');
        return out.toString();
    }

    private String signInsSplit;

    /** A scripted test run starts with no sign-in remembered for any device, and none started. */
    static void forgetSignIns(android.content.Context context) {
        context.getSharedPreferences(PROOF_PREFS, MODE_PRIVATE).edit().clear().apply();
        context.getSharedPreferences(STARTED_PREFS, MODE_PRIVATE).edit().clear().apply();
    }

    /**
     * The lab extra {@code seed} of a scripted run (phone_client_test.py): the offers and reminders home can show, set at once instead of by a
     * finished task or 150 days. Any of {@code prefs_offer}, {@code away_offer}, {@code away_works} (tested 3 days ago) and
     * {@code key_due} (tested 151 days ago). Without it, a scripted run starts with none of them.
     */
    private void seedHome(String seed, PhoneLink.Pairing pairing) {
        String list = seed == null ? "" : seed;
        AcpApp.preferences(this).resetOffer(list.contains("prefs_offer"));
        if (pairing == null) return;
        AwaySetup away = AwayActivity.setup(this);
        long now = System.currentTimeMillis(), day = 24L * 60 * 60 * 1000;
        if (list.contains("away_offer") || list.contains("away_works") || list.contains("key_due")) away.taskSucceeded(pairing.devicePin, now);
        if (list.contains("away_works")) away.testPassed(pairing.devicePin, "100.101.2.3", now - 3 * day);
        if (list.contains("key_due")) away.testPassed(pairing.devicePin, "100.101.2.3", now - 151 * day);
    }

    // --- the tasks on home --------------------------------------------------------------------------------------------------------------

    private final BoardViews.Host boardHost = new BoardViews.Host() {
        @Override public void open(AcpBoard.Row row) {
            if (row.legacy) { startActivity(new Intent(PhoneActivity.this, TaskActivity.class)); return; }
            startActivity(new Intent(PhoneActivity.this, AcpSessionActivity.class).putExtra(AcpSessionActivity.EXTRA_BACKEND, row.backend).putExtra(AcpSessionActivity.EXTRA_ID, row.id));
        }

        @Override public void menu(final AcpBoard.Row row) {
            BoardViews.showMenu(PhoneActivity.this, main, worker, boardSessions, records, row, new Runnable() {
                @Override public void run() { open(row); }
            }, new BoardViews.DeleteDone() {
                @Override public void onDone(String infoMsg, String errorMsg) {
                    boardInfo = infoMsg == null ? "" : infoMsg;
                    boardNotice = errorMsg == null ? "" : errorMsg;
                    renderBoardStatus();
                    refreshData();
                }
            });
        }
    };

    /** Asks the device for the sessions (the board's feed), on the worker, only while home is in front; the screen updates in place. */
    private void loadBoard() {
        final Link used = link;
        if (used == null) return;
        final BoardFeed.Result result = BoardFeed.fetch(this, used);
        main.post(new Runnable() { @Override public void run() {
            if (link != used) return;
            boardBackends = result.backends;
            AcpBoard.replaceSessions(boardSessions, result.fresh); // a backend that did not answer keeps no rows: nothing stale is shown as current
            if (result.skewSeconds != 0) boardSkew = result.skewSeconds;
            boardAsked = true;
            boardUnread = false; // a backend that was asked, is on, and did not answer: its tasks could not be read ("off" is an answer: no ACP there)
            for (String problem : result.failed.values()) if (!"off".equals(problem)) boardUnread = true;
            for (String problem : result.failed.values()) if (!problem.isEmpty()) boardHeard = true; // "" is no answer at all; anything else came from the device
            if (!result.fresh.isEmpty()) boardHeard = true;
            for (AcpBoard.Row row : BoardFeed.rows(PhoneActivity.this, boardBackends, boardSessions, records, AcpApp.asksLog(PhoneActivity.this), boardSkew)) {
                // The preferences offer is due after the first task THIS phone started has finished (R6-44; e2e of 21 November 2026: a new phone paired to a host with old tasks saw "Your first task is done" at once).
                if (AcpBoard.startedHereAndFinished(row, records)) AcpApp.preferences(PhoneActivity.this).taskSucceeded();
            }
            if (mode == MODE_HOME && !bodyKeyNow().equals(bodyKey)) { renderBody(); return; } // Linux mode answered: home turns task first
            updateAttention();
            updateHealth(); // the device answered: the device line must not say it did not
            updateTabBadge();
        } });
    }

    /**
     * All 4 board groups on the Tasks tab, filtered by search & agent pill, rebuilt only when what they show changes so a tap is never lost to a redraw.
     */
    private void updateAttention() {
        if (attentionBox == null) return;
        boolean up = connectedNow();
        java.util.Map<String, java.util.List<Map<String, Object>>> activeSessions = up ? boardSessions : new HashMap<String, java.util.List<Map<String, Object>>>();
        java.util.List<AcpBoard.Row> all = BoardFeed.rows(this, boardBackends, activeSessions, records, AcpApp.asksLog(this), boardSkew);
        java.util.List<AcpBoard.AgentCount> agents = AcpBoard.agentCounts(all);
        if (up && boardAsked && !boardUnread && !agentFilter.isEmpty() && !AcpBoard.hasAgent(agents, agentFilter)) agentFilter = ""; // the chosen agent has no tasks left: back to All
        if (searchBar != null) searchBar.view.setVisibility(!all.isEmpty() || !searchQuery.isEmpty() || !agentFilter.isEmpty() ? View.VISIBLE : View.GONE);
        if (filterScroll != null && filterChips != null) {
            boolean showFilter = !agents.isEmpty() || !agentFilter.isEmpty();
            filterScroll.setVisibility(showFilter ? View.VISIBLE : View.GONE);
            if (showFilter) {
                StringBuilder fk = new StringBuilder();
                fk.append(all.size()).append('|').append(agentFilter);
                for (AcpBoard.AgentCount a : agents) fk.append('|').append(a.harness).append(':').append(a.count);
                if (!fk.toString().equals(filterKey)) {
                    filterKey = fk.toString();
                    BoardViews.fillAgentChips(this, filterChips, all.size(), agents, agentFilter, new BoardViews.AgentChosen() {
                        @Override public void onAgent(String harness) {
                            agentFilter = harness;
                            updateAttention();
                        }
                    });
                }
            } else {
                filterKey = "";
            }
        }
        java.util.List<AcpBoard.Row> shown = AcpBoard.filter(all, agentFilter, searchQuery);
        boolean narrowed = AcpBoard.narrowed(agentFilter, searchQuery); // while narrowed every group with a match is open; the saved collapse is kept and applies again once it clears
        boolean partial = !all.isEmpty() && (!up || (boardAsked && boardUnread)); // some rows are here, but the host's sessions were left out (the link is not up) or a backend did not answer: the list and any search of it are incomplete
        String partialWarning = !partial ? "" : !up ? Wording.cantCheckTasks(homeDevice()) : Wording.CANT_READ_TASKS;
        boolean loading = up && !boardAsked; // connected, but the host's sessions have not been asked yet: only the phone's own rows are here, so a search of them is incomplete too
        String line = all.isEmpty() ? (!up ? Wording.cantCheckTasks(homeDevice()) : !boardAsked ? null : boardUnread ? Wording.CANT_READ_TASKS : Wording.NOTHING_NEEDS_YOU) : null;
        StringBuilder key = new StringBuilder();
        for (AcpBoard.Group group : AcpBoard.Group.values()) {
            for (AcpBoard.Row row : AcpBoard.inGroup(shown, group)) {
                key.append(row.key).append(row.state).append(row.waiting).append(row.unseen).append(row.title).append(row.reason).append(row.turnSeq).append(row.asks).append(';');
            }
        }
        key.append('|').append(line).append('|').append(all.isEmpty()).append('|').append(narrowed).append(narrowed ? "" : collapsed.toString()).append('|').append(partialWarning).append('|').append(searchQuery).append('|').append(agentFilter).append('|').append(boardBackends.size()).append('|').append(loading).append('|').append(agents.size() > 1); // the shields show whose each row is only with more than one agent listed
        if (key.toString().equals(attentionKey)) return;
        attentionKey = key.toString();
        attentionBox.removeAllViews();
        attentionTimes.clear();
        if (all.isEmpty()) {
            if (line != null) attentionBox.addView(Ui.text(this, line, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 4));
            return;
        }
        if (partial) attentionBox.addView(Ui.text(this, partialWarning, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 4));
        if (shown.isEmpty()) {
            attentionBox.addView(Ui.text(this, partial || loading ? AcpWording.BOARD_NO_MATCH_PARTIAL : AcpWording.BOARD_NO_MATCH, Ui.SP_BODY, Ui.MUTED, false), Ui.wide(this, 10));
            attentionBox.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.BOARD_CLEAR_FILTERS, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    agentFilter = "";
                    searchQuery = "";
                    if (searchBar != null) { searchBar.setQuerySilent(""); searchBar.input.clearFocus(); }
                    updateBackStep();
                    updateAttention();
                }
            }), Ui.wide(this, 8));
            return;
        }
        boolean tag = AcpBackends.usable(boardBackends).size() > 1;
        boolean shields = agents.size() > 1; // with tasks of more than one agent listed, each row shows whose it is (R6-38, as on the board; part of the key above)
        for (final AcpBoard.Group group : AcpBoard.Group.values()) {
            java.util.List<AcpBoard.Row> inGroup = AcpBoard.inGroup(shown, group);
            if (inGroup.isEmpty()) continue;
            boolean open = AcpBoard.groupOpen(collapsed, group, narrowed);
            Runnable toggle = group == AcpBoard.Group.NEEDS_YOU || narrowed ? null : new Runnable() {
                @Override public void run() {
                    if (!collapsed.remove(group)) collapsed.add(group);
                    attentionKey = "";
                    updateAttention();
                }
            };
            attentionBox.addView(BoardViews.group(this, group, inGroup, open, toggle, tag, shields, boardSkew, attentionTimes, boardHost), Ui.wide(this, 10));
        }
        updateTimes();
    }

    private void updateTimes() {
        long now = System.currentTimeMillis();
        for (BoardViews.TimeView time : attentionTimes) time.show(now, boardSkew);
    }

    /** The tiles in rows: two to a row on a phone held upright, three when the screen is wider (on its side, a tablet). */
    private View grid(java.util.List<Card> cards) {
        int columns = getResources().getConfiguration().screenWidthDp >= 520 ? 3 : 2;
        LinearLayout grid = Ui.column(this);
        LinearLayout row = null;
        for (int i = 0; i < cards.size(); i++) {
            if (i % columns == 0) {
                row = Ui.row(this);
                row.setGravity(Gravity.TOP);
                row.setBaselineAligned(false);
                grid.addView(row, Ui.wide(this, i == 0 ? 0 : 10));
            }
            LinearLayout.LayoutParams cell = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
            if (i % columns != 0) cell.leftMargin = Ui.dp(this, 10);
            row.addView(cardView(cards.get(i)), cell);
        }
        for (int i = cards.size() % columns; i != 0 && i < columns; i++) { // the last row keeps the tiles' width
            LinearLayout.LayoutParams cell = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f); // as tall as the row: a 0-high filler collapsed the row on the emulator in landscape
            cell.leftMargin = Ui.dp(this, 10);
            row.addView(new android.widget.Space(this), cell);
        }
        return grid;
    }

    /** One tile (R4-03): the mark with its corner badge, the account, the agent, the state; a tap starts that agent's sign-in. */
    private View cardView(final Card each) {
        LinearLayout box = Ui.card(this);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        android.widget.FrameLayout shield = new android.widget.FrameLayout(this);
        View mark = Glyphs.mark(this, each.harness, 56);
        shield.addView(mark, new android.widget.FrameLayout.LayoutParams(Ui.dp(this, 56), Ui.dp(this, 56), Gravity.CENTER));
        android.widget.FrameLayout badge = new android.widget.FrameLayout(this);
        shield.addView(badge, new android.widget.FrameLayout.LayoutParams(Ui.dp(this, 22), Ui.dp(this, 22), Gravity.TOP | Gravity.END));
        box.addView(shield, new LinearLayout.LayoutParams(Ui.dp(this, 70), Ui.dp(this, 64)));
        TextView with = Ui.text(this, each.with, 15, Ui.TEXT, true);
        with.setGravity(Gravity.CENTER_HORIZONTAL);
        box.addView(with, Ui.wide(this, 6));
        TextView agent = Ui.text(this, Wording.agentLine(each.name), 13, Ui.MUTED, false);
        agent.setGravity(Gravity.CENTER_HORIZONTAL);
        box.addView(agent, Ui.wide(this, 2));
        TextView state = Ui.text(this, "", 13, Ui.MUTED, false);
        state.setGravity(Gravity.CENTER_HORIZONTAL);
        box.addView(state, Ui.wide(this, 4));
        box.setClickable(true);
        box.setFocusable(true);
        box.setMinimumHeight(Ui.dp(this, Ui.TARGET * 3));
        android.util.TypedValue ripple = new android.util.TypedValue();
        getTheme().resolveAttribute(android.R.attr.selectableItemBackground, ripple, true);
        box.setForeground(getDrawable(ripple.resourceId));
        box.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { beginSignIn(each); } });
        cardBadge.put(each, badge);
        cardState.put(each, state);
        cardButton.put(each, box);
        return box;
    }

    /** The account list and the host's health, read in the background; the screen updates in place. */
    private void refreshData() {
        if (link == null) return;
        worker.submit(new Runnable() { @Override public void run() {
            JSONObject accountReply = get("/v1/accounts"), healthReply = get("/v1/health");
            final JSONObject newAccounts = accountReply, newHealth = healthReply;
            main.post(new Runnable() { @Override public void run() {
                if (newAccounts != null) accounts = newAccounts;
                health = newHealth;
                if (mode == MODE_HOME && !bodyKeyNow().equals(bodyKey)) { renderBody(); maybeCheckStatus(); return; } // the first sign-in that worked: home turns task first
                if (mode != MODE_SIGN_IN) { updateCards(); updateSignedIn(); updateHealth(); updateSetupBoard(); maybeCheckStatus(); }
            } });
            if (connectedNow() && mode == MODE_HOME) loadBoard();
        } });
    }

    /** A GET of a JSON object, or null if the device did not answer with one. */
    private JSONObject get(String path) {
        try {
            PhoneLink.Reply reply = link.call("GET", path, null);
            return reply.status == 200 ? new JSONObject(reply.text()) : null;
        } catch (IOException | JSONException unavailable) {
            return null;
        }
    }

    private JSONObject account(Card each) {
        JSONArray list = accounts == null ? null : accounts.optJSONArray("accounts");
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject entry = list.optJSONObject(i);
            if (entry == null || !each.harness.equals(entry.optString("harness"))) continue;
            // Pi appears once, with the provider of its last sign-in: a card for the other provider shows no state.
            if (each.provider != null && "pi".equals(each.harness) && !entry.isNull("provider") && !each.provider.equals(entry.optString("provider"))) return null;
            return entry;
        }
        return null;
    }

    /**
     * What a sign-in card says now: its state in words, the shape that goes with it, the text colour and the button's label. {@code opens}: the tap opens
     * the agent's own signed-in screen (R6-57) instead of starting the sign-in again.
     */
    private static final class CardInfo {
        final String text, label;
        final int color;
        final Glyphs.State shape;
        final boolean opens;

        CardInfo(String text, String label, int color, Glyphs.State shape, boolean opens) { this.text = text; this.label = label; this.color = color; this.shape = shape; this.opens = opens; }
    }

    /** True if a sign-in was started on this phone with the paired device for this agent (R6-56). */
    private boolean wasStarted(Card each) {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing != null && startedSignIns != null && startedSignIns.has(pairing.devicePin, each.harness);
    }

    /** The paired device says this agent was not downloaded to it (a device set up from Google Play downloads only the picked ones). */
    private boolean notDownloaded(Card each) {
        JSONArray list = accounts == null ? null : accounts.optJSONArray("accounts");
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject entry = list.optJSONObject(i);
            if (entry != null && each.harness.equals(entry.optString("harness"))) return !entry.optBoolean("installed", true);
        }
        return false;
    }

    private CardInfo cardInfo(Card each) {
        JSONObject entry = account(each);
        String text, label = Wording.signInTo(each.name, each.with);
        int color = Ui.MUTED;
        String stateName = entry == null ? "unknown" : entry.optString("state", "unknown");
        boolean checked = entry != null && !entry.isNull("checked"), agy = "agy".equals(each.harness);
        HomeRows.Sign sign = HomeRows.sign(each.harness, stateName, checked, wasStarted(each));
        Glyphs.State shape = sign == HomeRows.Sign.SIGNED_IN ? Glyphs.State.SIGNED_IN : sign == HomeRows.Sign.NOT_CONFIRMED ? Glyphs.State.NOT_CONFIRMED : Glyphs.State.NOT_SIGNED_IN;
        boolean opens = sign == HomeRows.Sign.SIGNED_IN || (agy && checked && "unknown".equals(stateName)); // Antigravity after its sign-in went through: signed in, only a task can confirm it
        if (notDownloaded(each)) {
            return new CardInfo(PartsWording.TILE_NOT_HERE, PartsWording.notHere(each.name), Ui.MUTED, Glyphs.State.NOT_SIGNED_IN, false);
        } else if (each == checking) {
            text = Wording.ACCOUNT_CHECKING;
        } else if (sign == HomeRows.Sign.SIGNED_IN) {
            text = Wording.signedIn(checked ? Long.valueOf(Math.max(0, (long) (System.currentTimeMillis() / 1000.0 - entry.optDouble("checked")))) : null);
            color = Ui.GOOD;
        } else if (opens) {
            text = Wording.ACCOUNT_SIGNED_IN_UNVERIFIED;
        } else if (sign == HomeRows.Sign.NOT_CONFIRMED) {
            text = Wording.ACCOUNT_NOT_CONFIRMED; // a sign-in was started and the device cannot say yes
        } else if ("signed_out".equals(stateName) || agy) {
            text = Wording.ACCOUNT_SIGNED_OUT;
        } else {
            text = Wording.ACCOUNT_UNKNOWN; // never tried and not checked yet (the device was busy)
        }
        if (opens) label = Wording.openSignIn(each.name, each.with);
        return new CardInfo(text, label, color, shape, opens);
    }

    /**
     * The cards on the sign-ins list, and the Sign-ins row on home (counted from the same facts, whichever of them is on screen). The row says the
     * count ("4 signed in, 1 not confirmed", no "of N") with a check mark; "not confirmed" counts only an agent a sign-in was started for (R6-56).
     * It also draws the signed-in agents' marks (owner, 21 November 2026: the count and the marks).
     */
    private void updateCards() {
        // A new account list moved an advanced agent in or out of the main grid (signed in or out): the list is built again.
        if (mode == MODE_SIGN_INS && !cardState.isEmpty() && signInsSplit != null && !signInsSplit.equals(signInsSplit())) { renderBody(); return; }
        int signed = 0, unconfirmed = 0;
        java.util.List<Card> shownCards = new java.util.ArrayList<>();
        java.util.List<CardInfo> shownInfo = new java.util.ArrayList<>();
        for (Card each : CARDS) {
            CardInfo info = cardInfo(each);
            TextView state = cardState.get(each);
            android.widget.FrameLayout badge = cardBadge.get(each);
            View sign = cardButton.get(each);
            if (state != null && sign != null && badge != null) {
                state.setText(info.text);
                state.setTextColor(info.color);
                badge.removeAllViews();
                if (info.shape != Glyphs.State.NOT_SIGNED_IN) badge.addView(Glyphs.badge(this, info.shape, 22)); // the corner: a check when signed in, a dashed ring when not confirmed
                sign.setContentDescription(Wording.tileDescription(info.label, info.text)); // what a screen reader and the tests find: the tile is the button
            }
            boolean isSigned = info.shape == Glyphs.State.SIGNED_IN;
            boolean isUnconfirmed = info.shape == Glyphs.State.NOT_CONFIRMED;
            if (HomeRows.shield(each.more, isSigned, isUnconfirmed)) {
                shownCards.add(each);
                shownInfo.add(info);
                if (isSigned) signed++; else if (isUnconfirmed) unconfirmed++;
            }
        }
        if (summaryText == null) return;
        summaryText.setText(Wording.signInCount(signed, unconfirmed));
        if (summaryMark != null) { // with agents signed in their marks say it, so the check gives its room to them (they fit beside the count more often)
            summaryMark.removeAllViews();
            if (signed == 0 && unconfirmed > 0) summaryMark.addView(Glyphs.badge(this, Glyphs.State.NOT_CONFIRMED, 22));
            summaryMark.setVisibility(signed == 0 && unconfirmed > 0 ? View.VISIBLE : View.GONE);
        }
        StringBuilder key = new StringBuilder();
        for (int i = 0; i < shownCards.size(); i++) key.append(shownCards.get(i).harness).append(shownCards.get(i).provider).append(shownInfo.get(i).shape).append(';');
        if (key.toString().equals(shieldKey)) return;
        shieldKey = key.toString();
        shieldBox.removeAllViews(); // the signed-in agents' marks, in the same line as the count when they fit, else below it
        for (int i = 0; i < shownCards.size(); i++) {
            if (shownInfo.get(i).shape != Glyphs.State.SIGNED_IN) continue;
            View mark = Glyphs.mark(this, shownCards.get(i).harness, 22);
            mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(Ui.dp(this, 22), Ui.dp(this, 22));
            if (shieldBox.getChildCount() > 0) at.leftMargin = Ui.dp(this, 4);
            shieldBox.addView(mark, at);
        }
        shieldBox.setVisibility(shieldBox.getChildCount() > 0 ? View.VISIBLE : View.GONE);
    }


    /** The name the paired home device gave itself, or null when this phone is not paired (Wording then says "your spare phone or tablet"). */
    private String homeDevice() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing == null ? null : pairing.deviceName;
    }

    /**
     * What the device says about itself, in the device line of area 1 (R4-18): its state in one word and its battery in the same line ("Ready ·
     * battery 82 %, charging"), so there is no separate battery line when all is fine. A red card only when it is low and not charging. The line is
     * the present state only while the device answered lately ({@link HomeRows#reach}); the app that came back after a long time says "Checking…"
     * until the first answer, and while the device cannot be reached the line says when it last answered (owner review, 27 November 2026 was
     * all home said with the tablet's Tailscale off), next to the header that says what is wrong.
     */
    private void updateHealth() {
        if (healthBox == null) return;
        if (link.connection().state == PhoneLink.State.UNPAIRED) { healthBox.removeAllViews(); healthKey = "unpaired"; return; } // refused: the header says so, and nothing is being checked (review of #192)
        long now = System.currentTimeMillis(), answered = link.lastAnsweredMillis();
        HomeRows.Reach reach = HomeRows.reach(connectedNow(), link.connection().attempt, answered, now);
        JSONObject service = health == null ? null : health.optJSONObject("service");
        boolean notAnswered = HomeRows.saysNotAnswered(service != null, health != null, accounts != null, boardHeard);
        String key = reach == HomeRows.Reach.UNREACHED ? reach + Wording.lastReached(answered, now) : reach == HomeRows.Reach.CHECKING ? reach.name() : (health == null ? "none" : health.toString()) + notAnswered;
        if (key.equals(healthKey)) return;
        healthKey = key;
        healthBox.removeAllViews();
        if (reach == HomeRows.Reach.UNREACHED) {
            String said = Wording.lastReached(answered, now);
            if (!said.isEmpty()) healthBox.addView(Ui.text(this, said, Ui.SP_SECONDARY, Ui.NEEDS_WORD, false), Ui.wide(this, 1)); // a record from an older build has no answer time: nothing is said, never "not reached"
            return;
        }
        if (reach == HomeRows.Reach.CHECKING) {
            healthBox.addView(Ui.text(this, Wording.DEVICE_CHECKING, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 1));
            return;
        }
        if (service == null) { // "did not answer yet" only while nothing from the device was read; after any answer the line is left empty, never wrong
            if (notAnswered) healthBox.addView(Ui.text(this, Wording.healthUnknown(homeDevice()), Ui.SP_SECONDARY, Ui.MUTED, false));
            return;
        }
        String state = service.optString("state", "");
        String word = "ready".equals(state) ? Wording.DEVICE_READY : "working".equals(state) ? Wording.DEVICE_WORKING : "starting".equals(state) ? Wording.DEVICE_STARTING : null;
        if ("off".equals(state)) healthBox.addView(Ui.text(this, Wording.healthServiceOff(homeDevice()), Ui.SP_SECONDARY, Ui.NEEDS_WORD, false));
        if ("degraded".equals(state)) healthBox.addView(Ui.text(this, Wording.healthServiceDegraded(homeDevice()), Ui.SP_SECONDARY, Ui.NEEDS_WORD, false));
        JSONObject battery = service.optJSONObject("battery");
        Integer level = battery != null && !battery.isNull("level") ? Integer.valueOf(battery.optInt("level")) : null;
        boolean charging = battery != null && battery.optBoolean("charging", false);
        String line = Wording.deviceLine(word, level, charging);
        if (!line.isEmpty()) healthBox.addView(Ui.text(this, line, Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(this, 1));
        if (level != null && !charging && level < 20) { // a warning the user must act on: a red-tinted card, not a line of small text
            LinearLayout warning = AcpViews.panel(this, Ui.DIDNT_TINT, 12);
            warning.addView(Ui.text(this, Wording.hostLow(homeDevice(), level), Ui.SP_BODY, Ui.DIDNT_WORD, true));
            healthBox.addView(warning, Ui.wide(this, 6));
        }
    }

    // --- the sign-in -----------------------------------------------------------------------------------------------------------

    /**
     * Tap on a card: an agent that is signed in opens its own screen (R6-57, owner, 20 November 2026); any other card shows the guide first (what to expect), then the sign-in starts.
     */
    private void beginSignIn(Card chosen) { beginSignIn(chosen, false); }

    /** {@code again}: the person asked for it on the signed-in screen ("Sign in again"): the guide, whatever the state. */
    private void beginSignIn(Card chosen, boolean again) {
        if (notDownloaded(chosen)) {
            new android.app.AlertDialog.Builder(this).setTitle(PartsWording.notHere(chosen.name)).setMessage(PartsWording.NOT_HERE_HOW).setPositiveButton(android.R.string.ok, null).show();
            return;
        }
        abortChecks();
        signedOutHarness = null; // the "Signed out" screen is shown once, right after the sign-out
        card = chosen;
        mode = !again && cardInfo(chosen).opens ? MODE_SIGNED_IN : MODE_SIGN_IN;
        againFromAgent = again;
        phase = PHASE_GUIDE;
        loginId = null;
        lastReply = null;
        lastSentence = null;
        liveReply = null;
        checkingAgain = false;
        pageLink.reset();
        renderBody();
    }

    private void buildSignIn() {
        signInHeading = Ui.text(this, card.with, 20, Ui.TEXT, true);
        signInHeading.setAccessibilityHeading(true);
        body.addView(signInHeading);
        signInAgent = Ui.text(this, Wording.agentLine(card.name), 15, Ui.MUTED, false);
        body.addView(signInAgent, Ui.wide(this, 2));
        makerLine = Ui.text(this, "", 15, Ui.TEXT, false); // R6-09: who makes the agent, so the page it sends you to is trusted
        String maker = Wording.maker(card.harness);
        if (maker != null) makerLine.setText(Ui.marked(maker));
        body.addView(makerLine, Ui.wide(this, 10));
        String promptText = phase == PHASE_GUIDE ? Wording.GUIDE : phase == PHASE_RUNNING ? asking() : (lastSentence != null ? lastSentence : asking());
        prompt = Ui.text(this, "", 17, Ui.TEXT, false);
        say(promptText);
        body.addView(prompt, Ui.wide(this, 12));
        busy = AcpViews.spinner(this, 28); // R4-06: a moving ring while the device is asked, so the screen never sits still with nothing said
        busy.setVisibility(View.GONE);
        LinearLayout.LayoutParams busyAt = new LinearLayout.LayoutParams(Ui.dp(this, 28), Ui.dp(this, 28));
        busyAt.topMargin = Ui.dp(this, 8);
        body.addView(busy, busyAt);
        successBox = Ui.column(this); // R6-16: the celebration, drawn when the sign-in is done
        body.addView(successBox, Ui.wide(this, 8));
        // R2-14 (D62): the code stays in the app for as long as the sign-in waits, big, with a button that copies it again. R6-11: centred, with its button.
        codeBox = Ui.card(this);
        codeBox.setGravity(Gravity.CENTER_HORIZONTAL);
        codeText = Ui.text(this, "", 32, Ui.TEXT, true);
        codeText.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        codeText.setLetterSpacing(0.08f);
        codeText.setGravity(Gravity.CENTER_HORIZONTAL);
        codeText.setTextIsSelectable(true);
        codeBox.addView(codeText, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        copy = Ui.button(this, Ui.Kind.TONAL, Wording.COPY_CODE, new View.OnClickListener() { @Override public void onClick(View view) { copyCode(); statusLine(Wording.CODE_COPIED); } });
        LinearLayout.LayoutParams copyAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        copyAt.topMargin = Ui.dp(this, 8);
        codeBox.addView(copy, copyAt);
        codeHelp = Ui.text(this, "", 15, Ui.TEXT, false); // R6-13: it is copied; press and hold the field to paste
        codeHelp.setText(Ui.marked(Wording.CODE_PASTE_HELP));
        codeHelp.setGravity(Gravity.CENTER_HORIZONTAL);
        codeBox.addView(codeHelp, Ui.wide(this, 10));
        body.addView(codeBox, Ui.wide(this, 8));
        host = Ui.text(this, "", 13, Ui.MUTED, false);
        body.addView(host, Ui.wide(this, 8));
        // R2-13: the browser opens on this tap and on nothing else.
        open = Ui.button(this, Ui.Kind.PRIMARY, Wording.OPEN_PAGE, new View.OnClickListener() { @Override public void onClick(View view) { openPage(); } });
        body.addView(open, Ui.wide(this, 4));
        comeBack = Ui.text(this, "", 15, Ui.TEXT, false); // R2-15
        comeBack.setText(Ui.marked(Wording.COME_BACK));
        body.addView(comeBack, Ui.wide(this, 8));
        pasteLine = Ui.text(this, Wording.PASTE_LINE, 15, Ui.TEXT, false); // 6c: the one line above the main Paste button
        body.addView(pasteLine, Ui.wide(this, 8));
        paste = Ui.button(this, Ui.Kind.PRIMARY, Wording.PASTE, new View.OnClickListener() { @Override public void onClick(View view) { pasteOnce(); } });
        paste.setCompoundDrawablesRelative(Glyphs.clipboard(this, Ui.ON_ACCENT), null, null, null);
        paste.setCompoundDrawablePadding(Ui.dp(this, 8));
        body.addView(paste, Ui.wide(this, 4));
        openAgain = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.OPEN_PAGE_AGAIN, new View.OnClickListener() { @Override public void onClick(View view) { openPage(); } });
        body.addView(openAgain, Ui.wide(this, 4));
        countdown = Ui.text(this, "", 15, Ui.MUTED, false);
        body.addView(countdown, Ui.wide(this, 12));
        status = Ui.text(this, "", 15, Ui.TEXT, true);
        body.addView(status, Ui.wide(this, 8));
        cancel = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.CANCEL, new View.OnClickListener() { @Override public void onClick(View view) { cancelLogin(); } });
        body.addView(cancel, Ui.wide(this, 12));
        stepsBox = Ui.column(this);
        stepsMode = null;
        pasteHelpMode = null;
        body.addView(stepsBox, Ui.wide(this, 8));
        showSteps(card.mode);
        go = Ui.button(this, Ui.Kind.PRIMARY, Wording.GOT_IT_CONTINUE, new View.OnClickListener() { @Override public void onClick(View view) { startLogin(); } }); // R4-05
        body.addView(go, Ui.wide(this, 12));
        again = Ui.button(this, Ui.Kind.PRIMARY, Wording.START_AGAIN, new View.OnClickListener() { @Override public void onClick(View view) { startLogin(busyLoginId); } });
        body.addView(again, Ui.wide(this, 12));
        // R2-16: after "Signed in." the next step is the user's choice, not the list.
        useNow = Ui.button(this, Ui.Kind.PRIMARY, Wording.USE_NOW, new View.OnClickListener() { @Override public void onClick(View view) { useAgentNow(); } });
        body.addView(useNow, Ui.wide(this, 12));
        another = Ui.button(this, Ui.Kind.TONAL, Wording.SIGN_IN_ANOTHER, new View.OnClickListener() { @Override public void onClick(View view) { leaveSignIn(); } });
        body.addView(another, Ui.wide(this, 8));
        // R2-19: the way out says where it goes.
        back = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.BACK_TO_SIGN_INS, new View.OnClickListener() { @Override public void onClick(View view) { leaveSignIn(); } });
        body.addView(back, Ui.wide(this, 4));
        showPhase(lastReply);
    }

    /** R6-14: the steps of the flow {@code mode} of this agent, each with its screenshot, drawn again only when the flow is another. */
    private void showSteps(String mode) {
        if (mode.equals(stepsMode)) return;
        stepsMode = mode;
        stepsBox.removeAllViews();
        stepsBox.addView(SignInShots.build(this, SignInGuide.steps(mode, card == null ? "" : card.harness)));
    }

    /** What the paste button says for this flow (a code or an address), and the flow the paste is checked against. */
    private void showPasteHelp(String mode) {
        pasteHelpMode = mode;
        paste.setText("paste_url".equals(mode) ? Wording.PASTE_ADDRESS : Wording.PASTE);
    }

    /** Which parts of the panel show in which phase; {@code reply} is the last answer of the device while running. */
    private void showPhase(JSONObject reply) {
        boolean guide = phase == PHASE_GUIDE, running = phase == PHASE_RUNNING, ended = phase == PHASE_ENDED;
        String state = reply == null ? "" : reply.optString("state");
        boolean signedIn = ended && "done".equals(state), retry = ended && !signedIn; // after a cancelled or failed sign-in the next step is another try
        go.setVisibility(guide ? View.VISIBLE : View.GONE);
        busy.setVisibility(running && (reply == null || "starting".equals(state) || "finishing".equals(state)) ? View.VISIBLE : View.GONE); // R4-06
        cancel.setVisibility(running ? View.VISIBLE : View.GONE);
        again.setText(busyLoginId != null ? Wording.STOP_AND_START : Wording.START_AGAIN);
        again.setVisibility(retry ? View.VISIBLE : View.GONE);
        back.setVisibility(retry ? View.VISIBLE : View.GONE);
        useNow.setVisibility(signedIn ? View.VISIBLE : View.GONE);
        another.setVisibility(signedIn ? View.VISIBLE : View.GONE);
        stepsBox.setVisibility(guide || running ? View.VISIBLE : View.GONE);
        // R6-16: the celebration replaces the name lines and the sentence once, when the sign-in is done.
        signInHeading.setVisibility(signedIn ? View.GONE : View.VISIBLE);
        signInAgent.setVisibility(signedIn ? View.GONE : View.VISIBLE);
        makerLine.setVisibility(guide && makerLine.length() > 0 ? View.VISIBLE : View.GONE);
        prompt.setVisibility(signedIn ? View.GONE : View.VISIBLE);
        if (signedIn && successBox.getChildCount() == 0) {
            successBox.addView(SignInSuccess.build(this, card.harness, card.name, homeDevice(), "agy".equals(card.harness)));
            successBox.announceForAccessibility(Wording.SUCCESS_TITLE);
            centreSuccess();
        } else if (!signedIn && successBox.getChildCount() > 0) {
            successBox.removeAllViews();
        }
        successBox.setVisibility(successBox.getChildCount() > 0 ? View.VISIBLE : View.GONE);
        // A device-code login may publish its link before its code: "I'm ready" waits for both, so the code is copied when the page opens.
        boolean pageReady = running && reply != null && !reply.isNull("link") && (!"device_code".equals(reply.optString("mode")) || deviceCode != null);
        // 6c: for a paste flow, "I'm ready" until the page was opened, then Paste is the main button and the page a text button (SignInButtons).
        String flow = reply == null ? (card == null ? "" : card.mode) : reply.optString("mode");
        SignInButtons buttons = SignInButtons.of(flow, running, pageReady, needsInput, pageLink.opened());
        open.setVisibility(buttons.open ? View.VISIBLE : View.GONE);
        openAgain.setVisibility(buttons.openAgain ? View.VISIBLE : View.GONE);
        comeBack.setVisibility(running && pageLink.opened() && !buttons.paste ? View.VISIBLE : View.GONE);
        paste.setVisibility(buttons.paste ? View.VISIBLE : View.GONE);
        pasteLine.setVisibility(buttons.paste ? View.VISIBLE : View.GONE);
        boolean code = running && deviceCode != null;
        codeBox.setVisibility(code ? View.VISIBLE : View.GONE);
        codeHelp.setVisibility(code && pageLink.opened() ? View.VISIBLE : View.GONE);
        if (code) codeText.setText(deviceCode);
        if (!running) { countdown.setText(""); }
        host.setVisibility(running ? View.VISIBLE : View.GONE);
        countdown.setVisibility(running ? View.VISIBLE : View.GONE);
        if (guide) status.setText("");
    }

    /** The celebration and its two buttons sit in the middle of an upright screen, not in its top third (owner's check, 21 November 2026). */
    private void centreSuccess() {
        if (getResources().getConfiguration().orientation != android.content.res.Configuration.ORIENTATION_PORTRAIT) return;
        page.post(new Runnable() { @Override public void run() {
            View window = (View) page.getParent();
            if (window == null || successBox.getVisibility() != View.VISIBLE) return;
            int free = window.getHeight() - window.getPaddingTop() - window.getPaddingBottom() - page.getHeight();
            if (free <= 0) return;
            LinearLayout.LayoutParams at = (LinearLayout.LayoutParams) successBox.getLayoutParams();
            at.topMargin += free / 2;
            successBox.setLayoutParams(at);
        } });
    }

    /**
     * The screen of an agent that is already signed in (R6-59, owner, 20 November 2026; one account per agent only): the state line, Use this agent now, Check again (Antigravity has no status command: it says so), and
     * "Sign in again" with the one-account sentence under it.
     */
    private void buildSignedIn() {
        checkAnswer = -1; // a new visit starts from the account list
        TextView heading = Ui.text(this, card.with, 20, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        body.addView(heading);
        body.addView(Ui.text(this, Wording.agentLine(card.name), 15, Ui.MUTED, false), Ui.wide(this, 2));
        LinearLayout state = Ui.row(this);
        state.addView(Glyphs.badge(this, Glyphs.State.SIGNED_IN, 26));
        signedInLine = Ui.text(this, "", Ui.SP_BODY + 1, Ui.GOOD, true);
        signedInLine.setPadding(Ui.dp(this, 10), 0, 0, 0);
        state.addView(signedInLine, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        body.addView(state, Ui.wide(this, 16));
        body.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.USE_NOW, new View.OnClickListener() { @Override public void onClick(View view) { useAgentNow(); } }), Ui.wide(this, 16));
        checkResult = Ui.text(this, "", 15, Ui.TEXT, true);
        checkResult.setVisibility(View.GONE); // there only once Check again was tapped
        if ("agy".equals(card.harness)) { // no status command: only a task shows it works
            TextView cant = Ui.text(this, "", 15, Ui.TEXT, false);
            cant.setText(Ui.marked(Wording.CANT_CHECK_AGY));
            body.addView(cant, Ui.wide(this, 12));
            body.addView(checkResult, Ui.wide(this, 6)); // a sign-out's failure is said here too
            checkAgainButton = null;
        } else {
            checkAgainButton = Ui.button(this, Ui.Kind.OUTLINE, Wording.CHECK_AGAIN, new View.OnClickListener() { @Override public void onClick(View view) { checkAgain(); } });
            body.addView(checkAgainButton, Ui.wide(this, 8));
            body.addView(checkResult, Ui.wide(this, 6));
        }
        TextView one = Ui.text(this, Wording.ONE_ACCOUNT, Ui.SP_SECONDARY, Ui.MUTED, false);
        body.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.SIGN_IN_AGAIN, new View.OnClickListener() { @Override public void onClick(View view) { beginSignIn(card, true); } }), Ui.wide(this, 12));
        body.addView(one, Ui.wide(this, 0));
        View rule = new View(this);
        rule.setBackgroundColor(Ui.SURFACE2);
        LinearLayout.LayoutParams ruleAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(this, 1));
        ruleAt.topMargin = Ui.dp(this, 20);
        body.addView(rule, ruleAt);
        signOutButton = Ui.button(this, Ui.Kind.DANGER, signingOut ? Wording.SIGNING_OUT : Wording.SIGN_OUT, new View.OnClickListener() { @Override public void onClick(View view) { confirmSignOut(); } });
        signOutButton.setEnabled(!signingOut);
        body.addView(signOutButton, Ui.wide(this, 20));
        body.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.BACK_TO_SIGN_INS, new View.OnClickListener() { @Override public void onClick(View view) { mode = MODE_SIGN_INS; renderBody(); } }), Ui.wide(this, 16));
        updateSignedIn();
    }

    /** After a sign-out of this agent: Not signed in, what stayed, Sign in to the agent, Back to the sign-ins (mockup of 23 November 2026, screen 3). */
    private void buildSignedOut() {
        TextView heading = Ui.text(this, card.with, 20, Ui.TEXT, true);
        heading.setAccessibilityHeading(true);
        body.addView(heading);
        body.addView(Ui.text(this, Wording.agentLine(card.name), 15, Ui.MUTED, false), Ui.wide(this, 2));
        LinearLayout state = Ui.row(this);
        state.addView(Glyphs.badge(this, Glyphs.State.NOT_SIGNED_IN, 26));
        TextView line = Ui.text(this, Wording.ACCOUNT_SIGNED_OUT, Ui.SP_BODY + 1, Ui.MUTED, true);
        line.setPadding(Ui.dp(this, 10), 0, 0, 0);
        state.addView(line, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        body.addView(state, Ui.wide(this, 16));
        TextView done = Ui.text(this, Wording.signedOutDone(card.name, homeDevice()), 15, Ui.GOOD, true);
        done.setPadding(Ui.dp(this, 14), Ui.dp(this, 12), Ui.dp(this, 14), Ui.dp(this, 12));
        done.setBackgroundColor(Ui.SURFACE2);
        body.addView(done, Ui.wide(this, 14));
        done.announceForAccessibility(done.getText());
        final Card chosen = card;
        body.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.signInToAgent(card.name), new View.OnClickListener() { @Override public void onClick(View view) { signedOutHarness = null; beginSignIn(chosen, false); } }), Ui.wide(this, 20));
        body.addView(Ui.text(this, Wording.signedOutAccount(Wording.account(card.harness)), Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 8));
        body.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.BACK_TO_SIGN_INS, new View.OnClickListener() { @Override public void onClick(View view) { signedOutHarness = null; mode = MODE_SIGN_INS; renderBody(); } }), Ui.wide(this, 16));
    }

    /** True if the board's last answer has a task of this agent on the app backend that runs or waits (the host decides anyway). */
    private boolean boardHasTask(String harness) {
        java.util.List<Map<String, Object>> sessions = boardSessions.get("app");
        if (sessions == null) return false;
        for (Map<String, Object> session : sessions) {
            String state = AcpValues.str(session, "state");
            if (harness.equals(AcpValues.str(session, "harness")) && state != null
                && (state.equals("starting") || state.equals("running") || state.equals("requires_action") || state.equals("queued"))) return true;
        }
        return false;
    }

    /**
     * The confirm sheet (an AlertDialog, as the app's other confirms; the consequence in bold first; Cancel is the safe choice). When a task of this agent
     * runs, the sheet says it will be stopped, and a second confirm, "Stop the task and sign out", comes before anything is sent (owner, 23 November 2026, Q2).
     */
    private void confirmSignOut() {
        if (card == null || link == null || signingOut) return;
        final Card chosen = card;
        final boolean task = boardHasTask(chosen.harness);
        String other = "codex".equals(chosen.harness) ? agentName("pi") : "pi".equals(chosen.harness) ? agentName("codex") : null;
        String text = Wording.signOutSheet(chosen.name, chosen.harness, homeDevice(), task, other);
        plainButtons(new AlertDialog.Builder(this).setTitle(Wording.signOutTitle(chosen.name)).setMessage(Ui.marked(text))
            .setNegativeButton(Wording.CANCEL, null)
            .setPositiveButton(Wording.signOutButton(chosen.name), new android.content.DialogInterface.OnClickListener() {
                @Override public void onClick(android.content.DialogInterface dialog, int which) {
                    if (task) confirmStopTask(chosen); else signOut(chosen, false);
                }
            }).show());
    }

    /** The sign-out confirms: the buttons in sentence case as everywhere in the app, the one that removes something in the error red. */
    private static void plainButtons(AlertDialog dialog) {
        Button cancel = dialog.getButton(AlertDialog.BUTTON_NEGATIVE), remove = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
        if (cancel != null) cancel.setAllCaps(false);
        if (remove != null) { remove.setAllCaps(false); remove.setTextColor(Ui.BAD); }
    }

    /** The second confirm when a task of this agent runs: only "Stop the task and sign out" stops it. */
    private void confirmStopTask(final Card chosen) {
        if (card != chosen || mode != MODE_SIGNED_IN) return;
        plainButtons(new AlertDialog.Builder(this).setTitle(Wording.STOP_AND_SIGN_OUT_TITLE).setMessage(Ui.marked(Wording.stopAndSignOutBody(chosen.name)))
            .setNegativeButton(Wording.CANCEL, null)
            .setPositiveButton(Wording.STOP_AND_SIGN_OUT, new android.content.DialogInterface.OnClickListener() {
                @Override public void onClick(android.content.DialogInterface dialog, int which) { signOut(chosen, true); }
            }).show());
    }

    /** POST /v1/accounts/<agent>/logout; one request, then the account list (the truth) is read again whatever the answer. */
    private void signOut(final Card chosen, final boolean stopTasks) {
        if (link == null || signingOut) return;
        signingOut = true;
        if (signOutButton != null) { signOutButton.setEnabled(false); signOutButton.setText(Wording.SIGNING_OUT); }
        if (checkResult != null) checkResult.setVisibility(View.GONE);
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            int status = -1;
            String busy = null;
            try {
                JSONObject request = new JSONObject().put("confirm", chosen.harness).put("stop_tasks", stopTasks);
                PhoneLink.Reply reply = used.call("POST", "/v1/accounts/" + chosen.harness + "/logout", request.toString().getBytes(StandardCharsets.UTF_8));
                status = reply.status;
                if (status == 409) busy = new JSONObject(reply.text()).optString("busy", null);
            } catch (IOException | JSONException unavailable) {
                status = -1;
            }
            final JSONObject fresh = get("/v1/accounts");
            final int answer = status;
            final String holder = busy;
            main.post(new Runnable() { @Override public void run() {
                signingOut = false;
                if (fresh != null) accounts = fresh;
                if (answer == 200) {
                    PhoneLink.Pairing pairing = used.paired();
                    if (pairing != null && startedSignIns != null) startedSignIns.forget(pairing.devicePin, chosen.harness);
                    signedOutHarness = chosen.harness;
                }
                if (mode != MODE_SIGNED_IN || card != chosen) return; // left meanwhile: the lists follow the account list
                if (answer == 200) { renderBody(); return; }
                if (signOutButton != null) { signOutButton.setEnabled(true); signOutButton.setText(Wording.SIGN_OUT); }
                if ("tasks".equals(holder) && !stopTasks) { confirmStopTask(chosen); return; } // the board did not know yet: the second confirm
                String said = answer == 409 ? ("tasks".equals(holder) ? Wording.SIGN_OUT_TASK_LEFT : Wording.busy(homeDevice()))
                    : answer == 404 ? Wording.signOutNotOnDevice(homeDevice()) // the device's app has no sign-out route: it is older than this phone's
                    : answer == 500 || answer == -1 || answer == 502 || answer == 504 ? Wording.SIGN_OUT_UNPROVEN : Wording.SIGN_OUT_FAILED; // no answer: it may have run, so never "nothing was changed"
                if (checkResult != null) { checkResult.setVisibility(View.VISIBLE); checkResult.setText(said); }
                else if (signedInLine != null) signedInLine.setText(said);
                updateSignedIn();
            } });
        } });
    }

    /** The signed-in screen's state line from the last account list: "Signed in, checked 37 minutes ago". */
    private void updateSignedIn() {
        if (signedInLine == null || mode != MODE_SIGNED_IN || card == null) return;
        CardInfo info = cardInfo(card);
        JSONObject entry = account(card);
        boolean checked = entry != null && !entry.isNull("checked");
        boolean signed = entry != null && "signed_in".equals(entry.optString("state"));
        signedInLine.setText(signed ? Wording.signedInChecked(checked ? Long.valueOf(Math.max(0, (long) (System.currentTimeMillis() / 1000.0 - entry.optDouble("checked")))) : null) : Wording.ACCOUNT_SIGNED_IN_UNVERIFIED);
        // One outcome for text and colour: this screen's own Check again answer first (the account list may lag behind it), else the list.
        boolean out = checkAnswer == CHECK_NO || (checkAnswer != CHECK_YES && !info.opens);
        if (checkAnswer == CHECK_YES && !signed) signedInLine.setText(Wording.signedInChecked(0L));
        if (out) signedInLine.setText(Wording.ACCOUNT_SIGNED_OUT); // with Sign in again under it
        signedInLine.setTextColor(out ? Ui.MUTED : Ui.GOOD);
    }

    /** "Check again": one status check of this agent on the device, its answer on this screen. */
    private void checkAgain() {
        if (card == null || link == null || checkingAgain || checkAgainButton == null) return;
        final Card chosen = card;
        abortChecks();
        checkingAgain = true;
        checkAgainButton.setEnabled(false);
        checkResult.setVisibility(View.VISIBLE);
        checkResult.setText(Wording.ACCOUNT_CHECKING);
        final int gen = ++checkGeneration;
        final Link used = link;
        checker.submit(new Runnable() { @Override public void run() {
            final int result = statusCheck(used, chosen, gen);
            final JSONObject fresh = result == CHECK_ABORTED ? null : get("/v1/accounts");
            main.post(new Runnable() { @Override public void run() {
                checkingAgain = false;
                if (gen != checkGeneration || mode != MODE_SIGNED_IN || card != chosen || checkAgainButton == null) return; // left meanwhile
                if (fresh != null) accounts = fresh;
                checkAgainButton.setEnabled(true);
                JSONObject entry = account(chosen);
                String now = entry == null ? "unknown" : entry.optString("state", "unknown");
                checkResult.setText(result == CHECK_BUSY ? Wording.busy(homeDevice()) : result == CHECK_YES ? Wording.CHECK_STILL_SIGNED_IN
                    : result == CHECK_NO ? Wording.CHECK_NOT_SIGNED_IN : Wording.CHECK_COULD_NOT); // what this check itself answered
                updateSignedIn();
                if (result == CHECK_YES || result == CHECK_NO) { checkAnswer = result; updateSignedIn(); } // the state line says the same as the answer, even if the list lags
            } });
        } });
    }

    private void startLogin() { startLogin(null); }

    /** The prompt line, with Wording's mark-up (one thing per line, the action in bold; R4-04). */
    private void say(String text) { prompt.setText(Ui.marked(text)); }

    /** R4-06: what the screen says while the device starts the sign-in. */
    private String asking() { return Wording.asking(homeDevice(), card == null ? "" : card.name); }

    /** The agent's name on this phone's cards for a harness id the device sent, or null. */
    private static String agentName(String harness) {
        if (harness != null) for (Card c : CARDS) if (c.harness.equals(harness)) return c.name;
        return null;
    }

    /**
     * {@code stopFirst}: the id of a sign-in left open on the device, which the user asked to stop before this one starts (R3-02); null otherwise.
     * 6b (owner, 12 November 2026): the screen says which sign-in is being stopped, that it was stopped and this one is starting, or that it could
     * not be stopped, and then nothing new is started.
     */
    private void startLogin(final String stopFirst) {
        final String stoppedAgent = busyAgent;
        phase = PHASE_RUNNING;
        loginId = null;
        busyLoginId = null;
        busyAgent = null;
        pageLink.reset();
        needsInput = false;
        deviceCode = null;
        loginStartedMillis = System.currentTimeMillis();
        liveReply = null;
        say(stopFirst != null ? Wording.stopping(agentName(stoppedAgent), homeDevice()) : asking());
        status.setText("");
        host.setText("");
        showPhase(null);
        final Card chosen = card;
        final int gen = ++loginGeneration;
        worker.submit(new Runnable() { @Override public void run() {
            if (stopFirst != null) {
                final boolean stopped = cancelSessionNow(stopFirst, link); // the device answers when that sign-in's processes are gone
                main.post(new Runnable() { @Override public void run() {
                    if (mode != MODE_SIGN_IN || card != chosen || gen != loginGeneration || phase != PHASE_RUNNING) return;
                    if (stopped) say(Wording.stoppedStarting(chosen.name));
                    else end(null, Wording.stopFailed(agentName(stoppedAgent), homeDevice()));
                } });
                if (!stopped) return; // starts nothing
            }
            awaitStatusCheckEnd(); // if this cannot say the gate is free, the POST still goes: a 409 then reads as busy
            String failure = null, id = null, stale = null, staleAgent = null;
            try {
                JSONObject request = new JSONObject().put("harness", chosen.harness).put("provider", chosen.provider == null ? JSONObject.NULL : chosen.provider)
                    .put("action", "login");
                PhoneLink.Reply reply = link.call("POST", "/v1/logins", request.toString().getBytes(StandardCharsets.UTF_8));
                if (reply.status == 201) id = new JSONObject(reply.text()).optString("id", null);
                else if (reply.status == 409) {
                    // R3-02: a sign-in still open on the device is named and can be stopped from here; a task keeps the generic sentence.
                    stale = LoginBusy.signIn(reply.text());
                    staleAgent = LoginBusy.harness(reply.text());
                    failure = stale != null ? Wording.signInRunning(agentName(staleAgent), homeDevice()) : Wording.busy(homeDevice());
                } else failure = Wording.FAILED;
                if (reply.status == 201 && id == null) failure = Wording.FAILED;
            } catch (PhoneLink.NotPairedException unpaired) {
                failure = Wording.UNPAIRED;
            } catch (IOException unreachable) {
                failure = Wording.unreachable(homeDevice());
            } catch (JSONException bad) {
                failure = Wording.FAILED;
            }
            final String shownFailure = failure, started = id, holder = stale, holderAgent = staleAgent;
            main.post(new Runnable() { @Override public void run() {
                if (mode != MODE_SIGN_IN || card != chosen || gen != loginGeneration || phase != PHASE_RUNNING) {
                    // Cancelled or navigated away while login creation was in flight on the server: cancel the newly created session
                    if (started != null) cancelSessionAsync(started);
                    return;
                }
                if (started == null) { busyLoginId = holder; busyAgent = holderAgent; end(null, shownFailure); return; }
                loginId = started;
                PhoneLink.Pairing startedWith = link == null ? null : link.paired();
                if (startedWith != null) startedSignIns.started(startedWith.devicePin, chosen.harness); // R6-56: only an agent tried this way can be "not confirmed"
                pollFresh();
            } });
        } });
    }

    private final Runnable pollTask = new Runnable() { @Override public void run() { pollNow(); } };

    /** A poll that starts the fast pace again: the sign-in just began, the user just sent something, or the screen came back. */
    private void pollFresh() {
        pace.restart();
        pollNow();
    }

    /** One poll of the sign-in on the worker; the next one is scheduled after the answer, after {@link PollPace#delayMillis} (one second while the answers change). */
    private void pollNow() {
        if (!resumed || mode != MODE_SIGN_IN || phase != PHASE_RUNNING || loginId == null || polling) return;
        polling = true;
        final int gen = loginGeneration;
        final String id = loginId;
        final Card chosen = card;
        worker.submit(new Runnable() { @Override public void run() {
            JSONObject reply = null;
            int code = 0;
            boolean unpaired = false;
            try {
                PhoneLink.Reply answer = link.call("GET", "/v1/logins/" + id, null);
                code = answer.status;
                if (code == 200) reply = new JSONObject(answer.text());
            } catch (PhoneLink.NotPairedException refused) {
                unpaired = true;
            } catch (IOException | JSONException unavailable) {
                code = -1;
            }
            final JSONObject shown = reply;
            final int httpStatus = code;
            final boolean refused = unpaired;
            main.post(new Runnable() { @Override public void run() {
                polling = false;
                pace.polled(shown == null ? null : shown.toString());
                if (mode != MODE_SIGN_IN || card != chosen || gen != loginGeneration || phase != PHASE_RUNNING || !id.equals(loginId)) return;
                if (refused) { end(null, Wording.UNPAIRED); return; }
                if (httpStatus == 404) { end(null, Wording.lost(homeDevice())); return; }
                if (shown == null) { host.setText(""); statusLine(Wording.unreachable(homeDevice())); pollStatus = true; schedulePoll(); return; }
                apply(shown);
            } });
        } });
    }

    private void schedulePoll() {
        main.removeCallbacks(pollTask);
        if (resumed && mode == MODE_SIGN_IN && phase == PHASE_RUNNING) main.postDelayed(pollTask, pace.delayMillis());
    }

    /** A line under the prompt. What the user's own tap caused (an empty clipboard) stays until the next tap; "device unreachable" goes with the next answer. */
    private void statusLine(String text) { pollStatus = false; if (status != null) status.setText(text); }

    private void clearPollStatus() { if (pollStatus) statusLine(""); }

    /** Draws one answer of GET /v1/logins/<id>. The sentences are ours; only a link and a device code come from the device. */
    private void apply(JSONObject reply) {
        String state = reply.optString("state");
        String flow = reply.optString("mode");
        needsInput = reply.optBoolean("needs_input", false);
        if (!flow.isEmpty() && !"cancelled".equals(state)) { showSteps(flow); showPasteHelp(flow); } // the device's own word for the flow decides the pictures
        if ("starting".equals(state) || "waiting".equals(state) || "finishing".equals(state)) liveReply = reply;
        switch (state) {
            case "starting":
                if (loginStartedMillis == 0) loginStartedMillis = System.currentTimeMillis(); // the screen was recreated: count from here
                // R2-18: a sign-in that shows nothing says so after a while; the device ends it by itself at about 90 seconds.
                say(System.currentTimeMillis() - loginStartedMillis > STILL_STARTING_MILLIS ? Wording.STILL_STARTING : asking());
                clearPollStatus();
                break;
            case "waiting": {
                String code = reply.isNull("code") ? null : reply.optString("code");
                if ("device_code".equals(flow)) say(code == null ? asking() : Wording.PROMPT_DEVICE_CODE);
                else if ("open_link".equals(flow)) say(Wording.PROMPT_OPEN_LINK);
                else say("paste_url".equals(flow) ? ("pi".equals(reply.optString("harness")) ? Wording.PROMPT_PASTE_URL_PI : Wording.PROMPT_PASTE_URL) : Wording.PROMPT_PASTE);
                clearPollStatus();
                String address = reply.isNull("link") ? null : reply.optString("link");
                showLink(address);
                long total = reply.has("started") && reply.has("expires") ? (long) (reply.optDouble("expires") - reply.optDouble("started")) : Wire.LOGIN_SECONDS;
                long left = total - (System.currentTimeMillis() - loginStartedMillis) / 1000;
                countdown.setText(Wording.waiting(Wording.minutesLeft(Math.max(0, left))));
                deviceCode = "device_code".equals(flow) ? code : null;
                pageLink.hold(address); // the browser opens on the user's "I'm ready" tap, never by itself (R2-13)
                break;
            }
            case "finishing":
                needsInput = false;
                say(Wording.CHECKING);
                clearPollStatus();
                break;
            case "done":
                String doneMsg = reply.optString("message", "");
                if (doneMsg.isEmpty()) doneMsg = (card != null && "agy".equals(card.harness)) ? Wording.NO_STATUS : Wording.SIGNED_IN;
                end(reply, doneMsg);
                refreshData();
                return;
            case "cancelled": end(reply, Wording.CANCELLED); return;
            case "timed_out": end(reply, Wording.TIMED_OUT); return;
            default: end(reply, reply.optString("message", "").isEmpty() ? Wording.FAILED : reply.optString("message")); return; // a sentence the device wrote
        }
        showPhase(reply);
        schedulePoll();
    }

    /** The sign-in is over (or never started): one sentence and the buttons that fit. */
    private void end(JSONObject reply, String sentence) {
        phase = PHASE_ENDED;
        lastReply = reply;
        lastSentence = sentence;
        needsInput = false;
        deviceCode = null;
        pageLink.forgetAddress();
        main.removeCallbacks(pollTask);
        if (prompt != null) say(sentence);
        statusLine("");
        host.setText("");
        showPhase(reply == null ? new JSONObject() : reply);
    }

    private void showLink(String address) {
        Uri uri = address == null ? null : Uri.parse(address);
        boolean https = uri != null && "https".equals(uri.getScheme()) && uri.getHost() != null;
        host.setText(https ? uri.getHost() : "");
    }

    /**
     * The "I'm ready" tap (R2-13): copies the code, if there is one, and opens the sign-in page: a Custom Tab in Chrome and the browsers that have
     * them, else the browser. The scripted link of the screen tests stays on screen. "Come back to this app" shows from here on (R2-15).
     */
    private void openPage() {
        copyCode();
        if (link.opensBrowser()) launch(pageLink.address()); else pageLink.markOpened();
        showPhase(liveReply);
    }

    /**
     * The device code the screen shows goes to the clipboard, so it can be pasted on the page. A paste-back flow has no code to copy. Owner, 11
     * November 2026 (D62, amending D60): the copy is no longer marked sensitive: Gboard showed dots, his password manager then replaced the
     * clipboard, and he could not tell what to paste. The code also stays on this screen the whole time.
     */
    private void copyCode() {
        if (deviceCode == null) return;
        ClipboardManager clipboard = getSystemService(ClipboardManager.class);
        if (clipboard == null) return;
        clipboard.setPrimaryClip(ClipData.newPlainText(Wording.CODE_CLIP_LABEL, deviceCode));
    }

    private void launch(String address) {
        Uri uri = address == null ? null : Uri.parse(address);
        if (uri == null || !"https".equals(uri.getScheme()) || uri.getHost() == null) return;
        Intent intent = new Intent(Intent.ACTION_VIEW, uri);
        intent.addCategory(Intent.CATEGORY_BROWSABLE);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            getPackageManager().getPackageInfo("com.android.chrome", 0);
            intent.setPackage("com.android.chrome");
        } catch (android.content.pm.PackageManager.NameNotFoundException notFound) {
            Bundle extras = new Bundle();
            extras.putBinder("android.support.customtabs.extra.SESSION", null);
            intent.putExtras(extras);
        }
        try {
            startActivity(intent);
            pageLink.markOpened();
        } catch (ActivityNotFoundException none) {
            statusLine(Wording.BROWSER_MISSING);
        }
    }

    /**
     * Reads the clipboard once, on this tap, and sends the text to the device. The text is not shown or kept; the review's debug log gets its
     * shape only (PasteShape: kind, scheme, host:port, path, the query key names, the length), also when the phone refuses it.
     */
    private void pasteOnce() {
        ClipboardManager clipboard = getSystemService(ClipboardManager.class);
        ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
        CharSequence raw = clip != null && clip.getItemCount() > 0 ? clip.getItemAt(0).coerceToText(this) : null;
        String text = raw == null ? "" : raw.toString().trim();
        final String flow = pasteHelpMode;
        statusLine("");
        String refused = PasteRules.refusal(flow, text);
        if (refused != null) { PasteShape.log("phone", "refused", text); statusLine(refused); return; }
        final int gen = loginGeneration;
        final String id = loginId, sent = text;
        final Card chosen = card;
        if (id == null) return;
        PasteShape.log("phone", "sent", text);
        paste.setVisibility(View.GONE); pasteLine.setVisibility(View.GONE);
        statusLine(Wording.sending(homeDevice()));
        worker.submit(new Runnable() { @Override public void run() {
            String failure = null;
            try {
                byte[] request = new JSONObject().put("text", sent).toString().getBytes(StandardCharsets.UTF_8);
                PhoneLink.Reply reply = link.call("POST", "/v1/logins/" + id + "/input", request);
                if (reply.status == 400) failure = PasteRules.deviceRefused(flow);
                else if (reply.status != 200) failure = Wording.FAILED;
            } catch (PhoneLink.NotPairedException refused) {
                failure = Wording.UNPAIRED;
            } catch (IOException | JSONException unavailable) {
                failure = Wording.unreachable(homeDevice());
            }
            final String shown = failure;
            main.post(new Runnable() { @Override public void run() {
                if (mode != MODE_SIGN_IN || card != chosen || gen != loginGeneration || phase != PHASE_RUNNING || !id.equals(loginId)) return;
                if (shown != null) { statusLine(shown); showPhase(liveReply); } // what happened, and the paste button back to try again
                pollFresh();
            } });
        } });
    }

    private void cancelLogin() {
        loginGeneration++;
        final String id = loginId;
        if (id != null) cancelSessionAsync(id);
        if (phase == PHASE_RUNNING && prompt != null) end(null, Wording.CANCELLED);
    }

    private void leaveSignIn() {
        loginGeneration++;
        main.removeCallbacks(pollTask);
        final String id = loginId;
        if (id != null && phase == PHASE_RUNNING) cancelSessionAsync(id);
        mode = MODE_SIGN_INS; // every sign-in starts from the list, and its way out goes back to it
        phase = PHASE_GUIDE;
        loginId = null;
        busyLoginId = null;
        busyAgent = null;
        deviceCode = null;
        pageLink.forgetAddress();
        renderBody();
        refreshData();
    }

    /** "Use this agent now" (R2-16): an empty conversation with the agent just signed in, and the list behind it. */
    private void useAgentNow() {
        final String harness = card.harness;
        leaveSignIn();
        AcpNewActivity.startWith(this, harness);
    }

    private void cancelSessionAsync(final String id) {
        if (id == null) return;
        Thread thread = new Thread(new Runnable() { @Override public void run() {
            try { link.call("POST", "/v1/logins/" + id + "/cancel", "{}".getBytes(StandardCharsets.UTF_8)); }
            catch (Exception ignored) { /* best effort; the session times out on the host by itself */ }
        } }, "phone-login-cancel");
        thread.setDaemon(true);
        thread.start();
    }

    /**
     * Cancels one of this phone's own status sessions and returns when the device has answered (runs on the checker thread). True if the
     * device confirmed (200, or 404 for a session that is already gone); otherwise the gate is of unknown state until a later session ends.
     */
    private boolean cancelSessionNow(String id, Link used) {
        // The device answers a cancel after a few seconds whether or not the processes are gone; ask again until it says they are, so the
        // next sign-in does not start into "busy" (PR #126's review round, P2). A device that does not say (an older build) is believed.
        long until = System.currentTimeMillis() + STOP_WAIT_MILLIS;
        while (true) {
            Boolean stopped;
            try {
                PhoneLink.Reply reply = used.call("POST", "/v1/logins/" + id + "/cancel", "{}".getBytes(StandardCharsets.UTF_8));
                stopped = LoginBusy.stopped(reply.status, reply.text());
            } catch (Exception unavailable) {
                stopped = null;
            }
            if (stopped == null) return false; // the session times out on the host by itself
            if (stopped || System.currentTimeMillis() > until) return stopped;
            try { Thread.sleep(1000); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return false; }
        }
    }

    /** Ends this phone's own status session with {@code result}: cancelled, and the gate marked uncertain if the device did not confirm. */
    private int endSession(String id, Link used, int result) {
        gateUncertain.set(!cancelSessionNow(id, used));
        return result;
    }

    /**
     * Returns once this phone's own status check, if one is still running, has left the device's gate, or after {@link #BARRIER_SECONDS}.
     * Only the checker thread's own work is waited for: another client's session or a user's login is never cancelled here. False if the
     * gate may still be held (the wait ran out, or a session of ours was not confirmed cancelled).
     */
    private boolean awaitStatusCheckEnd() {
        try {
            checker.submit(new Runnable() { @Override public void run() { /* the single checker thread is free again */ } }).get(BARRIER_SECONDS, TimeUnit.SECONDS);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return false;
        } catch (TimeoutException late) {
            return false;
        } catch (ExecutionException | RuntimeException gone) {
            /* the checker is shut down: nothing of ours is running */
        }
        return !gateUncertain.get();
    }

    // --- away from home (D31) -----------------------------------------------------------------------------------------------------

    /**
     * Which sentence the long outage shows after {@code waitedMillis}, or null while it is too early: from the link's networks (real prefixes and
     * validated internet) and the device's stored addresses ({@link AwaySetup#outage}). The words are {@link Wording#longOutage}. The networks are
     * not read before the shortest wait is over.
     */
    private AwaySetup.Failure awayFailure(PhoneLink.Pairing pairing, long waitedMillis) {
        return AwayOutage.failure(this, link, pairing, waitedMillis);
    }

    private final Runnable awayChanged = new Runnable() { @Override public void run() { awayKey = ""; updateSetup(); } };

    /**
     * The Preferences and Away rows of the Set-up area (R4-18, owner, 13 November 2026). Each row is its name and its state in words. A pending
     * offer (the preferences offer, the away offer, Tailscale's key-expiry reminder) is a state of its own row: {@link HomeRows} says which one is
     * open (key expiry first, amber, with all its actions; one at a time) and every other pending offer shows a dot and one line. Rebuilt only when
     * what the rows show changes, so a tap is never lost to a redraw.
     */
    private void updateSetup() {
        if (link == null) return;
        if (awayRow == null) { updateTabBadge(); return; } // the Tasks tab has no Set up rows, but its tab bar says when one waits
        PhoneLink.Pairing pairing = link.paired();
        if (pairing == null) return;
        final String pin = pairing.devicePin;
        final AwaySetup setup = AwayActivity.setup(this);
        long now = System.currentTimeMillis();
        final Preferences prefs = AcpApp.preferences(this);
        boolean keyDue = setup.reminderDue(pin, now), awayOffer = setup.cardVisible(pin);
        boolean prefsOffer = prefsRow != null && prefs.cardVisible(); // the setup form has no Preferences row: nothing to offer there
        AwaySetup.Status status = setup.status(pin);
        String prefsState = Wording.preferencesState(prefs.onCount(), prefs.rules().size());
        String key = keyDue + "-" + awayOffer + "-" + prefsOffer + "-" + status + "-" + setup.get().tested + "-" + prefsState + "-" + pairing.deviceName;
        if (key.equals(awayKey)) { updateTabBadge(); return; }
        awayKey = key;
        updateTabBadge();
        if (prefsRow != null) {
            HomeRows.Show show = HomeRows.show(HomeRows.Row.PREFERENCES, keyDue, awayOffer, prefsOffer);
            prefsRow.removeAllViews();
            prefsRow.addView(HomeViews.rowHeader(this, Wording.PREFERENCES_ROW, prefsState, Ui.MUTED, false, show == HomeRows.Show.DOT ? HomeViews.waitingDot(this) : null, new View.OnClickListener() {
                @Override public void onClick(View view) { PreferencesViews.edit(PhoneActivity.this, awayChanged); }
            }, null));
            if (show != HomeRows.Show.PLAIN) prefsRow.addView(Ui.text(this, PreferencesWording.PAD_CARD_TITLE, Ui.SP_SECONDARY, show == HomeRows.Show.OPEN ? Ui.TEXT : Ui.MUTED, show == HomeRows.Show.OPEN), Ui.wide(this, 2));
            View offer = show == HomeRows.Show.OPEN ? PreferencesViews.offer(this, awayChanged) : null;
            if (offer != null) prefsRow.addView(offer, Ui.wide(this, 4));
        }
        HomeRows.Show show = HomeRows.show(HomeRows.Row.AWAY, keyDue, awayOffer, prefsOffer);
        final boolean checklist = status == AwaySetup.Status.WORKS || status == AwaySetup.Status.NOT_TESTED;
        awayRow.removeAllViews();
        View mark = keyDue ? HomeViews.needsMark(this) : show == HomeRows.Show.DOT ? HomeViews.waitingDot(this) : null;
        awayRow.addView(HomeViews.rowHeader(this, AwayWording.ROW_QUESTION, AwayWording.rowState(status, setup.get().tested), Ui.MUTED, false, mark, new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (!checklist) AwayActivity.setup(PhoneActivity.this).start(pin);
                startActivity(AwayActivity.intent(PhoneActivity.this));
            }
        }, null));
        if (keyDue) { // amber, always first: the whole reminder with its four actions, the shorter-expiry sentence and the save-failure line
            LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 12);
            panel.addView(Ui.text(this, Wording.AWAY_REMINDER_TITLE, Ui.SP_BODY, Ui.NEEDS_WORD, true));
            panel.addView(AwayViews.reminderBody(this, pin, pairing.deviceName, setup.daysSinceKeyStart(pin, now), awayChanged), Ui.wide(this, 4));
            awayRow.addView(panel, Ui.wide(this, 4));
        } else if (show != HomeRows.Show.PLAIN) { // the away offer, open or waiting
            // Open, the offer needs no title: the row's own question is right above it. Waiting behind another offer, its title is the one line.
            if (show == HomeRows.Show.DOT) awayRow.addView(Ui.text(this, Wording.AWAY_CARD_TITLE, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));
            if (show == HomeRows.Show.OPEN) awayRow.addView(AwayViews.offer(this, pin, pairing.deviceName, awayChanged), Ui.wide(this, 4));
        }
    }

    // --- the status checks ----------------------------------------------------------------------------------

    /** Antigravity has no status command; every other card whose account the device lists as unknown and that was not asked yet this opening. */
    private Card nextUnchecked() {
        for (Card each : CARDS) {
            if ("agy".equals(each.harness) || tried.contains(each)) continue;
            JSONObject entry = account(each);
            if (entry != null && "unknown".equals(entry.optString("state", "unknown"))) return each;
        }
        return null;
    }

    /**
     * Asks the device to check the sign-ins it lists as unknown (POST /v1/logins with action status), one at a time, once per opening of
     * the screen. A 409 (the device is busy with a task or a sign-in) ends it silently: the next opening tries again.
     */
    private void maybeCheckStatus() {
        if (checks != CHECKS_IDLE || !resumed || mode == MODE_SIGN_IN || accounts == null || !connectedNow() || nextUnchecked() == null) return;
        checks = CHECKS_RUNNING;
        runNextCheck(++checkGeneration);
    }

    private void runNextCheck(final int gen) {
        if (gen != checkGeneration) return;
        final Card next = nextUnchecked();
        if (next == null) { checks = CHECKS_DONE; return; }
        checking = next;
        updateCards();
        final Link used = link;
        checker.submit(new Runnable() { @Override public void run() {
            final int result = statusCheck(used, next, gen);
            final JSONObject fresh = result == CHECK_ABORTED ? null : get("/v1/accounts");
            main.post(new Runnable() { @Override public void run() {
                if (gen != checkGeneration) return; // aborted: the screen cleared the check itself
                checking = null;
                tried.add(next);
                if (fresh != null) accounts = fresh;
                if (mode != MODE_SIGN_IN) updateCards();
                if (result == CHECK_BUSY) { checks = CHECKS_DONE; return; }
                runNextCheck(gen);
            } });
        } });
    }

    /**
     * One status session on the device, polled about once a second to a final state. Runs on the checker thread. The session id is kept
     * until the session is final or the device confirmed its cancellation: every other way out cancels it (that id only), and when that is
     * not confirmed, or the POST's answer was lost, {@code gateUncertain} says the device may still hold the gate.
     */
    private int statusCheck(Link used, Card card, int gen) {
        if (gen != checkGeneration) return CHECK_ABORTED;
        String id;
        try {
            JSONObject request = new JSONObject().put("harness", card.harness).put("provider", card.provider == null ? JSONObject.NULL : card.provider)
                .put("action", "status");
            PhoneLink.Reply reply = used.call("POST", "/v1/logins", request.toString().getBytes(StandardCharsets.UTF_8));
            if (reply.status == 409) return CHECK_BUSY;
            if (reply.status != 201) return CHECK_FAILED;
            id = new JSONObject(reply.text()).optString("id", null);
        } catch (IOException | JSONException unavailable) {
            gateUncertain.set(true); // a session may have been made whose id never reached us
            return CHECK_FAILED;
        }
        if (id == null) { gateUncertain.set(true); return CHECK_FAILED; }
        long deadline = System.currentTimeMillis() + CHECK_MILLIS;
        PollPace checkPace = new PollPace();
        while (true) {
            if (gen != checkGeneration) return endSession(id, used, CHECK_ABORTED);
            if (System.currentTimeMillis() > deadline) return endSession(id, used, CHECK_FAILED);
            try {
                Thread.sleep(checkPace.delayMillis());
                if (gen != checkGeneration) return endSession(id, used, CHECK_ABORTED); // the screen was left while this slept: no poll for a screen nobody sees
                PhoneLink.Reply answer = used.call("GET", "/v1/logins/" + id, null);
                if (answer.status != 200) return endSession(id, used, CHECK_FAILED);
                String text = answer.text();
                checkPace.polled(text);
                String state = new JSONObject(text).optString("state");
                if ("done".equals(state) || "failed".equals(state) || "cancelled".equals(state) || "timed_out".equals(state)) {
                    gateUncertain.set(false); // the device ended it: the gate is free
                    if (!"done".equals(state)) return CHECK_FAILED; // only a check that ran to its answer is evidence (review of #147)
                    String said = new JSONObject(text).optString("message", ""); // this check's own sentence (LoginFlows.finishStatus), not the account list, which may lag
                    return LoginFlows.SIGNED_IN.equals(said) ? CHECK_YES : LoginFlows.SIGNED_OUT.equals(said) ? CHECK_NO : CHECK_OVER;
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return endSession(id, used, CHECK_ABORTED);
            } catch (IOException | JSONException unavailable) {
                return endSession(id, used, CHECK_FAILED);
            }
        }
    }

    /** Stops the checks (the screen is leaving the cards): the running one is cancelled on the device, the rest start over when the cards are back. */
    private void abortChecks() {
        checkGeneration++;
        if (checks == CHECKS_RUNNING) checks = CHECKS_IDLE;
        if (checking != null) { checking = null; if (mode != MODE_SIGN_IN) updateCards(); }
    }

    // --- the clock ---------------------------------------------------------------------------------------------------------------

    /** Once a second while in front: the header's five-minute step, and the slow refresh of the home screen. */
    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            refreshView();
            if (mode != MODE_SIGN_IN && connectedNow() && ++ticks % REFRESH_TICKS == 0) refreshData();
            main.postDelayed(this, TICK_MILLIS);
        }
    };
}
