package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.net.Uri;
import android.util.Base64;
import android.widget.ImageView;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * One session: what the agent says as it says it, what it does, what it asks, and the box to answer in (docs/ACP.md; D43; D44).
 *
 * It follows the session's events only while it is in front ({@link AcpFollower}: no polling in the background, D35), applies them to an
 * {@link AcpTimeline} and draws that with {@link AcpViews}. The snapshot (modes, options, pending requests, controller, state) is read when
 * the screen opens and again whenever the host tells something about the session that is not a chunk of text. Nothing is ever answered for the
 * user: a permission or a question waits for a tap, and a second answer from another phone is told as "answered elsewhere".
 *
 * Every word is in {@link AcpWording}; the agent's text, a file name and the host's messages are data and are shown as they are.
 */
public final class AcpSessionActivity extends BackStepActivity implements AcpViews.Actions {
    static final String EXTRA_BACKEND = "backend", EXTRA_ID = "id", EXTRA_HARNESS = "harness";
    /** Set by New task: the conversation was just made empty for this screen (R2-23). Leaving it with nothing sent discards it. */
    static final String EXTRA_NEW = "new_task";
    private static final long RENDER_MILLIS = 90, TICK_MILLIS = 1000, BROWSER_CARD_REFRESH_MILLIS = 45_000;
    private static final int MAX_SHOWN_ITEMS = 500;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newFixedThreadPool(2);
    private Link link;
    private AcpLink acp;
    private AcpRecords records;
    private AcpTimeline timeline;
    private AcpFollower follower;
    private String backend, id, key, clientId;
    private boolean resumed, renderQueued, firstRender = true, destroyed, fresh, discarded;
    private volatile boolean linuxConfirmed; // the device has said, in an answer of this screen's own, that it can run Linux mode

    private Map<String, Object> snapshot = new HashMap<>();
    private String state = "";
    private AcpFollower.Status connection;
    private long connectionAt;
    /** "Try now" or Refresh was tapped while the device could not be reached: the screen says so until the try ends; {@code triedAt} is when the last one did (owner review, 27 November 2026). */
    private boolean retrying;
    private long triedAt;
    private int generation;

    // The views.
    private TextView title, subtitle, restingText, composerNote, connectionLine, padLine;
    private LinearLayout chatRoot, superpowersButton, restingBanner, steerRow, footerBox;
    private View dotBrowser, dotAlert;
    private Button plusButton;
    private AcpBrowserView.Card browserCard;
    private String browserUrl = "", browserTitle = "";
    private long browserMetaVersion;
    private HorizontalScrollView attachTray;
    private String footerKey = "";
    /** The last finished turn's changed files ("Changed this turn" under Finished): the turn it was fetched for, and what came back (null: none). */
    private String changedTurn = "";
    private AcpPointed.Changed changedFiles;
    private LinearLayout statusRow;
    private TextView statusLine;
    private LinearLayout connectionBox, noticeBox, pendingBox, takeoverBox, timelineBox, markHolder;
    private String markedHarness = "";
    private ScrollView scroll;
    private EditText composer;
    private Button sendButton, stopButton, jumpButton, earlierButton;

    // What is shown for each item of the timeline, and what the user opened.
    private final Map<Long, View> itemViews = new HashMap<>();
    private final Map<Long, Long> itemStamps = new HashMap<>();
    private final Set<Long> expanded = new HashSet<>(), full = new HashSet<>();
    private int shownStructure = -1, shownFrom = -1, visible = MAX_SHOWN_ITEMS;

    // The pending cards.
    private final Map<String, AcpViews.FormReader> readers = new HashMap<>();
    private final Map<String, Map<String, String>> drafts = new HashMap<>();
    private final Set<String> answering = new HashSet<>();
    private final Map<String, String> cardMessages = new HashMap<>();
    private String pendingKey = "";

    // Pictures and commands.
    private static final int PICK_PHOTO = 31;
    private static final class Attachment {
        final String mime, data;
        final Bitmap thumb;
        final long raw;

        Attachment(String mime, String data, Bitmap thumb, long raw) { this.mime = mime; this.data = data; this.thumb = thumb; this.raw = raw; }
    }
    private static final int PICK_DOCUMENT = 32, SHOW_FILES = 33;
    /** A document picked for the next message: read into memory at once (it is at most the upload budget), uploaded when the message is sent. */
    private static final class Doc {
        final String name, mime;
        final byte[] data; // null for a mention of a file the host already has
        final String text; // the text to embed, or null
        final long size;
        AcpDocs.Stored stored; // set once the host has the file

        Doc(String name, String mime, byte[] data, String text, long size) { this.name = name; this.mime = mime; this.data = data; this.text = text; this.size = size; }
    }
    private final List<Doc> docs = new ArrayList<>();
    private final List<Attachment> attachments = new ArrayList<>();
    private LinearLayout attachBox;
    private HorizontalScrollView attachScroll;
    private View photoButton, commandButton, docButton, sessionFilesButton;
    private boolean attachTrayOpen;
    // The agent's browser page (docs/BROWSER.md): opened from Superpowers or the active Browser bar.
    private AcpBrowserView browserView;
    private boolean browserUnavailable;
    private Button steerButton;
    private TextView composerHelp;
    /** Steering messages sent from here (registered before they are sent), for the one case the adapter answers {@code promptRequired}: the text is then sent as a normal message, once. */
    private AcpSteering steering;
    private String steerId, steerText;
    private long bodyLimit = PhoneLink.MAX_REQUEST;
    private boolean limitKnown, forkOn;
    private String commandHint = "";

    // Sending.
    private String sendingText, sendingId;
    private boolean resetScanOpen, resetScanRunning;
    private long resetScanFrom, resetScanShown;
    private final AcpNoteFreeze noteFreeze = new AcpNoteFreeze();
    private boolean sending;
    /** The saves of Model, Effort, a mode and options ("Save for next message") of this session, shared with every screen of it: Send waits until none is pending. */
    private AcpSettingSaves saves;
    private Runnable savesChanged;
    private String composerProblem = "";
    private Runnable afterTakeover;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        backend = getIntent().getStringExtra(EXTRA_BACKEND);
        id = getIntent().getStringExtra(EXTRA_ID);
        if (backend == null || id == null) { finish(); return; }
        fresh = getIntent().getBooleanExtra(EXTRA_NEW, false);
        key = AcpRecords.key(backend, id);
        records = AcpApp.records(this);
        clientId = records.clientId();
        try {
            link = Link.App.get(this);
            acp = AcpApp.link(this, backend);
        } catch (IOException keyProblem) {
            setContentView(Ui.text(this, Wording.PAIR_FAILED, 16, Ui.BAD, false));
            return;
        }
        AcpViews.workId = id;
        AcpViews.workDir = "";
        timeline = AcpApp.timeline(key);
        steering = AcpApp.steering(key);
        saves = AcpApp.saves(key);
        Map<String, Object> known = AcpApp.snapshot(key);
        if (known != null) { snapshot = known; AcpViews.workDir = AcpValues.str(known, "work_dir"); }
        state = AcpValues.str(snapshot, "state");
        build();
        savesChanged = new Runnable() { @Override public void run() { // main thread; attached only while this screen is resumed (onResume, onPause), so never a paused or destroyed one
            String problem = saves.takeFailure();
            if (problem != null) composerProblem = problem;
            renderComposer();
            refreshSnapshot();
        } };
        if (AcpLink.VM.equals(backend)) confirmLinux();
        if (saved != null) {
            composer.setText(saved.getString("draft", ""));
            sendingId = saved.getString("sending_id");
            sendingText = saved.getString("sending_text");
            if (saved.containsKey("sending_note")) noteFreeze.restore(sendingId, saved.getBoolean("sending_note"));
        }
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (composer != null) out.putString("draft", composer.getText().toString());
        out.putString("sending_id", sendingId);
        out.putString("sending_text", sendingText);
        Boolean frozenNote = sendingId == null ? null : noteFreeze.get(sendingId);
        if (frozenNote != null) out.putBoolean("sending_note", frozenNote);
    }

    private void build() {
        chatRoot = Ui.column(this);
        LinearLayout root = chatRoot;
        int pad = Ui.dp(this, 16);
        root.setPadding(pad, pad / 2, pad, pad / 2);

        LinearLayout top = Ui.row(this);
        top.setGravity(android.view.Gravity.CENTER_VERTICAL);
        top.addView(AcpViews.iconButton(this, Glyphs.Icon.BACK, AcpWording.BACK_TO_BOARD, new View.OnClickListener() { @Override public void onClick(View view) { finish(); } }));
        LinearLayout names = Ui.column(this);
        title = Ui.text(this, "", 18, Ui.TEXT, true);
        title.setMaxLines(1);
        title.setEllipsize(android.text.TextUtils.TruncateAt.END); // one line; a long press opens the whole title
        title.setOnLongClickListener(new View.OnLongClickListener() {
            @Override public boolean onLongClick(View view) {
                new AlertDialog.Builder(AcpSessionActivity.this).setMessage(title.getText()).setPositiveButton(Wording.DONE, null).show();
                return true;
            }
        });
        AcpViews.heading(title);
        names.addView(title);
        LinearLayout sub = Ui.row(this);
        markHolder = Ui.column(this);
        sub.addView(markHolder, new LinearLayout.LayoutParams(Ui.dp(this, 18), Ui.dp(this, 18)));
        subtitle = Ui.text(this, "", 13, Ui.MUTED, false);
        subtitle.setSingleLine(true);
        subtitle.setEllipsize(android.text.TextUtils.TruncateAt.END);
        subtitle.setPadding(Ui.dp(this, 6), 0, 0, 0);
        sub.addView(subtitle, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        names.addView(sub);
        top.addView(names, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        superpowersButton = Ui.row(this);
        superpowersButton.setGravity(android.view.Gravity.CENTER_VERTICAL);
        superpowersButton.setBackground(AcpViews.fillStroke(this, Ui.USER_BG, Ui.ACCENT, 20, 2));
        superpowersButton.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        superpowersButton.setPadding(Ui.dp(this, 12), 0, Ui.dp(this, 12), 0);
        superpowersButton.setClickable(true);
        superpowersButton.setFocusable(true);
        superpowersButton.setContentDescription(AcpWording.SUPERPOWERS_DESCRIPTION);
        superpowersButton.setTooltipText(AcpWording.SUPERPOWERS_DESCRIPTION);
        superpowersButton.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { showSuperpowers(); } });
        superpowersButton.addView(Ui.text(this, AcpWording.SUPERPOWERS, 13, Ui.ACCENT, true));
        dotBrowser = indicatorDot(Ui.ACCENT);
        dotAlert = indicatorDot(Ui.NEEDS_WORD);
        superpowersButton.addView(dotBrowser);
        superpowersButton.addView(dotAlert);
        top.addView(superpowersButton);
        root.addView(top);

        View topHairline = new View(this);
        topHairline.setBackgroundColor(Ui.DECORATIVE_BORDER);
        topHairline.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams topRuleParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(this, 1));
        topRuleParams.topMargin = Ui.dp(this, 4);
        root.addView(topHairline, topRuleParams);

        restingBanner = Ui.row(this);
        restingBanner.setGravity(android.view.Gravity.CENTER_VERTICAL);
        restingBanner.setBackground(AcpViews.fillStroke(this, Ui.USER_BG, Ui.ACCENT, 12, 1));
        restingBanner.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        restingBanner.setPadding(Ui.dp(this, 12), Ui.dp(this, 6), Ui.dp(this, 12), Ui.dp(this, 6));
        restingBanner.setClickable(true);
        restingBanner.setFocusable(true);
        restingBanner.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) {
            if (modelOption() != null) openModelSheet(); else showSuperpowers();
        } });
        restingText = Ui.text(this, "", 13, Ui.ACCENT, true);
        restingBanner.addView(restingText, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        restingBanner.setVisibility(View.GONE);
        root.addView(restingBanner, Ui.wide(this, 6));

        connectionBox = Ui.column(this);
        root.addView(connectionBox);
        statusRow = AcpViews.working(this, "");
        statusLine = AcpViews.workingText(statusRow);
        statusLine.setTypeface(statusLine.getTypeface(), android.graphics.Typeface.BOLD);
        statusLine.setTextSize(15);
        root.addView(statusRow, Ui.wide(this, 4));
        noticeBox = Ui.column(this);
        root.addView(noticeBox);
        takeoverBox = Ui.column(this);
        root.addView(takeoverBox);

        browserView = new AcpBrowserView(this, acp, id, AcpApp.phoneName(), new AcpBrowserView.Listener() {
            @Override public void unavailable() { browserUnavailable = true; closeBrowser(); renderBrowser(); renderHeader(); }
            @Override public void closeRequested() { closeBrowser(); }
            @Override public void pageMetaChanged(String url, String title, Map<String, Object> state) {
                browserUrl = url == null ? "" : url;
                browserTitle = title == null ? "" : title;
                browserMetaVersion = AcpValues.lng(state, "version", 0);
                if (state == null || state.isEmpty()) { browserUrl = ""; browserTitle = ""; browserMetaVersion = 0; }
                renderBrowserCard();
            }
        });

        scroll = new ScrollView(this);
        scroll.setSmoothScrollingEnabled(false); // reduced motion: the list jumps, it does not glide
        LinearLayout column = Ui.column(this);
        earlierButton = Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.SHOW_EARLIER, new View.OnClickListener() { @Override public void onClick(View view) { loadEarlier(); } });
        earlierButton.setVisibility(View.GONE);
        column.addView(earlierButton);
        timelineBox = Ui.column(this);
        column.addView(timelineBox);
        footerBox = Ui.column(this); // where a turn ends: "Finished · 12 s", then clear space before the bar below (R4-16, R4-17)
        column.addView(footerBox);
        scroll.addView(column);
        root.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        jumpButton = Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.JUMP_TO_LATEST, new View.OnClickListener() { @Override public void onClick(View view) { scrollToEnd(); } });
        jumpButton.setVisibility(View.GONE);
        root.addView(jumpButton);
        pendingBox = Ui.column(this);
        AcpViews.CappedScroll pendingScroll = new AcpViews.CappedScroll(this);
        pendingScroll.addView(pendingBox);
        root.addView(pendingScroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        browserCard = new AcpBrowserView.Card(this,
            new Runnable() { @Override public void run() { openBrowser(true); } },
            new Runnable() { @Override public void run() { openBrowser(false); } });
        browserCard.setVisibility(View.GONE);
        root.addView(browserCard, Ui.wide(this, 6));

        // The bar under the conversation: set apart by a hairline, slim (40 dp chips, one 48 dp row) and with exactly one filled button, Send (R4-16).
        LinearLayout.LayoutParams edgeParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(this, 1));
        edgeParams.topMargin = Ui.dp(this, 4);
        View edge = new View(this);
        edge.setBackgroundColor(Ui.DECORATIVE_BORDER);
        edge.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        root.addView(edge, edgeParams);
        composerNote = Ui.text(this, "", 13, Ui.BAD, false);
        composerNote.setVisibility(View.GONE);
        root.addView(composerNote);
        attachScroll = new HorizontalScrollView(this);
        attachBox = Ui.row(this);
        attachScroll.addView(attachBox);
        attachScroll.setVisibility(View.GONE);
        root.addView(attachScroll, Ui.wide(this, 4));
        // What this task will send with its first message: the preferences frozen when it was made, read-only (an edit of the live list would not reach it).
        padLine = Ui.text(this, AcpWording.PAD_SENT_TITLE, Ui.SP_SECONDARY, Ui.LINK, false);
        padLine.setMinHeight(Ui.dp(this, Ui.TARGET));
        padLine.setGravity(android.view.Gravity.CENTER_VERTICAL);
        padLine.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) {
            AcpRecords.Pad frozen = records.pad(key);
            PreferencesViews.sent(AcpSessionActivity.this, frozen == null ? "" : frozen.text);
        } });
        padLine.setVisibility(View.GONE);
        root.addView(padLine);
        HorizontalScrollView trayScroll = new HorizontalScrollView(this);
        trayScroll.setHorizontalScrollBarEnabled(false);
        LinearLayout tray = Ui.row(this);
        photoButton = AcpViews.iconLabelButton(this, Glyphs.Icon.PHOTO, AcpWording.PHOTO, AcpWording.ATTACH_PHOTO, new View.OnClickListener() {
            @Override public void onClick(View view) { attachTrayOpen = false; pickPhoto(); }
        });
        photoButton.setVisibility(View.GONE);
        tray.addView(photoButton, toolParams());
        docButton = AcpViews.iconLabelButton(this, Glyphs.Icon.DOCUMENT, AcpWording.ATTACH_FILE, AcpWording.ATTACH_FILE, new View.OnClickListener() {
            @Override public void onClick(View view) { attachTrayOpen = false; pickDocument(); }
        });
        docButton.setVisibility(View.GONE);
        tray.addView(docButton, toolParams());
        sessionFilesButton = AcpViews.iconLabelButton(this, Glyphs.Icon.FILES, AcpWording.ATTACH_FROM_SESSION, AcpWording.FILES, new View.OnClickListener() {
            @Override public void onClick(View view) { attachTrayOpen = false; openFiles(); }
        });
        sessionFilesButton.setVisibility(View.GONE);
        tray.addView(sessionFilesButton, toolParams());
        commandButton = AcpViews.iconLabelButton(this, null, AcpWording.SLASH, AcpWording.COMMANDS_DESCRIPTION, new View.OnClickListener() {
            @Override public void onClick(View view) { attachTrayOpen = false; renderComposer(); pickCommand(); }
        });
        commandButton.setVisibility(View.GONE);
        tray.addView(commandButton, toolParams());
        for (View chip : new View[] { photoButton, docButton, sessionFilesButton, commandButton }) {
            chip.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        }
        trayScroll.addView(tray);
        trayScroll.setVisibility(View.GONE);
        attachTray = trayScroll;
        root.addView(attachTray, Ui.wide(this, 4));

        steerRow = Ui.row(this);
        steerRow.setGravity(android.view.Gravity.CENTER_VERTICAL);
        composerHelp = Ui.text(this, "", 12, Ui.MUTED, false);
        composerHelp.setVisibility(View.GONE);
        steerRow.addView(composerHelp, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        steerButton = Ui.button(this, Ui.Kind.TONAL, AcpWording.STEER, new View.OnClickListener() { @Override public void onClick(View view) { steer(); } });
        steerButton.setContentDescription(AcpWording.STEER_DESCRIPTION);
        steerButton.setVisibility(View.GONE);
        steerRow.addView(steerButton);
        steerRow.setVisibility(View.GONE);
        root.addView(steerRow, Ui.wide(this, 4));

        LinearLayout row = Ui.row(this);
        row.setGravity(android.view.Gravity.CENTER_VERTICAL);
        plusButton = Ui.button(this, Ui.Kind.TONAL, AcpWording.ATTACH_PLUS, new View.OnClickListener() {
            @Override public void onClick(View view) { attachTrayOpen = !attachTrayOpen; renderComposer(); }
        });
        plusButton.setMinWidth(Ui.dp(this, Ui.TARGET));
        plusButton.setMinimumWidth(Ui.dp(this, Ui.TARGET));
        plusButton.setPadding(0, 0, 0, 0);
        plusButton.setTextSize(18);
        plusButton.setContentDescription(AcpWording.ATTACH_MORE);
        LinearLayout.LayoutParams plusParams = new LinearLayout.LayoutParams(Ui.dp(this, Ui.TARGET), ViewGroup.LayoutParams.WRAP_CONTENT);
        plusParams.rightMargin = Ui.dp(this, 6);
        row.addView(plusButton, plusParams);
        composer = new AcpComposerField(this);
        ((AcpComposerField) composer).onImage(new AcpComposerField.Receiver() { // a picture pasted or sent by the keyboard goes the way a picked photo does (R4-11)
            @Override public void image(byte[] data) { takePastedPhoto(data); }

            @Override public void unreadable(boolean tooBig) { composerProblem = tooBig ? AcpWording.PHOTO_TOO_BIG : AcpWording.PHOTO_FAILED; renderComposer(); }
        });
        composer.setHint(AcpWording.COMPOSER_HINT);
        composer.setContentDescription(AcpWording.COMPOSER_DESCRIPTION);
        composer.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        composer.setImeOptions(EditorInfo.IME_FLAG_NO_ENTER_ACTION);
        composer.setMinLines(1);
        composer.setMaxLines(6);
        composer.setMinHeight(Ui.dp(this, 48));
        row.addView(composer, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        sendButton = Ui.button(this, Ui.Kind.PRIMARY, AcpWording.SEND, new View.OnClickListener() { @Override public void onClick(View view) { send(); } });
        row.addView(sendButton);
        stopButton = Ui.button(this, Ui.Kind.OUTLINE, AcpWording.STOP, new View.OnClickListener() { @Override public void onClick(View view) { stop(); } });
        stopButton.setTextColor(Ui.BAD);
        stopButton.setVisibility(View.GONE);
        row.addView(stopButton);
        root.addView(row, Ui.wide(this, 2));

        scroll.setOnScrollChangeListener(new View.OnScrollChangeListener() {
            @Override public void onScrollChange(View view, int x, int y, int oldX, int oldY) { if (nearBottom()) jumpButton.setVisibility(View.GONE); }
        });
        FrameLayout screen = new FrameLayout(this);
        screen.addView(chatRoot, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        screen.addView(browserView, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        Ui.fitSystemBars(screen);
        setContentView(screen);
        renderAll();
    }

    private View indicatorDot(int color) {
        View view = AcpViews.dot(this, color, "", false);
        view.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Ui.dp(this, 7), Ui.dp(this, 7));
        lp.leftMargin = Ui.dp(this, 6);
        view.setLayoutParams(lp);
        view.setVisibility(View.GONE);
        return view;
    }

    // --- lifecycle ----------------------------------------------------------------------------------------------------------------

    @Override protected void onResume() {
        super.onResume();
        if (link == null || acp == null) return;
        resumed = true;
        saves.attach(savesChanged); // from here a save's answer reaches this screen; one that came while it was paused is still kept in the saves
        String missed = saves.takeFailure(); // a save that failed while no screen of this session was resumed
        if (missed != null) composerProblem = missed;
        renderComposer(); // Send and Steer follow the saves still pending, whoever submitted them
        if (browserView != null) browserView.resume();
        records.opened(key, System.currentTimeMillis());
        link.setObserver(new PhoneLink.Listener() {
            @Override public void onConnection(PhoneLink.Connection state) {
                main.post(new Runnable() { @Override public void run() {
                    if (state.state == PhoneLink.State.CONNECTED && follower != null) follower.wake();
                    if (retrying && state.state != PhoneLink.State.UNPAIRED) { retrying = false; triedAt = state.state == PhoneLink.State.CONNECTED ? 0 : System.currentTimeMillis(); renderConnection(); renderStatus(); } // the link's own attempt ended: with the device back, or still silent
                } });
            }
        });
        link.start();
        startFollowing();
        refreshSnapshot();
        main.postDelayed(ticker, TICK_MILLIS);
        main.postDelayed(browserCardRefresh, BROWSER_CARD_REFRESH_MILLIS);
    }

    @Override protected void onPause() {
        resumed = false;
        if (saves != null) saves.detach(savesChanged); // a save in flight goes on; its answer waits in the saves until a screen is resumed again
        if (browserView != null) browserView.pause();
        if (follower != null) { follower.stop(); follower = null; }
        main.removeCallbacks(ticker);
        main.removeCallbacks(browserCardRefresh);
        main.removeCallbacks(renderTask);
        renderQueued = false;
        if (link != null) { link.setObserver(null); link.stop(); }
        if (timeline != null && records != null) { records.seen(key, timeline.lastSeq); records.opened(key, System.currentTimeMillis()); } // the last time it was on screen
        if (isFinishing()) discardIfEmpty();
        super.onPause();
    }

    /**
     * The user leaves a conversation New task made and wrote nothing in (no message sent, the box empty, nothing attached): it is deleted on the
     * device, so abandoned empty sessions do not pile up toward its session cap (R2-23, the consult's condition). On its own thread: the screen is
     * going. If the device cannot be reached, or another phone controls it, the record stays and New task's sweep ({@link AcpBlank}) tries again.
     */
    private void discardIfEmpty() {
        if (discarded || !fresh || timeline == null || records == null || !blankNow() || sending || composer == null || !composer.getText().toString().trim().isEmpty() || !attachments.isEmpty() || !docs.isEmpty()) return;
        if (!timeline.pending().isEmpty()) return;
        discarded = true;
        final AcpLink session = acp;
        final AcpRecords kept = records;
        final String sessionKey = key, sessionId = id;
        new Thread(new Runnable() { @Override public void run() {
            try {
                Map<String, Object> now = session.snapshot(sessionId);
                if (AcpBlank.stillStarting(now)) return; // not deletable yet: the record stays for New task's sweep
                if (!AcpBlank.unused(now)) { kept.clearBlank(sessionKey); return; }
                session.deleteIfEmpty(sessionId); // the host checks again, atomically: a message sent since the snapshot keeps the conversation
                kept.forget(sessionKey);
                AcpApp.dropTimeline(sessionKey);
            } catch (AcpLink.Failure refused) {
                if (refused.status == 404) kept.forget(sessionKey);
                else if (AcpBlank.isNotEmpty(refused)) kept.clearBlank(sessionKey); // used since: kept, no longer blank
            } catch (IOException unreachable) {
                // kept for the sweep
            }
        } }, "discard-empty-session").start();
    }

    @Override protected void onDestroy() {
        destroyed = true;
        worker.shutdownNow();
        super.onDestroy();
        if (browserView != null) browserView.destroy(); // the page goes back to the agent
    }

    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            if (connection != null && connection.phase == AcpFollower.Phase.RECONNECTING) renderConnection();
            main.postDelayed(this, TICK_MILLIS);
        }
    };

    /**
     * While the quiet browser card is on screen (the overlay closed), the page can be cleared on the device (an idle reset, a close) with no event
     * to the phone: read the snapshot again now and then so the card stops naming a page that is gone. One snapshot read, never a frame; it runs
     * only resumed with the card visible, and is cancelled in onPause.
     */
    private final Runnable browserCardRefresh = new Runnable() {
        @Override public void run() {
            if (destroyed || !resumed) return;
            if (browserCard != null && browserCard.getVisibility() == View.VISIBLE && (browserView == null || !browserView.isOpen())) refreshSnapshot();
            main.postDelayed(this, BROWSER_CARD_REFRESH_MILLIS);
        }
    };

    private void startFollowing() {
        if (follower != null) follower.stop();
        final int mine = ++generation;
        long cursor = timeline.lastSeq > 0 ? timeline.lastSeq : -1;
        follower = new AcpFollower(acp, id, cursor, new AcpFollower.Sink() {
            @Override public void onEvents(final List<Map<String, Object>> events, final boolean reset, final AcpLink.Page page) {
                main.post(new Runnable() { @Override public void run() { if (mine == generation && resumed) applyEvents(events, reset, page); } });
            }

            @Override public void onStatus(final AcpFollower.Status status) {
                main.post(new Runnable() { @Override public void run() { if (mine == generation && resumed) setConnection(status); } });
            }
        });
        follower.start();
    }

    // --- events -----------------------------------------------------------------------------------------------------------------------

    private void applyEvents(List<Map<String, Object>> events, boolean reset, AcpLink.Page page) {
        boolean details = reset;
        AcpRecords.Local before = records.get(key);
        long shown = before == null ? 0 : before.seen;
        if (AcpTimeline.contextResetAfter(events, shown)) records.markOwed(key); // the agent lost the conversation: the preferences note goes with the next message
        AcpRecords.Pad padRecord = records.pad(key);
        if (reset && !resetScanOpen && padRecord != null && !padRecord.owed && page.more && !events.isEmpty() && AcpValues.lng(events.get(0), "seq", 0) > shown + 1) {
            resetScanOpen = true; // the pages before this one were never read: the cursor stays where it is until they have been
            resetScanFrom = AcpValues.lng(events.get(0), "seq", 0);
            resetScanShown = shown;
        }
        startResetScan();
        if (reset) { timeline.reset(); firstRender = true; }
        boolean watchBrowserTools = AcpLink.APP.equals(backend) && AcpValues.bool(snapshot, "browser_available", false)
            && !browserUnavailable && (browserView == null || !browserView.isOpen());
        for (Map<String, Object> event : events) {
            timeline.apply(event);
            String kind = AcpValues.str(event, "kind");
            if (kind.equals("host") || kind.equals("request") || kind.equals("response")) details = true; // a mode or option change answers as a response
            else if (watchBrowserTools && kind.equals("update")) {
                String su = AcpValues.str(AcpValues.map(AcpValues.map(AcpValues.map(event, "msg"), "params"), "update"), "sessionUpdate");
                if ("tool_call".equals(su) || "tool_call_update".equals(su)) details = true;
            }
        }
        if (reset) {
            timeline.lastSeq = Math.max(timeline.lastSeq, page.head);
            if (!timeline.hasEarlier) { // a page so big that the timeline already dropped its oldest items has set this itself
                timeline.hasEarlier = page.more;
                timeline.earlierBefore = events.isEmpty() ? 0 : AcpValues.lng(events.get(0), "seq", 0);
            }
        }
        if (!page.state.isEmpty()) {
            if (!page.state.equals(state)) details = true;
            state = page.state;
        }
        resendLateSteers();
        if (!resetScanOpen) records.seen(key, timeline.lastSeq);
        if (details) refreshSnapshot();
        scheduleRender();
    }

    /** Reads the pages before the newest one for a context_reset the cursor has not passed; until it has, {@code records.seen} does not advance. A failed read is tried again with the next events. */
    private void startResetScan() {
        if (!resetScanOpen || resetScanRunning) return;
        resetScanRunning = true;
        final long from = resetScanFrom, shown = resetScanShown;
        final int mine = generation;
        worker.submit(new Runnable() { @Override public void run() {
            boolean found = false, ok = true;
            try {
                found = AcpTimeline.resetInOlderPages(new AcpTimeline.Older() {
                    @Override public AcpLink.Page before(long seq) throws IOException { return acp.transcript(id, seq, 0); }
                }, from, true, shown);
            } catch (IOException failed) {
                ok = false;
            }
            final boolean reset = found, done = ok;
            main.post(new Runnable() { @Override public void run() {
                resetScanRunning = false;
                if (!done || mine != generation) return;
                if (reset) records.markOwed(key);
                resetScanOpen = false;
                records.seen(key, timeline.lastSeq);
            } });
        } });
    }

    private void setConnection(AcpFollower.Status status) {
        boolean wasLive = connection == null || connection.phase == AcpFollower.Phase.LIVE;
        connection = status;
        connectionAt = System.currentTimeMillis();
        if (retrying) { retrying = false; triedAt = connectionAt; } // the try the person asked for has ended: with an answer or without
        if (status.phase == AcpFollower.Phase.LIVE) triedAt = 0;
        if (status.phase == AcpFollower.Phase.LIVE && !wasLive) refreshSnapshot();
        renderConnection();
        renderStatus(); // "Loading…" is "Can't load this task" while the device cannot be reached, and back
        renderHeader();
        renderComposer();
    }

    /** True while the follower's last word was that the device cannot be reached (it keeps trying). */
    private boolean unreachable() { return connection != null && connection.phase == AcpFollower.Phase.RECONNECTING; }

    /**
     * "Try now" and Options > Refresh: the attempt starts at once and the screen says so ("Trying the tablet again…") until it ends, then says it did not work and when
     * (owner review, 27 November 2026). Only while the device cannot be reached; a screen that is up to date has nothing to show.
     */
    private void retryNow() {
        link.reconnectNow();
        if (follower != null) follower.wake();
        refreshSnapshot();
        if (!unreachable() && link.connection().state == PhoneLink.State.CONNECTED) return; // up to date and reachable: nothing to show
        retrying = true; // also while the follower still waits on a long poll but the app's own link has already lost the device
        renderConnection();
        renderStatus();
    }

    /**
     * The one way a snapshot the host gave (a read, or the answer to an attach) reaches the screen: through {@link AcpTimeline#applySnapshot}, which
     * drops one asked for before a reset or older than what is known. BEHIND_EVENTS asks again. True if it was applied.
     */
    private boolean admitSnapshot(int ticket, Map<String, Object> fresh) {
        AcpTimeline.Snapshot taken = timeline.applySnapshot(ticket, fresh);
        if (taken == AcpTimeline.Snapshot.BEHIND_EVENTS) { refreshSnapshot(); return false; } // events came in after it was taken: ask again
        if (taken != AcpTimeline.Snapshot.APPLIED) return false;
        snapshot = fresh;
        AcpApp.snapshot(key, fresh);
        state = AcpValues.str(fresh, "state");
        String folder = AcpValues.str(fresh, "work_dir");
        if (!folder.equals(AcpViews.workDir)) { AcpViews.workDir = folder; itemStamps.clear(); } // paths in the views are shown in the workspace's words: rebuild them once the folder is known
        return true;
    }

    /** The snapshot (modes, options, controller, pending requests), read on the worker; the screen updates when it arrives. */
    private void refreshSnapshot() {
        if (worker.isShutdown()) return;
        final int ticket = timeline.snapshotTicket(); // read on the main thread: a reset after this makes the answer belong to a view that is gone
        worker.submit(new Runnable() { @Override public void run() {
            try {
                if (!limitKnown) loadLimit();
                final Map<String, Object> fresh = acp.snapshot(id);
                main.post(new Runnable() { @Override public void run() {
                    if (destroyed) return;
                    if (admitSnapshot(ticket, fresh)) scheduleRender();
                } });
            } catch (AcpLink.Failure gone) {
                if (gone.status == 404) main.post(new Runnable() { @Override public void run() { setConnection(new AcpFollower.Status(AcpFollower.Phase.GONE, 0, 0, "")); } });
            } catch (IOException unreachable) {
                // the follower reports the connection; the snapshot is read again when it is back
            }
        } });
    }

    // --- drawing --------------------------------------------------------------------------------------------------------------------------

    private void scheduleRender() {
        if (renderQueued || destroyed) return;
        renderQueued = true;
        main.postDelayed(renderTask, RENDER_MILLIS);
    }

    private final Runnable renderTask = new Runnable() { @Override public void run() { renderQueued = false; renderAll(); } };

    private void renderAll() {
        levels = AcpThinking.of(timeline.configOptions);
        renderHeader();
        renderRestingBanner();
        renderConnection();
        renderStatus();
        renderNotices();
        renderTakeover();
        renderBrowser();
        renderTimeline();
        renderFooter();
        renderPending();
        renderComposer();
    }

    /** The agent's id: the snapshot's, and until the first snapshot has arrived the one New task opened this screen for. */
    private String harnessId() {
        String fromSnapshot = AcpValues.str(snapshot, "harness");
        String asked = getIntent().getStringExtra(EXTRA_HARNESS);
        return fromSnapshot.isEmpty() && asked != null ? asked : fromSnapshot;
    }

    private String harnessName() { return AcpWording.harnessName(harnessId()); }

    /** True while the conversation is empty and New task made it: nothing has been sent in it. */
    private boolean blankNow() {
        if (!records.isBlank(key)) return false;
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).kind == AcpTimeline.USER) return false;
        return AcpValues.map(snapshot, "last_turn").isEmpty();
    }

    /** True when this screen may say "Linux mode": the session is on that backend and the device just confirmed it (see {@link #confirmLinux}). */
    private boolean linuxShown() { return AcpLink.VM.equals(backend) && linuxConfirmed; }

    /** Asks the device (its info answer, never remembered between screens) whether it confirms Linux mode; until it does, and if it does not, the screen names no Linux mode. */
    private void confirmLinux() {
        worker.submit(new Runnable() { @Override public void run() {
            final boolean confirmed = AcpBackends.offersLinux(AcpApp.backends(AcpSessionActivity.this));
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || confirmed == linuxConfirmed) return;
                linuxConfirmed = confirmed;
                scheduleRender();
            } });
        } });
    }

    private void renderHeader() {
        String hostTitle = AcpValues.str(snapshot, "title"); // the host's record decides (it keeps the user's own words over a harness title that quotes the preferences note)
        String name = hostTitle.isEmpty() ? timeline.title : hostTitle;
        name = AcpRecords.shownTitle(name);
        if (name.isEmpty()) { // no title from the agent yet: the first message's first line
            for (AcpTimeline.Item item : timeline.items) {
                if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).kind == AcpTimeline.USER) { name = AcpRecords.titleFrom(((AcpTimeline.Text) item).text.toString()); break; }
            }
            if (name.isEmpty()) name = records.title(key);
            else records.setTitle(key, name);
        }
        title.setText(name.isEmpty() ? (blankNow() ? AcpWording.NEW_TASK_TITLE : AcpWording.UNTITLED) : name);
        title.setContentDescription(title.getText());
        String harness = harnessName();
        subtitle.setText(AcpWording.headerSubtitle(harness, headerModelName(), AcpLink.VM.equals(backend) && LinuxMode.OFFERED && linuxShown()));
        String harnessId = harnessId();
        if (!harnessId.equals(markedHarness)) { // the tile beside the agent's name: original monogram, the name is the label
            markedHarness = harnessId;
            markHolder.removeAllViews();
            if (!harnessId.isEmpty()) markHolder.addView(Glyphs.mark(this, harnessId, 18));
        }
        renderIndicators();
        renderRestingBanner();
    }

    private String headerModelName() {
        Map<String, Object> option = modelOption();
        boolean starting = state.isEmpty() || "starting".equals(state) || "queued".equals(state);
        if (starting || (state.isEmpty() && unreachable()) || "failed".equals(state) || option == null) return "";
        String current = AcpValues.str(option, "currentValue");
        return current.isEmpty() ? "" : AcpModes.currentName(option);
    }

    private String effortShortLabel() {
        if (levels == null) return "";
        if (levels.isAuto && levels.auto != null) return levels.auto.name;
        return levels.current >= 0 ? levels.shortName(levels.current, levels.levels.size() >= 6) : "";
    }

    private void renderIndicators() {
        if (dotBrowser == null || dotAlert == null) return;
        boolean browserActive = AcpLink.APP.equals(backend) && AcpValues.bool(snapshot, "browser_available", false) && !browserUnavailable
            && ((browserView != null && browserView.isOpen()) || browserHasPage());
        dotBrowser.setVisibility(browserActive ? View.VISIBLE : View.GONE);
        Map<String, Object> mOpt = modelOption();
        boolean needsModel = mOpt != null && AcpValues.str(mOpt, "currentValue").isEmpty() && !AcpModes.choices(mOpt).isEmpty();
        String remState = AcpValues.str(remote(), "state");
        boolean continueAlert = "not_connected".equals(remState) || "unavailable".equals(remState);
        boolean activeState = !state.isEmpty() && !"starting".equals(state) && !"queued".equals(state) && !"failed".equals(state);
        dotAlert.setVisibility(activeState && (needsModel || continueAlert) ? View.VISIBLE : View.GONE);
    }

    private void renderRestingBanner() {
        if (restingBanner == null) return;
        boolean show = "parked".equals(state) && !lastTurnFailed();
        restingBanner.setVisibility(show ? View.VISIBLE : View.GONE);
        if (!show) return;
        restingText.setText(AcpWording.restingBanner(harnessName(), headerModelName(), effortShortLabel()));
    }

    /** The model option of the session, if the agent has one (a select option of the category "model"). */
    private Map<String, Object> modelOption() {
        for (Map<String, Object> option : timeline.configOptions) if ("model".equals(AcpValues.str(option, "category")) && !AcpModes.isBoolean(option)) return option;
        return null;
    }

    private void openModelSheet() {
        final Map<String, Object> option = modelOption();
        if (option == null) return;
        if (state.isEmpty() || "starting".equals(state) || "queued".equals(state) || "failed".equals(state)) {
            composerProblem = AcpWording.MODEL_WAITING;
            renderComposer();
            return;
        }
        final String hId = harnessId();
        boolean resting = "parked".equals(state);
        final String prevDefault = AcpModelPrefs.model(this, hId);
        AcpModelSheet.show(this, hId, harnessName(), option, levels, resting, prevDefault, new AcpModelSheet.Callback() {
            @Override public void apply(String modelValue, boolean modelChanged, String effortValue, boolean effortChanged, boolean saveAsDefault) {
                if (hId != null && !hId.isEmpty()) {
                    if (saveAsDefault) AcpModelPrefs.remember(AcpSessionActivity.this, hId, modelValue);
                    else if (modelValue.equals(prevDefault)) AcpModelPrefs.clear(AcpSessionActivity.this, hId);
                }
                String modelId = AcpValues.str(option, "id");
                if (modelChanged && effortChanged && levels != null) saveSettings(null, new Change(false, modelId, modelValue), new Change(false, levels.optionId, effortValue));
                else if (modelChanged) saveSettings(null, new Change(false, modelId, modelValue));
                else if (effortChanged && levels != null) saveSettings(null, new Change(false, levels.optionId, effortValue));
            }
        });
    }

    /** The countdown line of the panel on screen, and what the rest of that panel is made of: between two ticks only the countdown changes, so only it is rewritten (the panel was rebuilt every second). */
    private TextView countdownLine;
    private String panelShape = "";

    private void renderConnection() {
        boolean down = connection != null && (connection.phase == AcpFollower.Phase.RECONNECTING || (connection.phase == AcpFollower.Phase.LIVE && (retrying || (triedAt > 0 && link.connection().state != PhoneLink.State.CONNECTED)))); // a retry, or its failure, while the follower is still waiting on a long poll but the link is down
        if (down) {
            long now = System.currentTimeMillis();
            long left = connection.phase == AcpFollower.Phase.RECONNECTING ? Math.max(0, connection.retryInMillis - (now - connectionAt)) / 1000 : 0;
            String countdown = retrying ? AcpWording.retryingNow(device()) : AcpWording.reconnecting(left, device());
            String tried = !retrying && triedAt > 0 ? AcpWording.stillCannotReach(device(), new java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.ENGLISH).format(new java.util.Date(triedAt))) : ""; // a try the person asked for ended without an answer: said, with the time, so a tap is never answered with nothing
            String last = Wording.lastReached(link.lastAnsweredMillis(), now);
            // Owner, 25 and 27 November 2026 (D82): with the app open, away from home and this phone's Tailscale on, say that the device's Tailscale is the thing to open.
            // Whatever the task is doing, or whether it can be loaded at all: the person is looking at it. The outage is the app's own link to the device being down, not
            // this follower retrying (an agent that fails while the device answers is not a Tailscale problem).
            String warning = AwayOutage.warning(this, link, device());
            String shape = retrying + "|" + tried + "|" + last + "|" + warning;
            if (shape.equals(panelShape) && countdownLine != null && connectionBox.getChildCount() > 0) { countdownLine.setText(countdown); return; }
            connectionBox.removeAllViews();
            LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 10);
            countdownLine = Ui.text(this, countdown, 14, Ui.TEXT, false);
            countdownLine.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            panel.addView(countdownLine);
            if (!tried.isEmpty()) panel.addView(Ui.text(this, tried, 14, Ui.TEXT, false), Ui.wide(this, 4));
            if (!last.isEmpty()) panel.addView(Ui.text(this, last, 13, Ui.MUTED, false), Ui.wide(this, 4));
            if (warning != null) panel.addView(Ui.text(this, warning, 14, Ui.TEXT, true), Ui.wide(this, 6));
            panel.addView(Ui.button(this, Ui.Kind.TONAL, Wording.TRY_NOW, new View.OnClickListener() {
                @Override public void onClick(View view) { retryNow(); }
            }), Ui.wide(this, 4));
            connectionBox.addView(panel, Ui.wide(this, 4));
            panelShape = shape;
            return;
        }
        panelShape = "";
        countdownLine = null;
        connectionBox.removeAllViews();
        if (connection == null || connection.phase == AcpFollower.Phase.LIVE) return;
        LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 10);
        switch (connection.phase) {
            case GONE: panel.addView(Ui.text(this, AcpWording.sessionGone(device()), 14, Ui.TEXT, false)); break;
            default: panel.addView(Ui.text(this, Wording.UNPAIRED, 14, Ui.TEXT, false));
        }
        connectionBox.addView(panel, Ui.wide(this, 4));
    }

    /** The home device's name for the words that name it ({@link AcpWording} says "your spare phone or tablet" when it is null). */
    private String device() { return AcpApp.deviceName(this); }

    private void renderStatus() {
        Map<String, Object> error = AcpValues.map(snapshot, "error");
        boolean quiet = ("idle".equals(state) || "parked".equals(state)) && !lastTurnFailed();
        boolean cannotLoad = state.isEmpty() && unreachable(); // never read from the device, and it cannot be reached now: said, instead of "Loading…" for ever (owner review, 27 November 2026)
        boolean waiting = !cannotLoad && (state.isEmpty() || "starting".equals(state) || "queued".equals(state) || "running".equals(state));
        String line = cannotLoad ? AcpWording.cannotLoad(device()) : state.isEmpty() ? (harnessName().isEmpty() ? AcpWording.LOADING : AcpWording.stateLine("starting", harnessName(), "", "", device())) : AcpWording.stateLine(state, harnessName(), AcpValues.str(snapshot, "queue_reason"), AcpValues.str(error, "code"), device());
        if (("idle".equals(state) || "parked".equals(state)) && lastTurnFailed()) { line = AcpWording.TURN_FAILED; quiet = false; }
        statusLine.setText(line);
        statusRow.setVisibility(quiet ? View.GONE : View.VISIBLE);
        statusRow.getChildAt(0).setVisibility(waiting ? View.VISIBLE : View.GONE); // the spinner: on every wait, gone when there is nothing to wait for
        int color = Ui.TEXT;
        if ("requires_action".equals(state) || "failed".equals(state) || cannotLoad) color = Ui.NEEDS_WORD;
        statusLine.setTextColor(color);
    }

    private String currentUsageText() {
        Map<String, Object> usage = timeline.usage;
        String usageText = AcpWording.usage(AcpValues.lng(usage, "used", -1), AcpValues.lng(usage, "size", -1), AcpValues.dbl(AcpValues.map(usage, "cost"), "amount", -1), AcpValues.str(AcpValues.map(usage, "cost"), "currency"));
        AcpUsage.Quota quota = AcpUsage.quota(usage);
        String quotaText = quota == null ? "" : AcpWording.quotaLine(quota, System.currentTimeMillis() / 1000);
        if (!quotaText.isEmpty()) usageText += (usageText.isEmpty() ? "" : "\n") + quotaText;
        return usageText;
    }

    /** The cards that explain a state: sign in, a failed start, an agent that does not ask, a context reset, or urgent quota warning. */
    private void renderNotices() {
        noticeBox.removeAllViews();
        Map<String, Object> error = AcpValues.map(snapshot, "error");
        Map<String, Object> adapter = AcpValues.map(snapshot, "adapter");
        if ("failed".equals(state)) {
            boolean auth = "auth_required".equals(AcpValues.str(error, "code"));
            LinearLayout panel = AcpViews.panel(this, Ui.DIDNT_TINT, 12);
            panel.addView(Ui.text(this, auth ? AcpWording.signInNeeded(harnessName(), linuxShown(), device()) : AcpWording.START_FAILED, 15, Ui.TEXT, false));
            String message = AcpValues.str(error, "message");
            if (!auth && !message.isEmpty()) panel.addView(Ui.text(this, message, 13, Ui.MUTED, false), Ui.wide(this, 4));
            if (auth && !AcpLink.VM.equals(backend)) {
                panel.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SIGN_IN, new View.OnClickListener() {
                    @Override public void onClick(View view) { startActivity(new Intent(AcpSessionActivity.this, PhoneActivity.class)); }
                }), Ui.wide(this, 6));
            } else if (!auth) {
                panel.addView(Ui.text(this, AcpWording.RETRY_BY_MESSAGE, 13, Ui.MUTED, false), Ui.wide(this, 4));
            }
            noticeBox.addView(panel, Ui.wide(this, 6));
        }
        String protection = AcpValues.str(adapter, "protection_note"); // the host's own words, shown as they are
        boolean noAsking = !adapter.isEmpty() && Boolean.FALSE.equals(adapter.get("asks_permission"));
        if (!protection.isEmpty() || noAsking) {
            LinearLayout panel = AcpViews.panel(this, Ui.CODE_BG, 10);
            panel.addView(Ui.text(this, protection.isEmpty() ? AcpWording.noAsking(harnessName()) : protection, 13, Ui.TEXT, false));
            noticeBox.addView(panel, Ui.wide(this, 6));
        }
        AcpUsage.Quota quota = AcpUsage.quota(timeline.usage);
        if (quota != null && ("rejected".equals(quota.status) || "allowed_warning".equals(quota.status))) {
            String qLine = AcpWording.quotaLine(quota, System.currentTimeMillis() / 1000);
            if (!qLine.isEmpty()) {
                LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 10);
                panel.addView(Ui.text(this, qLine, 13, Ui.NEEDS_WORD, true));
                noticeBox.addView(panel, Ui.wide(this, 6));
            }
        }
        for (Map<String, Object> option : timeline.configOptions) {
            if ("model".equals(AcpValues.str(option, "category")) && !AcpModes.isBoolean(option) && AcpValues.str(option, "currentValue").isEmpty() && !AcpModes.choices(option).isEmpty()) {
                TextView notice = Ui.text(this, AcpWording.CHOOSE_MODEL, 14, Ui.NEEDS_WORD, true); // Pi starts with no model set
                notice.setMinHeight(Ui.dp(this, Ui.TARGET));
                notice.setGravity(android.view.Gravity.CENTER_VERTICAL);
                notice.setClickable(true);
                notice.setFocusable(true);
                notice.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { openModelSheet(); } });
                noticeBox.addView(notice, Ui.wide(this, 6));
                break;
            }
        }
        if (AcpValues.bool(AcpValues.map(snapshot, "acp"), "context_reset", false)) {
            noticeBox.addView(Ui.text(this, AcpWording.CONTEXT_RESET, 13, Ui.MUTED, false), Ui.wide(this, 6));
        }
    }

    @Override protected void onBackStep() {
        if (browserView != null && browserView.isOpen()) closeBrowser();
    }

    private boolean browserHasPage() { return !AcpValues.map(snapshot, "browser").isEmpty(); }

    /** Keeps the quiet browser card synced with snapshot + last frame metadata, and closes the overlay if the backend stops supporting it. */
    private void renderBrowser() {
        if (browserView == null) return;
        boolean shown = AcpLink.APP.equals(backend) && AcpValues.bool(snapshot, "browser_available", false) && !browserUnavailable;
        if (!shown) {
            if (browserView.isOpen()) closeBrowser();
            browserUrl = "";
            browserTitle = "";
            browserMetaVersion = 0;
        } else {
            Map<String, Object> bState = AcpValues.map(snapshot, "browser");
            browserView.setState(bState);
            syncBrowserMeta(bState);
        }
        renderBrowserCard();
        renderIndicators();
    }

    private void syncBrowserMeta(Map<String, Object> bState) {
        if (bState.isEmpty()) {
            if (browserView == null || !browserView.isOpen()) {
                browserUrl = "";
                browserTitle = "";
                browserMetaVersion = 0;
            }
            return;
        }
        String snapUrl = AcpValues.str(bState, "url");
        String snapTitle = AcpValues.str(bState, "title");
        long snapVer = AcpValues.lng(bState, "version", 0);
        if (!snapUrl.isEmpty() || !snapTitle.isEmpty()) {
            browserUrl = snapUrl;
            browserTitle = snapTitle;
            browserMetaVersion = snapVer;
        } else if (snapVer != 0 && snapVer != browserMetaVersion && (browserView == null || !browserView.isOpen())) {
            browserUrl = "";
            browserTitle = "";
            browserMetaVersion = snapVer;
        }
    }

    private void renderBrowserCard() {
        if (browserCard == null) return;
        boolean shown = AcpLink.APP.equals(backend) && AcpValues.bool(snapshot, "browser_available", false) && !browserUnavailable;
        boolean showCard = shown && browserHasPage() && (browserView == null || !browserView.isOpen());
        browserCard.setVisibility(showCard ? View.VISIBLE : View.GONE);
        if (showCard) {
            Map<String, Object> bState = AcpValues.map(snapshot, "browser");
            syncBrowserMeta(bState);
            browserCard.bind(browserUrl, browserTitle, bState, clientId);
        }
    }

    private void openBrowser(boolean takeNow) {
        if (browserView == null || browserUnavailable) return;
        if (composer != null && composer.hasFocus()) {
            android.view.inputmethod.InputMethodManager keyboard = getSystemService(android.view.inputmethod.InputMethodManager.class);
            if (keyboard != null) keyboard.hideSoftInputFromWindow(composer.getWindowToken(), 0);
            composer.clearFocus();
        }
        chatRoot.setVisibility(View.GONE);
        browserView.open(true, takeNow);
        backStep(true);
        renderBrowser();
    }

    private void closeBrowser() {
        if (browserView == null) return;
        boolean wasOpen = browserView.isOpen();
        browserView.open(false, false);
        chatRoot.setVisibility(View.VISIBLE);
        backStep(false);
        renderBrowser();
        if (wasOpen) refreshSnapshot();
    }

    private void toggleBrowser() {
        if (browserView != null && browserView.isOpen()) closeBrowser();
        else openBrowser(false);
    }

    private void renderTakeover() {
        takeoverBox.removeAllViews();
        Map<String, Object> controller = AcpValues.map(snapshot, "controller");
        String who = AcpValues.str(controller, "client");
        if (who.isEmpty() || who.equals(clientId)) return;
        LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 10);
        String name = AcpValues.str(controller, "name");
        panel.addView(Ui.text(this, AcpWording.otherController(name), 14, Ui.TEXT, false));
        panel.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.TAKE_OVER, new View.OnClickListener() { @Override public void onClick(View view) { takeOver(null); } }), Ui.wide(this, 4));
        takeoverBox.addView(panel, Ui.wide(this, 6));
    }

    private boolean nearBottom() {
        View child = scroll.getChildAt(0);
        return child == null || child.getBottom() - (scroll.getScrollY() + scroll.getHeight()) < Ui.dp(this, 96);
    }

    private void scrollToEnd() {
        scroll.post(new Runnable() { @Override public void run() {
            View child = scroll.getChildAt(0);
            if (child != null) scroll.scrollTo(0, child.getBottom());
            jumpButton.setVisibility(View.GONE);
        } });
    }

    private void renderTimeline() {
        boolean hold = holding(); // a tap that opened or folded a row just now: the row stays where the reader's finger was, whatever is at the bottom
        boolean stick = firstRender || !hold && nearBottom();
        List<AcpTimeline.Item> items = timeline.items;
        int from = Math.max(0, items.size() - visible);
        earlierButton.setVisibility((timeline.hasEarlier && timeline.canPrepend()) || from > 0 ? View.VISIBLE : View.GONE);
        AcpTimeline.Item last = null; // the newest item that is not a prompt waiting for its turn: that is the one the agent is writing
        for (int i = items.size() - 1; i >= 0 && last == null; i--) {
            AcpTimeline.Item candidate = items.get(i);
            if (!(candidate instanceof AcpTimeline.Text && ((AcpTimeline.Text) candidate).queued)) last = candidate;
        }
        boolean changed = shownStructure != timeline.structure || shownFrom != from, relink = changed; // relink: the list's children must change too
        for (int i = from; i < items.size(); i++) {
            AcpTimeline.Item item = items.get(i);
            boolean live = item == last && timeline.turnActive;
            boolean resolved = item instanceof AcpTimeline.Request && ((AcpTimeline.Request) item).resolution != null;
            long stamp = item.version * 16L + (live ? 4 : 0) + (expanded.contains(item.id) ? 2 : 0) + (resolved ? 1 : 0) + (full.contains(item.id) ? 8 : 0);
            Long shown = itemStamps.get(item.id);
            if (shown != null && shown == stamp) continue;
            View before = itemViews.get(item.id);
            View fresh = viewFor(item, live, before);
            if (fresh == null) itemViews.remove(item.id); else itemViews.put(item.id, fresh);
            itemStamps.put(item.id, stamp);
            changed = true;
            if (fresh != before) relink = true; // an answer being written is updated in its own view: the list itself stays as it is
        }
        shownStructure = timeline.structure;
        shownFrom = from;
        if (itemViews.size() > items.size() - from) { // items the timeline dropped (retention) or the window left: their views and marks go
            Set<Long> shownIds = new HashSet<>();
            for (int i = from; i < items.size(); i++) shownIds.add(items.get(i).id);
            itemViews.keySet().retainAll(shownIds);
            itemStamps.keySet().retainAll(shownIds);
            expanded.retainAll(shownIds);
        }
        if (!changed) return;
        if (relink) syncTimeline(from, items);
        if (stick) { scrollToEnd(); firstRender = false; }
        else if (!hold) jumpButton.setVisibility(View.VISIBLE);
    }

    /**
     * Makes the list's children the views of {@code items} from {@code from}, in order, touching only what differs: the children that already match at
     * the start and at the end stay attached, and only the ones between are removed and added. Taking every child off and putting it back on each change
     * cost up to 33 ms with 600 items on an emulator (12 December 2026), and a new item or a new answer changes only the end.
     */
    private void syncTimeline(int from, List<AcpTimeline.Item> items) {
        List<View> wanted = new ArrayList<>();
        List<AcpTimeline.Item> owners = new ArrayList<>();
        for (int i = from; i < items.size(); i++) {
            View view = itemViews.get(items.get(i).id);
            if (view == null) continue;
            wanted.add(view);
            owners.add(items.get(i));
        }
        int count = timelineBox.getChildCount(), head = 0, tail = 0;
        while (head < count && head < wanted.size() && timelineBox.getChildAt(head) == wanted.get(head)) head++;
        while (tail < count - head && tail < wanted.size() - head && timelineBox.getChildAt(count - 1 - tail) == wanted.get(wanted.size() - 1 - tail)) tail++;
        if (count - head - tail > 0) timelineBox.removeViews(head, count - head - tail);
        for (int i = head; i < wanted.size() - tail; i++) {
            View view = wanted.get(i);
            if (view.getParent() instanceof ViewGroup) ((ViewGroup) view.getParent()).removeView(view); // still a child further on: it moved
            timelineBox.addView(view, i, margin(owners.get(i)));
        }
    }

    private LinearLayout.LayoutParams margin(AcpTimeline.Item item) {
        boolean close = item instanceof AcpTimeline.Tool || item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).kind == AcpTimeline.THOUGHT || item instanceof AcpTimeline.Request; // a resolved request is a folded line in the log;  the work log is a tight list, as T3 Code's (R4-17)
        return Ui.wide(this, close ? 4 : 12);
    }

    private View viewFor(AcpTimeline.Item item, boolean live, View previous) {
        if (item instanceof AcpTimeline.Text) {
            AcpTimeline.Text text = (AcpTimeline.Text) item;
            if (text.kind == AcpTimeline.USER) return AcpViews.userMessage(this, text, text.from.isEmpty() || text.from.equals(clientId), this, text.queued ? timeline.queuedPrompts().indexOf(text) + 1 : 0);
            if (text.kind == AcpTimeline.THOUGHT) return AcpViews.thought(this, text, this, expanded.contains(text.id), live);
            return AcpViews.agentMessage(this, text, this, AcpValues.str(snapshot, "work_dir"), previous);
        }
        if (item instanceof AcpTimeline.Tool) return AcpViews.tool(this, (AcpTimeline.Tool) item, this, expanded.contains(item.id), full.contains(item.id));
        if (item instanceof AcpTimeline.Plan) return AcpViews.plan(this, (AcpTimeline.Plan) item);
        if (item instanceof AcpTimeline.Compaction) return AcpViews.compaction(this, (AcpTimeline.Compaction) item, this, expanded.contains(item.id));
        if (item instanceof AcpTimeline.Note) {
            AcpTimeline.Note note = (AcpTimeline.Note) item;
            if (note.type.equals("notice")) return AcpViews.notice(this, note.reason, note.text, note.detail);
            String words = AcpWording.note(note.type, note.text, note.reason, device());
            if (words != null && note.type.equals("turn_error")) return AcpViews.errorNote(this, words, note.text);
            return words == null ? null : AcpViews.note(this, words, Ui.MUTED);
        }
        if (item instanceof AcpTimeline.Request) {
            AcpTimeline.Request request = (AcpTimeline.Request) item;
            if (request.resolution == null) return null; // a waiting request is a card above the box, not a line in the list
            AcpPermission permission = request.isPermission() ? AcpPermission.of(request.params, tool(AcpValues.str(AcpValues.map(request.params, "toolCall"), "toolCallId"))) : null;
            AcpElicit elicit = request.isElicitation() ? AcpElicit.parse(request.params) : null;
            return AcpViews.requestRecord(this, request, permission, elicit, clientId, this, expanded.contains(item.id));
        }
        return null;
    }

    private AcpTimeline.Tool tool(String toolCallId) {
        if (toolCallId.isEmpty()) return null;
        for (int i = timeline.items.size() - 1; i >= 0; i--) {
            AcpTimeline.Item item = timeline.items.get(i);
            if (item instanceof AcpTimeline.Tool && ((AcpTimeline.Tool) item).toolCallId.equals(toolCallId)) return (AcpTimeline.Tool) item;
        }
        return null;
    }

    /** The waiting requests, as cards above the box. Rebuilt only when what they show changes, so typing in a form is never lost. */
    private void renderPending() {
        List<AcpTimeline.Request> waiting = handedOff() ? new ArrayList<AcpTimeline.Request>() : timeline.pending(); // a question asked in the Claude app is answered there (docs/ACP.md 6.10)
        StringBuilder keyBuilder = new StringBuilder();
        for (AcpTimeline.Request request : waiting) keyBuilder.append(request.cardKey()).append(answering.contains(request.requestId) ? "!" : "").append(cardMessages.get(request.requestId)).append(';');
        String now = keyBuilder.toString();
        if (now.equals(pendingKey)) return;
        for (Map.Entry<String, AcpViews.FormReader> entry : readers.entrySet()) drafts.put(entry.getKey(), entry.getValue().read());
        readers.clear();
        pendingKey = now;
        pendingBox.removeAllViews();
        for (AcpTimeline.Request request : waiting) {
            boolean busy = answering.contains(request.requestId);
            String message = cardMessages.get(request.requestId);
            View card;
            if (request.isPermission()) {
                AcpPermission permission = AcpPermission.of(request.params, tool(AcpValues.str(AcpValues.map(request.params, "toolCall"), "toolCallId")));
                card = AcpViews.permissionCard(this, request, permission, this, busy, message);
            } else if (request.isElicitation()) {
                AcpElicit elicit = AcpElicit.parse(request.params);
                AcpViews.FormReader reader = new AcpViews.FormReader();
                card = AcpViews.elicitationCard(this, request, elicit, this, busy, message, drafts.get(request.requestId), reader);
                readers.put(request.requestId, reader);
            } else {
                continue;
            }
            card.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            pendingBox.addView(card, Ui.wide(this, 6));
        }
        if (pendingBox.getChildCount() > 0) {
            final ScrollView holder = scroll;
            holder.post(new Runnable() { @Override public void run() { if (nearBottom()) scrollToEnd(); } });
        }
    }

    private void renderComposer() {
        boolean busy = "running".equals(state) || "requires_action".equals(state);
        boolean queueing = snapshot.containsKey("send_next"); // the host holds a prompt sent while a turn runs; an older host refuses it
        boolean live = connection == null || connection.phase == AcpFollower.Phase.LIVE || connection.phase == AcpFollower.Phase.RECONNECTING;
        boolean ready = !state.isEmpty() && (!busy || queueing) && live;
        if (connection != null && (connection.phase == AcpFollower.Phase.GONE || connection.phase == AcpFollower.Phase.UNPAIRED)) ready = false;
        boolean watching = handedOff(); // the Claude app has the turn: one writer at a time (docs/ACP.md 6.10); Stop stays
        if (watching) ready = false;
        composer.setEnabled(ready);
        composer.setHint(watching ? AcpWording.CONTINUE_WATCHING_HINT : busy ? (queueing ? AcpWording.COMPOSER_NEXT_HINT : AcpWording.COMPOSER_BUSY_HINT) : AcpWording.COMPOSER_HINT);
        sendButton.setText(busy && queueing ? AcpWording.SEND_NEXT : AcpWording.SEND);
        sendButton.setVisibility(watching || (busy && !queueing) ? View.GONE : View.VISIBLE);
        sendButton.setEnabled(ready && !sending && saves.pending() == 0);
        boolean showHelp = busy && queueing && !watching;
        boolean steerable = showHelp && AcpValues.bool(AcpValues.map(snapshot, "acp"), "steering", false);
        steerButton.setVisibility(steerable ? View.VISIBLE : View.GONE);
        steerButton.setEnabled(ready && !sending && saves.pending() == 0);
        composerHelp.setText(steerable ? AcpWording.STEER_HELP : AcpWording.NEXT_HELP);
        composerHelp.setVisibility(showHelp ? View.VISIBLE : View.GONE);
        steerRow.setVisibility(showHelp ? View.VISIBLE : View.GONE);
        stopButton.setVisibility(busy || "starting".equals(state) || "queued".equals(state) ? View.VISIBLE : View.GONE);
        plusButton.setText(attachTrayOpen ? AcpWording.ATTACH_CLOSE : AcpWording.ATTACH_PLUS);
        plusButton.setEnabled(!state.isEmpty() && !watching);
        plusButton.setAlpha(state.isEmpty() || watching ? 0.5f : 1f);
        if (state.isEmpty() || watching) attachTrayOpen = false;
        attachTray.setVisibility(attachTrayOpen && !state.isEmpty() ? View.VISIBLE : View.GONE);
        renderPhotoChip(ready);
        docButton.setVisibility(state.isEmpty() ? View.GONE : View.VISIBLE);
        dim(docButton, ready);
        sessionFilesButton.setVisibility(!state.isEmpty() && !AcpValues.map(snapshot, "last_turn").isEmpty() ? View.VISIBLE : View.GONE);
        dim(sessionFilesButton, ready);
        commandButton.setVisibility(pickable().isEmpty() ? View.GONE : View.VISIBLE);
        dim(commandButton, ready);
        boolean blank = blankNow();
        if (blank && !busy) composer.setHint(AcpWording.NEW_TASK_HINT);
        else if ("parked".equals(state) && !busy && !watching) composer.setHint(AcpWording.restingHint(headerModelName()));
        if (!busy && !commandHint.isEmpty()) composer.setHint(commandHint);
        composer.setMinLines(blank ? 2 : 1);
        padLine.setVisibility(blank && records.pad(key) != null ? View.VISIBLE : View.GONE);
        if (fresh && ready && !keyboardShown) { // New task: the keyboard is up as soon as the box can take the words
            keyboardShown = true;
            composer.requestFocus();
            composer.post(new Runnable() { @Override public void run() {
                android.view.inputmethod.InputMethodManager imm = (android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
                if (imm != null && !destroyed) imm.showSoftInput(composer, android.view.inputmethod.InputMethodManager.SHOW_IMPLICIT);
            } });
        }
        renderAttachments();
        composerNote.setText(watching ? AcpWording.CONTINUE_WATCHING : composerProblem);
        composerNote.setTextColor(watching ? Ui.MUTED : Ui.BAD); // a fact about who has the turn, not a failure
        composerNote.setVisibility(composerProblem.isEmpty() && !watching ? View.GONE : View.VISIBLE);
    }

    /**
     * The Add photo chip says what is true (R4-12; the owner): it adds a photo, or it
     * says "No photos" because the agent itself said it takes none (ACP {@code promptCapabilities.image}), and a tap says it in a sentence. It follows the
     * capability and never an agent's name: an agent that gains image support gets a working chip with no change here. Before the agent has said, nothing is claimed.
     */
    private void renderPhotoChip(boolean ready) {
        AcpPhotos.State photos = AcpPhotos.of(snapshot);
        photoButton.setVisibility(state.isEmpty() ? View.GONE : View.VISIBLE);
        if (photos == AcpPhotos.State.NO) {
            AcpViews.setChip(photoButton, AcpWording.PHOTO_NO, AcpWording.photoUnsupportedDescription(harnessName()));
            photoButton.setEnabled(true); // a tap answers in words, so it is never a dead button
            photoButton.setAlpha(0.7f);
        } else {
            AcpViews.setChip(photoButton, AcpWording.PHOTO, AcpWording.ATTACH_PHOTO);
            dim(photoButton, ready);
        }
    }

    // --- Mistral Vibe & Continue in the Claude app (now triggered from Superpowers bottom sheet) -----------------------------------

    private AcpThinking levels;

    /** True while Vibe is in a mode with no question at all, from the mode the adapter reports, else from what this phone remembers for this device. */
    private boolean vibeWithoutAsking() {
        List<AcpModes.Choice> modes = AcpModes.modes(timeline.availableModes);
        if (timeline.currentModeId != null && !timeline.currentModeId.isEmpty()) return AcpVibeMode.isWide(timeline.currentModeId, modes);
        return AcpVibePrefs.withoutAsking(this);
    }

    /** Puts Vibe in the permission the tapped tile named ({@code toWide}), never "the other one" of the moment of the tap: a tile that was already stale does what it said or nothing. */
    private void setVibeWide(final boolean toWide) {
        if (vibeWithoutAsking() == toWide) return; // already there: nothing to send, no new default to remember
        List<AcpModes.Choice> modes = AcpModes.modes(timeline.availableModes);
        String target = toWide ? AcpVibeMode.WIDE : AcpVibeMode.ASK;
        AcpModes.Choice chosen = null;
        for (AcpModes.Choice mode : modes) if (mode.value.equals(target)) chosen = mode;
        if (chosen == null) {
            if (!modes.isEmpty()) return; // the agent lists no such mode
            chosen = new AcpModes.Choice(target, target, "", "");
        }
        final android.content.Context app = getApplicationContext(); // the save may end after this screen has
        final String pin = devicePin(); // the device this tap is for: the default is remembered under it, whichever device is paired when the save ends
        applyMode(chosen, new Runnable() { @Override public void run() { AcpVibePrefs.remember(app, pin, toWide); } }); // remember D71 next-task default only once accepted
    }

    /**
     * True when the broker still holds a mode the agent did not confirm (snapshot {@code parked_mode}) that is not the one shown: a change asked for while the task
     * rested was refused by the revived agent, so the shown mode is the confirmed one, but no message goes out until the pending one is replaced or confirmed.
     */
    private boolean pendingModeDiffers() {
        String pending = AcpValues.str(snapshot, "parked_mode");
        return !pending.isEmpty() && timeline.currentModeId != null && !timeline.currentModeId.isEmpty() && !pending.equals(timeline.currentModeId);
    }

    /** The Permissions tile after a refused change: says the shown mode again, which replaces the pending one and lets messages go out, without granting anything broader. */
    private void keepVibeMode() {
        if (!pendingModeDiffers()) return; // already confirmed or replaced: nothing to say again
        final String shown = timeline.currentModeId;
        List<AcpModes.Choice> modes = AcpModes.modes(timeline.availableModes);
        AcpModes.Choice chosen = null;
        for (AcpModes.Choice mode : modes) if (mode.value.equals(shown)) chosen = mode;
        if (chosen == null) {
            if (!modes.isEmpty()) return; // the agent lists no such mode
            chosen = new AcpModes.Choice(shown, shown, "", "");
        }
        final boolean remembered = AcpVibeMode.WIDE.equals(shown) || AcpVibeMode.ASK.equals(shown); // only the two the tile offers are a default for new tasks
        final android.content.Context app = getApplicationContext();
        final String pin = devicePin();
        applyMode(chosen, remembered ? new Runnable() { @Override public void run() { AcpVibePrefs.remember(app, pin, AcpVibeMode.WIDE.equals(shown)); } } : null);
    }

    private Map<String, Object> remote() { return AcpValues.map(snapshot, "remote_control"); }

    /** True while the Claude app has the turn the host runs for this task (the snapshot's writer): the box is closed and the host refuses a message (409 handed_off). */
    private boolean handedOff() { return "claude".equals(AcpValues.str(remote(), "writer")); }

    private void retryContinue() { sendContinue(true); }

    /** True for the states the Claude app tile offers to turn off: the task is connected or trying to be (not "off", not "turning_off"). */
    private static boolean continueIsOn(String state) {
        return "connected".equals(state) || "connecting".equals(state) || "waiting".equals(state) || "not_connected".equals(state) || "unavailable".equals(state);
    }

    /** The tile's toggle, in the direction it showed when tapped: turning on is explained first, once, as in New task; a task already in that state is left alone. */
    private void changeContinue(final boolean turnOn) {
        if (continueIsOn(AcpValues.str(remote(), "state")) == turnOn) return;
        if (turnOn && !AcpContinuePrefs.explained(this)) {
            new AlertDialog.Builder(this).setTitle(AcpWording.CONTINUE_TITLE).setMessage(AcpWording.continueExplain(AcpApp.deviceName(this)))
                .setPositiveButton(AcpWording.CONTINUE_KEEP_ON, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) { AcpContinuePrefs.markExplained(AcpSessionActivity.this); sendContinue(true); }
                })
                .setNegativeButton(AcpWording.CONTINUE_TURN_OFF, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) { AcpContinuePrefs.markExplained(AcpSessionActivity.this); AcpContinuePrefs.remember(AcpSessionActivity.this, false); sendContinue(false); }
                }).show();
            return;
        }
        sendContinue(turnOn);
    }

    private void sendContinue(final boolean on) {
        AcpContinuePrefs.remember(this, on); // the next Claude task on this device starts the way the user last chose
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            try {
                acp.continueNative(id, on, PhoneLink.SYSTEM);
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (IOException failed) {
                problem = AcpWording.CONTINUE_SETTING_FAILED;
            }
            final String shown = problem;
            main.post(new Runnable() { @Override public void run() {
                if (shown != null) { composerProblem = shown; renderComposer(); }
                refreshSnapshot();
            } });
        } });
    }

    private void chooseLevel(String value) {
        AcpThinking now = levels;
        if (now == null) return;
        applyOption(now.optionId, value);
    }

    // --- the end of a turn (R4-17) ---------------------------------------------------------------------------------------------------------------

    /** True when the newest line of the conversation is a failed turn's error (nothing was said or done after it). */
    private boolean lastTurnFailed() {
        if (timeline.turnActive || timeline.items.isEmpty()) return false;
        AcpTimeline.Item last = timeline.items.get(timeline.items.size() - 1);
        return last instanceof AcpTimeline.Note && "turn_error".equals(((AcpTimeline.Note) last).type);
    }

    /** "Finished · 12 s" while the conversation rests after a turn that ended normally or was stopped; null while a turn runs or waits, or when there was none, or when the Claude app wrote after it. */
    private String footerText() {
        Map<String, Object> last = AcpValues.map(snapshot, "last_turn");
        if (last.isEmpty() || timeline.items.isEmpty() || timeline.turnActive || !("idle".equals(state) || "parked".equals(state)) || !timeline.pending().isEmpty() || timeline.appWroteAfter(AcpValues.dbl(last, "ended", -1))) return null;
        return AcpWording.turnFooter(AcpValues.str(last, "stop_reason"), AcpValues.dbl(last, "seconds", -1));
    }

    /**
     * What closes a turn: a hairline, "Finished · 12 s" (the turn's token counts are in Options, not here), then clear space before the bar below. The owner thought a complete output was
     * cut off because the message simply ran into the buttons (R4-16, R4-17); now the end is a line of its own.
     */
    private void renderFooter() {
        String text = footerText();
        String shown = (text == null ? "" : text) + "|" + (timeline.items.isEmpty() ? 0 : 1) + "|" + changedTurn + "|" + (changedFiles == null ? 0 : changedFiles.shown.size());
        if (shown.equals(footerKey)) return;
        boolean stick = nearBottom() && !holding();
        footerKey = shown;
        footerBox.removeAllViews();
        if (!timeline.items.isEmpty()) {
            if (text != null) {
                View rule = new View(this);
                rule.setBackgroundColor(Ui.DECORATIVE_BORDER);
                rule.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                footerBox.addView(rule, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(this, 1)));
                boolean finished = "end_turn".equals(AcpValues.str(AcpValues.map(snapshot, "last_turn"), "stop_reason"));
                TextView line = Ui.text(this, (finished ? "\u2713 " : "") + text, 14, finished ? Ui.GOOD : Ui.MUTED, true);
                line.setContentDescription(text);
                footerBox.addView(line, Ui.wide(this, 8));
                if (finished) changedLine();
            }
            footerBox.addView(new View(this), new LinearLayout.LayoutParams(1, Ui.dp(this, 28))); // clear space after the last message
        }
        if (stick) scrollToEnd();
    }

    /** Under "✓ Finished": the openable files the agent changed in that turn, fetched once per turn from the host's list route (a host without it shows nothing). */
    private void changedLine() {
        Map<String, Object> last = AcpValues.map(snapshot, "last_turn");
        final double started = AcpValues.dbl(last, "started", -1);
        final String turnKey = AcpValues.str(last, "seq") + "@" + started;
        if (started < 0) return;
        if (!turnKey.equals(changedTurn)) {
            changedTurn = turnKey;
            changedFiles = null;
            worker.submit(new Runnable() { @Override public void run() {
                AcpPointed.Changed found = null;
                try {
                    AcpFolders.Listing listing = AcpFolders.Listing.parse(AcpApp.link(AcpSessionActivity.this, backend).listFiles(id, started, false));
                    found = AcpPointed.changed(listing, null, AcpPointed.CHANGED_LINE);
                } catch (IOException | RuntimeException none) {
                    found = null; // Linux mode, an older host or no connection: no line, "Files from the session" stays
                }
                final AcpPointed.Changed result = found;
                main.post(new Runnable() { @Override public void run() {
                    if (isDestroyed() || !turnKey.equals(changedTurn)) return;
                    changedFiles = result;
                    renderFooter();
                } });
            } });
            return;
        }
        if (changedFiles == null) return;
        View line = AcpChangedLine.line(this, changedFiles, new AcpChangedLine.Listener() {
            @Override public void open(AcpFolders.Item item) {
                records.acted(key, System.currentTimeMillis());
                AcpOpen.open(AcpSessionActivity.this, backend, id, item.path, item.size, item.secret);
            }

            @Override public void more() { openFiles(); }
        });
        if (line != null) footerBox.addView(line, Ui.wide(this, 8));
    }

    private boolean keyboardShown;
    private long holdUntil;

    /** True for a second after a tap that opened or folded a row: neither the timeline nor the footer then follows the bottom. */
    private boolean holding() { return System.currentTimeMillis() < holdUntil; }

    /** A tap target that is not a Button (an icon with a label) shows it cannot be used now: pale, and no clicks. */
    private static void dim(View view, boolean enabled) {
        view.setEnabled(enabled);
        view.setAlpha(enabled ? 1f : 0.5f);
    }

    private LinearLayout.LayoutParams toolParams() {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.rightMargin = Ui.dp(this, 8);
        return params;
    }

    // --- the user acts ----------------------------------------------------------------------------------------------------------------------

    private void send() {
        final String text = composer.getText().toString().trim();
        if ((text.isEmpty() && attachments.isEmpty() && docs.isEmpty()) || sending || saves.pending() > 0) return; // a saved model or effort is acknowledged before the message goes
        final List<Attachment> sent = new ArrayList<>(attachments);
        final List<Doc> sentDocs = new ArrayList<>(docs);
        long total = 0;
        for (Attachment each : sent) total += each.raw;
        for (Doc each : sentDocs) total += each.size;
        // The same message again keeps its JSON-RPC id, so a retry after a failure that may have landed is never a second message.
        String signature = text + "|" + sent.size() + "|" + sentDocs.size() + "|" + total;
        if (sendingId == null || !signature.equals(sendingText)) { sendingId = "p-" + AcpLink.token(14); sendingText = signature; }
        final List<Object> blocks = new ArrayList<>();
        for (Attachment each : sent) blocks.add(AcpValues.object("type", "image", "mimeType", each.mime, "data", each.data));
        final int textAt = blocks.size();
        if (!text.isEmpty()) blocks.add(AcpValues.object("type", "text", "text", text));
        final String rpcId = sendingId;
        final boolean embedded = AcpValues.bool(AcpValues.map(AcpValues.map(AcpValues.map(snapshot, "acp"), "agent_capabilities"), "promptCapabilities"), "embeddedContext", false);
        final String workDir = AcpValues.str(snapshot, "work_dir");
        // The preferences note goes with the first message that can carry it (an empty first message left it owed) and again after each context reset.
        final AcpRecords.Pad pad = records.pad(key);
        final boolean note = pad != null && noteFreeze.decide(rpcId, pad.owed); // decided with the message's id: a retry sends the same frame
        sending = true;
        composerProblem = "";
        renderComposer();
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            boolean takeover = false;
            try {
                List<Object> docBlocks = documentBlocks(sentDocs, embedded, workDir);
                blocks.addAll(textAt, docBlocks);
                if (!sentDocs.isEmpty()) {
                    List<String> names = new ArrayList<>();
                    for (Doc doc : sentDocs) names.add(doc.stored != null ? doc.stored.name : doc.name);
                    blocks.add(AcpDocs.hint(names)); // after the user's words, so a leading directive or command stays first
                }
                if (note) blocks.add(Preferences.noteBlock(pad.text)); // a block of its own, after the user's words and the files line
                acp.prompt(id, rpcId, blocks, PhoneLink.SYSTEM, bodyLimit); // refused before sending if the assembled body is over the limit: the pickers' budgets do not add up
                if (note) records.padSent(key);
                records.clearBlank(key); // a message is in: this is no longer an empty conversation
                records.acted(key, System.currentTimeMillis());
            } catch (AcpLink.NotController other) {
                takeover = true;
            } catch (UploadFailed failed) {
                problem = failed.problem;
                sendingId = null; // the prompt was never sent: a new try is a new message
            } catch (AcpLink.TooBig tooBig) {
                problem = AcpWording.promptTooBig(tooBig.bytes, tooBig.limit, device());
                sendingId = null; // the prompt was never sent: a new try is a new message
            } catch (AcpLink.Failure refused) {
                problem = AcpWording.sendRefused(refused.code, refused.getMessage());
            } catch (PhoneLink.NotPairedException unpaired) {
                problem = Wording.UNPAIRED;
            } catch (IOException noAnswer) {
                problem = AcpWording.SEND_FAILED;
            }
            final String shown = problem;
            final boolean askTakeover = takeover;
            main.post(new Runnable() { @Override public void run() {
                sending = false;
                if (askTakeover) {
                    afterTakeover = new Runnable() { @Override public void run() { send(); } };
                    composerProblem = AcpWording.SEND_NEEDS_TAKEOVER;
                    refreshSnapshot();
                } else if (shown != null) {
                    composerProblem = shown;
                } else {
                    if (AcpValues.draftAfterSend(composer.getText().toString(), text).isEmpty()) composer.setText(""); // an edit made while it was sending stays
                    attachments.removeAll(sent);
                    docs.removeAll(sentDocs);
                    commandHint = "";
                    noteFreeze.done(rpcId);
                    sendingId = null; sendingText = null;
                    firstRender = true;
                }
                renderComposer();
            } });
        } });
    }

    /** Sends the text into the running turn ({@code _session/steering}): only on a tap on "Steer now", never as the meaning of Send. */
    private void steer() {
        final String text = composer.getText().toString().trim();
        if (text.isEmpty() || sending || saves.pending() > 0) return;
        if (!attachments.isEmpty() || !docs.isEmpty()) { composerProblem = AcpWording.STEER_TEXT_ONLY; renderComposer(); return; }
        if (steerId == null || !text.equals(steerText)) { steerId = "s-" + AcpLink.token(14); steerText = text; }
        final String rpcId = steerId;
        steering.register(rpcId, text); // before it is sent: the adapter's answer can reach the follower before the POST returns
        sending = true;
        composerProblem = "";
        renderComposer();
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            boolean takeover = false;
            boolean refusedSteer = false;
            try {
                acp.steer(id, rpcId, AcpLink.textBlocks(text), PhoneLink.SYSTEM);
                records.acted(key, System.currentTimeMillis());
            } catch (AcpLink.NotController other) {
                takeover = true;
                refusedSteer = true;
            } catch (AcpLink.Failure refused) {
                problem = AcpWording.steerRefused(refused.code, refused.getMessage(), device());
                refusedSteer = true;
            } catch (PhoneLink.NotPairedException unpaired) {
                problem = Wording.UNPAIRED;
                refusedSteer = true;
            } catch (IOException noAnswer) {
                problem = AcpWording.SEND_FAILED; // it may have arrived: the entry stays, and the same text sent again keeps the same id
            }
            final String shown = problem;
            final boolean askTakeover = takeover, notDelivered = refusedSteer;
            main.post(new Runnable() { @Override public void run() {
                sending = false;
                if (notDelivered) steering.refused(rpcId);
                if (askTakeover) {
                    composerProblem = AcpWording.SEND_NEEDS_TAKEOVER;
                    refreshSnapshot();
                } else if (shown != null) {
                    composerProblem = shown;
                } else {
                    if (AcpValues.draftAfterSend(composer.getText().toString(), text).isEmpty()) composer.setText("");
                    steerId = null; steerText = null;
                    firstRender = true;
                    resendLateSteers(); // the answer may already have been applied
                }
                renderComposer();
            } });
        } });
    }

    @Override public void dequeue(final String rpcId) {
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            try {
                acp.dequeue(id, rpcId, PhoneLink.SYSTEM);
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (IOException failed) {
                problem = AcpWording.SETTING_FAILED;
            }
            final String shown = problem;
            main.post(new Runnable() { @Override public void run() {
                if (shown != null) { composerProblem = shown; renderComposer(); }
                refreshSnapshot(); // the host's own list says whether it was still waiting
            } });
        } });
    }

    @Override public void reuse(String text) {
        composer.setText(text);
        composer.setSelection(composer.getText().length());
        composer.requestFocus();
        renderComposer();
    }

    /** A steering message the adapter could not take into the turn (it had just ended) goes on as a normal message, once, with a fixed id (see {@link AcpSteering}). */
    private void resendLateSteers() {
        for (final AcpSteering.Late late : steering.reconcile(timeline)) {
            final AcpRecords.Pad pad = records.pad(key); // this message becomes the next prompt: it carries the note if one is owed
            final boolean note = pad != null && noteFreeze.decide(late.promptId, pad.owed);
            worker.submit(new Runnable() { @Override public void run() {
                boolean landed = false;
                try {
                    List<Object> blocks = AcpLink.textBlocks(late.text);
                    if (note) blocks.add(Preferences.noteBlock(pad.text));
                    acp.prompt(id, late.promptId, blocks, PhoneLink.SYSTEM);
                    if (note) records.padSent(key);
                    landed = true;
                } catch (IOException failed) { /* the message says it was not sent; it may have arrived */ }
                final boolean ok = landed;
                main.post(new Runnable() { @Override public void run() {
                    if (ok) { steering.sent(late.steerId); noteFreeze.done(late.promptId); } else steering.failed(late.steerId);
                    steering.reconcile(timeline);
                    scheduleRender();
                } });
            } });
        }
        scheduleRender();
    }

    // No call attaches on its own: the host admits a call when nobody controls the session or this phone does, and answers not_controller
    // otherwise, which every caller turns into the explicit "Take over" choice. A cached controller is never the basis of an attach.

    private void takeOver(final Runnable then) {
        if (then != null) afterTakeover = then;
        final int ticket = timeline.snapshotTicket(); // read on the main thread, as for refreshSnapshot: a reset after this makes the reply belong to a view that is gone
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            try {
                final Map<String, Object> fresh = acp.attach(id, AcpApp.phoneName());
                main.post(new Runnable() { @Override public void run() {
                    admitSnapshot(ticket, fresh); // the attach itself succeeded; what it says about the session counts only if it is not older than what the screen knows
                    composerProblem = "";
                    renderAll();
                    Runnable next = afterTakeover;
                    afterTakeover = null;
                    if (next != null) next.run();
                } });
                return;
            } catch (IOException failed) {
                problem = AcpWording.TAKE_OVER_FAILED;
            }
            final String shown = problem;
            main.post(new Runnable() { @Override public void run() { composerProblem = shown; renderComposer(); } });
        } });
    }

    private void stop() {
        int waiting = Math.max(timeline.queuedPrompts().size(), AcpValues.list(snapshot, "send_next").size()); // what the screen shows, or what the host says it holds
        if (waiting == 0) { doStop(); return; }
        // Stop ends the running turn and the host drops what waits behind it (docs/ACP.md 6.4): the user is told before it happens. It does not close the session.
        new AlertDialog.Builder(this).setTitle(AcpWording.STOP_TITLE).setMessage(AcpWording.stopWithQueue(waiting))
            .setPositiveButton(AcpWording.STOP_AND_DROP, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { doStop(); } })
            .setNegativeButton(AcpWording.KEEP_GOING, null).show();
    }

    private void doStop() {
        stopButton.setEnabled(false);
        final long turnMark = timeline.turnMark();
        final AcpLink.Fence sameTurn = new AcpLink.Fence() { @Override public boolean holds() { return timeline.sameTurn(turnMark); } };
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            try {
                acp.cancel(id, PhoneLink.SYSTEM, sameTurn);
                records.acted(key, System.currentTimeMillis());
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (IOException failed) {
                problem = AcpWording.STOP_FAILED;
            }
            final String shown = problem;
            main.post(new Runnable() { @Override public void run() {
                stopButton.setEnabled(true);
                if (shown != null) { composerProblem = shown; renderComposer(); refreshSnapshot(); }
            } });
        } });
    }

    @Override public void choose(final String requestId, final String optionId) {
        final AcpTimeline.Request request = timeline.request(requestId);
        if (request == null) return;
        answer(requestId, AcpLink.selectedOutcome(optionId), optionId); // the id, as the host records it: the folded line maps it to its words at once, not after the next sync
    }

    @Override public void answerForm(String requestId, String action, AcpElicit elicit, Map<String, String> input) {
        Map<String, Object> content = null;
        if ("accept".equals(action)) {
            try {
                content = elicit.content(input);
            } catch (AcpElicit.Invalid invalid) {
                String fieldTitle = invalid.field;
                for (AcpElicit.Field field : elicit.fields) if (field.name.equals(invalid.field)) fieldTitle = field.title;
                drafts.put(requestId, input);
                cardMessages.put(requestId, AcpWording.invalidField(fieldTitle, invalid.rule));
                pendingKey = null;
                renderPending();
                return;
            }
        }
        drafts.put(requestId, input);
        answer(requestId, AcpElicit.answer(action, content), action);
    }

    /**
     * The user tapped "Open link": only an https address with a host goes to the system browser (as PhoneActivity.launch does), as a browsable
     * view and never inside the app. The "accept" answer, which says the user opened it, is sent only once the browser has started; with no
     * app to open it a plain note is shown and the request stays pending.
     */
    @Override public void openLink(String requestId, AcpElicit elicit) {
        if (!elicit.supported || !elicit.link || answering.contains(requestId)) return;
        Uri uri = Uri.parse(elicit.url);
        if (!"https".equals(uri.getScheme()) || uri.getHost() == null) return;
        if (!AcpBrowser.view(this, uri)) { // none: the request stays pending
            cardMessages.put(requestId, AcpWording.LINK_NO_BROWSER);
            pendingKey = null;
            renderPending();
            return;
        }
        answer(requestId, AcpElicit.answer("accept", null), "accept");
    }

    private void answer(final String requestId, final Map<String, Object> result, final String outcome) {
        if (!answering.add(requestId)) return;
        cardMessages.remove(requestId);
        pendingKey = null;
        renderPending();
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            boolean takeover = false;
            boolean elsewhere = false;
            boolean confirmed = true;
            try {
                confirmed = AcpLink.answerConfirmed(acp.answer(id, requestId, result, PhoneLink.SYSTEM));
                records.acted(key, System.currentTimeMillis());
            } catch (AcpLink.NotController other) {
                takeover = true;
            } catch (AcpLink.Failure refused) {
                if ("already_answered".equals(refused.code)) elsewhere = true;
                else problem = AcpWording.answerRefused(refused.code, refused.getMessage());
            } catch (PhoneLink.NotPairedException unpaired) {
                problem = Wording.UNPAIRED;
            } catch (IOException noAnswer) {
                problem = AcpWording.ANSWER_FAILED;
            }
            final String shown = problem;
            final boolean askTakeover = takeover, answeredElsewhere = elsewhere, applied = confirmed;
            main.post(new Runnable() { @Override public void run() {
                answering.remove(requestId);
                if (askTakeover) {
                    cardMessages.put(requestId, AcpWording.SEND_NEEDS_TAKEOVER);
                    afterTakeover = new Runnable() { @Override public void run() { answer(requestId, result, outcome); } };
                    refreshSnapshot();
                } else if (answeredElsewhere) {
                    AcpTimeline.Request request = timeline.request(requestId);
                    if (request != null && request.resolution == null) { request.resolution = "gone"; request.by = "other"; request.version++; }
                    cardMessages.remove(requestId);
                    refreshSnapshot();
                } else if (shown != null) {
                    cardMessages.put(requestId, shown);
                } else if (!applied) {
                    // The device said only that the request is no longer open: it does not say that this answer was the one it took.
                    // The card says so, and the snapshot and the host's own events settle it (an answered request arrives as resolved).
                    cardMessages.put(requestId, AcpWording.answerUnconfirmed(device()));
                    refreshSnapshot();
                } else {
                    timeline.answeredHere(requestId, outcome, clientId);
                    cardMessages.remove(requestId);
                    drafts.remove(requestId);
                }
                pendingKey = null;
                scheduleRender();
            } });
        } });
    }

    @Override public void toggle(long itemId) {
        holdUntil = System.currentTimeMillis() + 1000;
        if (!expanded.remove(itemId)) expanded.add(itemId);
        AcpTimeline.Item found = null;
        for (AcpTimeline.Item item : timeline.items) if (item.id == itemId) found = item;
        if (found != null) found.version++;
        scheduleRender();
    }

    @Override public void toggleFull(long itemId) {
        holdUntil = System.currentTimeMillis() + 1000;
        if (!full.remove(itemId)) full.add(itemId);
        for (AcpTimeline.Item item : timeline.items) if (item.id == itemId) item.version++;
        scheduleRender();
    }

    /** A web address in an answer opens in the phone's browser (D62). */
    @Override public void openUrl(String url) {
        Uri uri = Uri.parse(url);
        if (!AcpLinks.web(url) || !AcpBrowser.view(this, uri)) {
            composerProblem = AcpWording.LINK_CANNOT_OPEN;
            renderComposer();
        }
    }

    @Override public void openFile(final String name) {
        records.acted(key, System.currentTimeMillis());
        if (AcpLink.APP.equals(backend) && AcpFileTypes.kind(name) != AcpFileTypes.TEXT) { // a picture, a PDF, Word...: the file route and the viewers; text stays in Files (Mention, Copy)
            AcpOpen.openLinked(this, backend, id, name, new Runnable() { @Override public void run() { showFiles(name); } });
            return;
        }
        showFiles(name);
    }

    /** The Files screen, which opens {@code name} at once: the host's list, or, for a host that has none, the tar list. */
    private void showFiles(String name) {
        startActivityForResult(new Intent(this, AcpFilesActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_ID, id).putExtra(AcpFilesActivity.EXTRA_OPEN, name), SHOW_FILES);
    }

    /** The pictures of the conversation, in order, as the viewer takes them; {@code start[0]} is where {@code wanted} is among them. */
    private List<AcpImageActivity.Item> conversationPictures(AcpTimeline.Image wanted, int[] start) {
        List<AcpImageActivity.Item> pictures = new ArrayList<>();
        int number = 0;
        start[0] = -1;
        for (AcpTimeline.Item item : timeline.items) {
            List<AcpTimeline.Image> found = new ArrayList<>();
            if (item instanceof AcpTimeline.Text) found.addAll(((AcpTimeline.Text) item).images);
            else if (item instanceof AcpTimeline.Tool && ((AcpTimeline.Tool) item).content != null) {
                for (AcpTimeline.Content content : ((AcpTimeline.Tool) item).content) if (content.image != null) found.add(content.image);
            }
            for (AcpTimeline.Image image : found) {
                number++;
                if (image.data.isEmpty() && !image.stored()) continue; // nothing to show
                if (image == wanted) start[0] = pictures.size();
                pictures.add(AcpImageActivity.Item.of(image, number));
            }
        }
        if (start[0] < 0) { start[0] = pictures.size(); pictures.add(AcpImageActivity.Item.of(wanted, number + 1)); }
        return pictures;
    }

    @Override public void openImage(AcpTimeline.Image image) {
        int[] start = new int[1];
        List<AcpImageActivity.Item> pictures = conversationPictures(image, start);
        AcpImageActivity.show(this, backend, id, pictures, start[0]);
    }

    @Override public void shareImage(AcpTimeline.Image image) {
        final AcpImageActivity.Item picture = AcpImageActivity.Item.of(image, 1);
        final Activity self = this;
        AcpOpen.background(new Runnable() { @Override public void run() {
            AcpOutputsCache.Copy made = null;
            try { made = AcpImageActivity.copyOf(self, backend, id, picture); } catch (IOException | RuntimeException failed) { made = null; }
            final AcpOutputsCache.Copy copy = made;
            AcpOpen.main(new Runnable() { @Override public void run() {
                if (isDestroyed()) return;
                if (copy != null) AcpOpen.share(self, copy);
                else android.widget.Toast.makeText(self, AcpWording.imageLoadFailed(AcpApp.deviceName(self)), android.widget.Toast.LENGTH_LONG).show();
            } });
        } });
    }

    @Override public void loadStoredPicture(AcpTimeline.Image image, final AcpViews.PictureLoaded done) {
        final AcpImageActivity.Item picture = AcpImageActivity.Item.of(image, 1);
        final Activity self = this;
        AcpOpen.backgroundMedia(new Runnable() { @Override public void run() {
            Bitmap thumb = null;
            boolean missing = false;
            try {
                AcpOutputsCache.Copy copy = AcpImageActivity.copyOf(self, backend, id, picture);
                BitmapFactory.Options bounds = new BitmapFactory.Options();
                bounds.inJustDecodeBounds = true;
                BitmapFactory.decodeFile(copy.file.getPath(), bounds);
                if (bounds.outWidth > 0 && bounds.outHeight > 0) {
                    BitmapFactory.Options options = new BitmapFactory.Options();
                    options.inSampleSize = AcpImages.sampleSize(bounds.outWidth, bounds.outHeight, AcpImages.THUMB_EDGE * 2);
                    thumb = BitmapFactory.decodeFile(copy.file.getPath(), options);
                }
            } catch (IOException failed) {
                thumb = null;
                missing = AcpMediaFetch.why(failed) == AcpMediaFetch.Why.GONE; // a host with no media route answers 404
            } catch (RuntimeException | OutOfMemoryError failed) {
                thumb = null;
            }
            final Bitmap shown = thumb;
            final boolean absent = missing;
            AcpOpen.main(new Runnable() { @Override public void run() { if (!isDestroyed()) done.loaded(shown, absent); } });
        } });
    }

    private void openFiles() {
        records.acted(key, System.currentTimeMillis());
        Intent intent = new Intent(this, AcpFilesActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_ID, id);
        Map<String, Object> last = AcpValues.map(snapshot, "last_turn");
        double started = AcpValues.dbl(last, "started", -1);
        if (started >= 0) intent.putExtra(AcpFilesActivity.EXTRA_SINCE, started);
        startActivityForResult(intent, SHOW_FILES);
    }

    private void loadEarlier() {
        if (timeline.items.size() > visible) { visible += MAX_SHOWN_ITEMS; scheduleRender(); return; } // older items are already here, only hidden
        final long before = timeline.earlierBefore;
        final int mine = generation;
        if (before <= 0 || !timeline.canPrepend()) return;
        earlierButton.setEnabled(false);
        worker.submit(new Runnable() { @Override public void run() {
            try {
                final AcpLink.Page page = acp.transcript(id, before, 0);
                main.post(new Runnable() { @Override public void run() {
                    earlierButton.setEnabled(true);
                    if (mine != generation) return;
                    long first = page.events.isEmpty() ? 0 : AcpValues.lng(page.events.get(0), "seq", 0);
                    timeline.prepend(page.events, page.more, first);
                    visible += page.events.size();
                    scheduleRender();
                } });
            } catch (IOException failed) {
                main.post(new Runnable() { @Override public void run() { earlierButton.setEnabled(true); composerProblem = AcpWording.EARLIER_FAILED; renderComposer(); } });
            }
        } });
    }

    // --- documents ---------------------------------------------------------------------------------------------------------------------

    /** A document could not be given to the host: {@code problem} says why in the app's words. */
    private static final class UploadFailed extends IOException {
        private static final long serialVersionUID = 1L;
        final String problem;

        UploadFailed(String problem) { super(problem); this.problem = problem; }
    }

    /**
     * The prompt blocks for the picked documents: those the host does not have yet are uploaded first (one request), then each is a
     * {@code resource_link}, or an embedded text {@code resource} when the adapter takes embedded context and the file is small text. A
     * mention (a file the host already has) is a link built from the work directory. Runs on the worker.
     */
    private List<Object> documentBlocks(List<Doc> picked, boolean embedded, String workDir) throws IOException {
        Map<String, byte[]> toUpload = new java.util.LinkedHashMap<>();
        List<Doc> uploading = new ArrayList<>();
        for (Doc doc : picked) {
            if (doc.data == null || doc.stored != null) continue;
            String name = doc.name;
            for (int n = 2; toUpload.containsKey(name); n++) name = n + "-" + doc.name; // two files of one name in one message
            toUpload.put(name, doc.data);
            uploading.add(doc);
        }
        if (!toUpload.isEmpty()) {
            List<AcpDocs.Stored> stored;
            try {
                stored = acp.upload(id, toUpload);
            } catch (AcpLink.NotController other) {
                throw other;
            } catch (AcpLink.Failure refused) {
                throw new UploadFailed(AcpWording.uploadRefused(refused.code, refused.getMessage(), device()));
            } catch (PhoneLink.NotPairedException unpaired) {
                throw new UploadFailed(Wording.UNPAIRED);
            } catch (IOException noAnswer) {
                throw new UploadFailed(AcpWording.uploadFailed(device()));
            }
            if (stored.size() != uploading.size()) throw new UploadFailed(AcpWording.uploadFailed(device()));
            for (int i = 0; i < stored.size(); i++) uploading.get(i).stored = stored.get(i);
        }
        List<Object> out = new ArrayList<>();
        for (Doc doc : picked) {
            if (doc.stored != null) {
                List<AcpDocs.Stored> one = new ArrayList<>();
                one.add(doc.stored);
                List<String> mimes = new ArrayList<>(), texts = new ArrayList<>();
                mimes.add(doc.mime);
                texts.add(doc.text);
                out.addAll(AcpDocs.blocks(one, mimes, texts, embedded));
            } else {
                Map<String, Object> link = AcpDocs.linkFor(workDir, doc.name, doc.size);
                if (link == null) throw new UploadFailed(AcpWording.mentionUnknown(device()));
                out.add(link);
            }
        }
        return out;
    }

    /**
     * The tracks of the bytes about to be attached, read from memory (a seekable source whatever the provider gave, and no copy on disk):
     * {@code Boolean.TRUE} sound and no picture, {@code FALSE} anything else it could read, null when it could not read them.
     */
    private static Boolean audioOnlyTracks(final byte[] data) {
        android.media.MediaMetadataRetriever retriever = new android.media.MediaMetadataRetriever();
        try {
            retriever.setDataSource(new android.media.MediaDataSource() {
                @Override public int readAt(long position, byte[] buffer, int offset, int size) {
                    if (position >= data.length) return -1;
                    int n = (int) Math.min(size, data.length - position);
                    System.arraycopy(data, (int) position, buffer, offset, n);
                    return n;
                }
                @Override public long getSize() { return data.length; }
                @Override public void close() { }
            });
            String hasAudio = retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO);
            String hasVideo = retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO);
            if (hasAudio == null && hasVideo == null) return null;
            return AcpDocs.audioOnly(hasAudio, hasVideo);
        } catch (RuntimeException unreadable) {
            return null;
        } finally {
            try { retriever.release(); } catch (IOException | RuntimeException ignored) { }
        }
    }

    private void pickDocument() {
        if (docs.size() >= AcpDocs.MAX_COUNT) { composerProblem = AcpWording.TOO_MANY_FILES; renderComposer(); return; }
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("*/*").addCategory(Intent.CATEGORY_OPENABLE); // the system's file picker: no storage permission
        intent.putExtra(Intent.EXTRA_MIME_TYPES, AcpDocs.PICKER_TYPES); // every kind but audio: a voice note is not taken yet (D76); the check below catches what still arrives
        try {
            startActivityForResult(intent, PICK_DOCUMENT);
        } catch (android.content.ActivityNotFoundException none) {
            composerProblem = AcpWording.FILE_FAILED;
            renderComposer();
        }
    }

    private void takeDocument(final Uri uri) {
        worker.submit(new Runnable() { @Override public void run() {
            Doc made = null;
            String problem = null;
            try {
                String shownName = null;
                try (android.database.Cursor cursor = getContentResolver().query(uri, new String[] {android.provider.OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                    if (cursor != null && cursor.moveToFirst()) shownName = cursor.getString(0);
                }
                String name = AcpDocs.safeName(shownName != null ? shownName : uri.getLastPathSegment());
                String mime = AcpDocs.mimeFor(getContentResolver().getType(uri), name);
                if (AcpDocs.isAudio(mime, name)) throw new UploadFailed(AcpWording.VOICE_NOT_YET);
                if (!limitKnown) loadLimit();
                long room = AcpDocs.budget(bodyLimit);
                long used = 0;
                for (Doc each : docs) used += each.size;
                for (Attachment each : attachments) used += each.raw;
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                try (InputStream in = getContentResolver().openInputStream(uri)) {
                    if (in == null) throw new IOException("not readable");
                    byte[] buffer = new byte[16384];
                    int n;
                    while ((n = in.read(buffer)) > 0) {
                        out.write(buffer, 0, n);
                        if (used + out.size() > room) throw new UploadFailed(AcpWording.fileTooBig(room));
                    }
                }
                byte[] data = out.toByteArray();
                if (AcpDocs.mayBeAudioOnly(mime, name)) { // an audio-only 3GP or MP4 is typed as video: the bytes decide; one that cannot be read is not taken (D76)
                    Boolean audioOnly = audioOnlyTracks(data);
                    if (audioOnly == null && AcpDocs.readableContainer(name)) throw new UploadFailed(AcpWording.FILE_FAILED);
                    if (audioOnly == null) audioOnly = Boolean.FALSE; // a video type Android cannot inspect (AVI): taken as before
                    if (audioOnly) throw new UploadFailed(AcpWording.VOICE_NOT_YET);
                }
                made = new Doc(name, mime, data, AcpDocs.embeddable(mime, data), data.length);
            } catch (UploadFailed tooBig) {
                problem = tooBig.problem;
            } catch (IOException | RuntimeException unreadable) {
                problem = AcpWording.FILE_FAILED;
            }
            final Doc shown = made;
            final String shownProblem = problem;
            main.post(new Runnable() { @Override public void run() {
                if (shown != null) { docs.add(shown); composerProblem = ""; } else composerProblem = shownProblem;
                renderComposer();
            } });
        } });
    }

    /** The host publishes the request limit it enforces; the link's own is the other bound. */
    private void loadLimit() {
        try {
            Map<String, Object> limits = AcpValues.map(acp.harnesses(false), "limits");
            long published = AcpValues.lng(limits, "body_bytes", 0);
            if (published > 0) bodyLimit = Math.min(published, PhoneLink.MAX_REQUEST);
            forkOn = AcpValues.list(limits, "unstable").contains("fork"); // the host's switch for the unstable session/fork (docs/ACP.md 6.8)
            limitKnown = true;
        } catch (IOException unreachable) {
            bodyLimit = Math.min(bodyLimit, 1 << 20); // not known: stay small
        }
    }

    // --- pictures and commands ---------------------------------------------------------------------------------------------------------

    /** Where a picture's bytes come from: a picked photo's address or a pasted picture already in memory. Opened more than once (orientation, size, pixels). */
    private interface PhotoSource {
        InputStream open() throws IOException;
    }

    /** The words for a photo that cannot be added because of the agent: it says it takes none, or it has not said yet (R4-12); null when photos can be added. */
    private String photoRefusal() {
        AcpPhotos.State photos = AcpPhotos.of(snapshot);
        if (photos == AcpPhotos.State.NO) return AcpWording.photoUnsupported(harnessName());
        return photos == AcpPhotos.State.UNKNOWN ? AcpWording.PHOTO_NOT_YET : null;
    }

    private void pickPhoto() {
        String refusal = photoRefusal();
        if (refusal != null) { composerProblem = refusal; renderComposer(); return; }
        if (attachments.size() + preparing >= AcpImages.MAX_COUNT) { composerProblem = AcpWording.TOO_MANY_PHOTOS; renderComposer(); return; }
        // The system's photo picker needs no storage permission; before it existed (and where it is missing) the document picker does the same.
        Intent intent = android.os.Build.VERSION.SDK_INT >= 33
            ? new Intent(android.provider.MediaStore.ACTION_PICK_IMAGES)
            : new Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE);
        if (intent.resolveActivity(getPackageManager()) == null) intent = new Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE);
        try {
            startActivityForResult(intent, PICK_PHOTO);
        } catch (android.content.ActivityNotFoundException none) {
            composerProblem = AcpWording.PHOTO_FAILED;
            renderComposer();
        }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == PICK_DOCUMENT && result == RESULT_OK && data != null && data.getData() != null) { takeDocument(data.getData()); return; }
        if (request == SHOW_FILES && result == RESULT_OK && data != null && data.getStringExtra(AcpFilesActivity.EXTRA_MENTION) != null) {
            docs.add(new Doc(data.getStringExtra(AcpFilesActivity.EXTRA_MENTION), AcpDocs.mimeFor(null, data.getStringExtra(AcpFilesActivity.EXTRA_MENTION)), null, null,
                data.getLongExtra(AcpFilesActivity.EXTRA_SIZE, 0)));
            renderComposer();
            return;
        }
        if (request != PICK_PHOTO || result != RESULT_OK || data == null || data.getData() == null) return;
        final Uri uri = data.getData();
        addPhoto(new PhotoSource() { @Override public InputStream open() throws IOException { return getContentResolver().openInputStream(uri); } });
    }

    /** A picture pasted into the message box, or sent by the keyboard, goes the way a picked photo does (R4-11); an agent that takes no photos says so instead. */
    private void takePastedPhoto(final byte[] data) {
        String refusal = photoRefusal();
        if (refusal != null) { composerProblem = refusal; renderComposer(); return; }
        if (attachments.size() + preparing >= AcpImages.MAX_COUNT) { composerProblem = AcpWording.TOO_MANY_PHOTOS; renderComposer(); return; } // pictures still being prepared hold a slot (review of PR #126)
        addPhoto(new PhotoSource() { @Override public InputStream open() { return new java.io.ByteArrayInputStream(data); } });
    }

    /** Makes the photo ready to send on the worker (turned upright, scaled, a JPEG that fits the request) and puts it in the message. */
    private int preparing; // photos queued for preparation and not yet in the message (main thread)

    private void addPhoto(final PhotoSource source) {
        preparing++;
        worker.submit(new Runnable() { @Override public void run() {
            Attachment made = null;
            String problem = null;
            try {
                made = prepare(source);
            } catch (IOException | RuntimeException | OutOfMemoryError unreadable) {
                problem = unreadable instanceof IOException && "too large".equals(unreadable.getMessage()) ? AcpWording.PHOTO_TOO_BIG : AcpWording.PHOTO_FAILED;
            }
            final Attachment shown = made;
            final String shownProblem = problem;
            main.post(new Runnable() { @Override public void run() {
                preparing--;
                if (shown != null) { attachments.add(shown); composerProblem = ""; } else composerProblem = shownProblem;
                renderComposer();
            } });
        } });
    }

    /** Reads the picture, turns it upright, scales its long edge to at most 1568 px and makes a JPEG that fits the request (smaller until it does). */
    private Attachment prepare(PhotoSource source) throws IOException {
        if (!limitKnown) loadLimit();
        long existing = 0;
        for (Attachment each : attachments) existing += each.raw;
        for (Doc each : docs) existing += each.size;
        long budget = AcpImages.rawLeft(bodyLimit, existing, composer.getText().length() * 4L);
        int rotation = 0;
        try (InputStream in = source.open()) {
            if (in != null) {
                int orientation = new android.media.ExifInterface(in).getAttributeInt(android.media.ExifInterface.TAG_ORIENTATION, android.media.ExifInterface.ORIENTATION_NORMAL);
                rotation = orientation == android.media.ExifInterface.ORIENTATION_ROTATE_90 ? 90 : orientation == android.media.ExifInterface.ORIENTATION_ROTATE_180 ? 180
                    : orientation == android.media.ExifInterface.ORIENTATION_ROTATE_270 ? 270 : 0;
            }
        } catch (IOException noExif) {
            rotation = 0; // a picture with no readable orientation is shown as it is
        }
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        try (InputStream in = source.open()) { BitmapFactory.decodeStream(in, null, bounds); }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) throw new IOException("not a picture");
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = AcpImages.sampleSize(bounds.outWidth, bounds.outHeight, AcpImages.MAX_EDGE);
        Bitmap decoded;
        try (InputStream in = source.open()) { decoded = BitmapFactory.decodeStream(in, null, options); }
        if (decoded == null) throw new IOException("not a picture");
        int edge = AcpImages.MAX_EDGE;
        byte[] bytes = null;
        for (int attempt = 0; attempt < 6 && bytes == null; attempt++) {
            int[] size = AcpImages.fit(decoded.getWidth(), decoded.getHeight(), edge);
            Bitmap scaled = Bitmap.createScaledBitmap(decoded, size[0], size[1], true);
            if (rotation != 0) {
                android.graphics.Matrix turn = new android.graphics.Matrix();
                turn.postRotate(rotation);
                scaled = Bitmap.createBitmap(scaled, 0, 0, scaled.getWidth(), scaled.getHeight(), turn, true);
            }
            Bitmap flat = Bitmap.createBitmap(scaled.getWidth(), scaled.getHeight(), Bitmap.Config.ARGB_8888); // transparency becomes white: a JPEG has none
            android.graphics.Canvas canvas = new android.graphics.Canvas(flat);
            canvas.drawColor(android.graphics.Color.WHITE);
            canvas.drawBitmap(scaled, 0, 0, null);
            for (int quality : new int[] {88, 75, 60, 45}) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                flat.compress(Bitmap.CompressFormat.JPEG, quality, out);
                if (out.size() <= budget) { bytes = out.toByteArray(); break; }
            }
            edge = Math.max(64, edge * 3 / 4);
        }
        if (bytes == null) throw new IOException("too large");
        int[] small = AcpImages.fit(decoded.getWidth(), decoded.getHeight(), AcpImages.THUMB_EDGE);
        Bitmap thumb = Bitmap.createScaledBitmap(decoded, small[0], small[1], true);
        return new Attachment("image/jpeg", Base64.encodeToString(bytes, Base64.NO_WRAP), thumb, bytes.length);
    }

    private void renderAttachments() {
        attachBox.removeAllViews();
        for (int i = 0; i < attachments.size(); i++) {
            final Attachment each = attachments.get(i);
            ImageView view = new ImageView(this);
            view.setImageBitmap(each.thumb);
            view.setScaleType(ImageView.ScaleType.CENTER_CROP);
            view.setContentDescription(AcpWording.attachedPhoto(i + 1));
            view.setMinimumWidth(Ui.dp(this, 64));
            view.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) { attachments.remove(each); renderComposer(); } });
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(Ui.dp(this, 64), Ui.dp(this, 64));
            params.rightMargin = Ui.dp(this, 8);
            attachBox.addView(view, params);
        }
        for (final Doc doc : docs) {
            TextView chip = Ui.text(this, doc.name + " \u00b7 " + AcpWording.size(doc.size), 13, Ui.TEXT, false);
            chip.setBackground(AcpViews.fill(this, Ui.CODE_BG, 12));
            int pad = Ui.dp(this, 10);
            chip.setPadding(pad, pad, pad, pad);
            chip.setMinHeight(Ui.dp(this, 48));
            chip.setGravity(android.view.Gravity.CENTER_VERTICAL);
            chip.setMaxWidth(Ui.dp(this, 220));
            chip.setSingleLine(true);
            chip.setEllipsize(android.text.TextUtils.TruncateAt.MIDDLE);
            chip.setContentDescription(AcpWording.attachedFile(doc.name, doc.size, doc.data == null));
            chip.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) { docs.remove(doc); renderComposer(); } });
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            params.rightMargin = Ui.dp(this, 8);
            attachBox.addView(chip, params);
        }
        attachScroll.setVisibility(attachments.isEmpty() && docs.isEmpty() ? View.GONE : View.VISIBLE);
    }

    /**
     * What the picker offers: not the command Claude reserves for its switch, and only where the host says it has the switch (the snapshot has remote_control; an older host or the Linux
     * mode has none, and there a skill of that name is an ordinary command the host forwards). The App host refuses it typed as a message (docs/ACP.md 6.10).
     */
    private List<AcpTimeline.Command> pickable() {
        List<AcpTimeline.Command> out = new ArrayList<>();
        boolean reserved = "claude".equals(harnessId()) && !remote().isEmpty();
        for (AcpTimeline.Command command : timeline.commands) if (!(reserved && command.name.equals("remote-control"))) out.add(command);
        return out;
    }

    /**
     * The agent's slash commands as a readable list (R2-26): each row the command's name in bold, its description (shortened) under it, and an
     * Insert button; tapping the row or Insert puts "/name " in the message box (the spec sends a command as ordinary prompt text).
     */
    private void pickCommand() {
        if (pickable().isEmpty()) return;
        // Alphabetical by name (R6-18, owner): each agent lists them in the order its own code registered them, which means nothing to a
        // reader, while a name is what a person looks for; the same rule for every agent, so the list is predictable.
        final List<AcpTimeline.Command> commands = pickable();
        java.util.Collections.sort(commands, new java.util.Comparator<AcpTimeline.Command>() {
            @Override public int compare(AcpTimeline.Command a, AcpTimeline.Command b) { return a.name.compareToIgnoreCase(b.name); }
        });
        final AlertDialog[] shown = new AlertDialog[1];
        LinearLayout list = Ui.column(this);
        int pad = Ui.dp(this, 16);
        list.setPadding(pad, Ui.dp(this, 4), pad, Ui.dp(this, 4));
        list.addView(Ui.text(this, AcpWording.COMMANDS_EXPLAIN, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 4)); // R4-09: nobody has to use these
        for (int i = 0; i < commands.size(); i++) {
            final AcpTimeline.Command command = commands.get(i);
            View.OnClickListener insert = new View.OnClickListener() {
                @Override public void onClick(View view) {
                    if (shown[0] != null) shown[0].dismiss();
                    composer.setText("/" + command.name + " ");
                    composer.setSelection(composer.getText().length());
                    commandHint = command.hint;
                    composer.requestFocus();
                    renderComposer();
                }
            };
            LinearLayout row = Ui.row(this);
            row.setGravity(android.view.Gravity.CENTER_VERTICAL);
            row.setPadding(0, Ui.dp(this, 8), 0, Ui.dp(this, 8));
            LinearLayout words = Ui.column(this);
            words.addView(Ui.text(this, "/" + command.name, Ui.SP_BODY, Ui.TEXT, true));
            String detail = AcpWording.commandDetail(command.description, command.hint);
            if (!detail.isEmpty()) words.addView(Ui.text(this, detail, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2));
            row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            Button button = Ui.button(this, Ui.Kind.TONAL, AcpWording.COMMAND_INSERT, insert);
            button.setContentDescription(AcpWording.commandInsertDescription(command.name));
            row.addView(button);
            row.setBackground(Ui.ripple(this));
            row.setOnClickListener(insert);
            if (i > 0) list.addView(divider());
            list.addView(row);
        }
        ScrollView scroller = new ScrollView(this);
        scroller.addView(list);
        shown[0] = new AlertDialog.Builder(this).setTitle(AcpWording.COMMANDS).setView(scroller).setNegativeButton(Wording.CANCEL, null).show();
    }

    // --- the pickers ----------------------------------------------------------------------------------------------------------------------------

    private void pickMode() {
        final List<AcpModes.Choice> modes = new java.util.ArrayList<>();
        for (AcpModes.Choice mode : AcpModes.modes(timeline.availableModes)) // D71: Vibe's blanket auto-approve is not offered, here either; a task already in it still shows it
            if (!AcpVibeMode.hidden(harnessId(), mode.value) || mode.value.equals(timeline.currentModeId)) modes.add(mode);
        if (modes.isEmpty()) return;
        String[] labels = new String[modes.size()];
        int checked = -1;
        for (int i = 0; i < modes.size(); i++) {
            AcpModes.Choice mode = modes.get(i);
            AcpModes.Risk risk = AcpModes.risk(mode.value, mode.name, mode.description);
            labels[i] = mode.name + (risk == AcpModes.Risk.FULL_AUTO ? " \u26a0" : "") + (mode.description.isEmpty() ? "" : "\n" + mode.description);
            if (mode.value.equals(timeline.currentModeId)) checked = i;
        }
        new AlertDialog.Builder(this).setTitle(AcpWording.MODE_TITLE).setSingleChoiceItems(labels, checked, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                dialog.dismiss();
                final AcpModes.Choice mode = modes.get(which);
                if (AcpVibeMode.hidden(harnessId(), mode.value)) return; // shown only as the current state, never chosen (D71)
                if (mode.value.equals(timeline.currentModeId)) { if (pendingModeDiffers()) applyMode(mode, null); return; } // the shown mode after a refused change: said again, so the pending one is dropped
                confirmThen(mode.value, mode.name, mode.description, new Runnable() { @Override public void run() { applyMode(mode, null); } });
            }
        }).setNegativeButton(Wording.CANCEL, null).show();
    }

    /** A mode that lets the agent act unasked is said in plain words first; the switch needs a second tap. */
    private void confirmThen(String id, String name, String description, final Runnable go) {
        if (AcpModes.risk(id, name, description) != AcpModes.Risk.FULL_AUTO) { go.run(); return; }
        new AlertDialog.Builder(this).setTitle(AcpWording.fullAutoTitle(name)).setMessage(AcpWording.fullAutoWarning(name, harnessName()))
            .setPositiveButton(AcpWording.switchTo(name), new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { go.run(); } })
            .setNegativeButton(AcpWording.KEEP_CURRENT, null).show();
    }

    private void applyMode(final AcpModes.Choice mode, final Runnable onAccepted) {
        saveSettings(onAccepted, new Change(true, null, mode.value));
    }

    private void pickOption(final Map<String, Object> option) {
        final String configId = AcpValues.str(option, "id");
        final String label = AcpValues.str(option, "name").isEmpty() ? configId : AcpValues.str(option, "name");
        final List<AcpModes.Choice> choices = new ArrayList<>();
        final List<Object> values = new ArrayList<>();
        final boolean isBoolean = AcpModes.isBoolean(option);
        int checked = -1;
        if (isBoolean) {
            choices.add(new AcpModes.Choice("true", AcpWording.ON, "", ""));
            choices.add(new AcpModes.Choice("false", AcpWording.OFF, "", ""));
            values.add(Boolean.TRUE); values.add(Boolean.FALSE);
            checked = Boolean.TRUE.equals(option.get("currentValue")) ? 0 : 1;
        } else {
            String current = AcpValues.str(option, "currentValue");
            for (AcpModes.Choice choice : AcpModes.choices(option)) {
                if ("mode".equals(AcpValues.str(option, "id")) && AcpVibeMode.hidden(harnessId(), choice.value) && !choice.value.equals(current)) continue; // D71: never offered for Vibe
                if (choice.value.equals(current)) checked = choices.size();
                choices.add(choice);
                values.add(choice.value);
            }
        }
        if (choices.isEmpty()) return;
        String[] labels = new String[choices.size()];
        for (int i = 0; i < labels.length; i++) {
            AcpModes.Choice c = choices.get(i);
            boolean full = "mode".equals(AcpValues.str(option, "category")) && AcpModes.risk(c.value, c.name, c.description) == AcpModes.Risk.FULL_AUTO;
            labels[i] = (c.group.isEmpty() ? "" : c.group + ": ") + c.name + (full ? " \u26a0" : "") + (c.description.isEmpty() ? "" : "\n" + c.description);
        }
        final int current = checked;
        new AlertDialog.Builder(this).setTitle(label).setSingleChoiceItems(labels, checked, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                dialog.dismiss();
                if (which == current) return;
                final AcpModes.Choice chosen = choices.get(which);
                final Object value = values.get(which);
                boolean modeLike = "mode".equals(AcpValues.str(option, "category"));
                Runnable go = new Runnable() { @Override public void run() { applyOption(configId, value); } };
                if (modeLike) confirmThen(chosen.value, chosen.name, chosen.description, go); else go.run();
            }
        }).setNegativeButton(Wording.CANCEL, null).show();
    }

    /** One setting of a save: a config option, or the session's mode (sent as {@code session/set_mode}). */
    private static final class Change {
        final boolean mode;
        final String configId;
        final Object value;
        Change(boolean mode, String configId, Object value) { this.mode = mode; this.configId = configId; this.value = value; }
    }

    /** A setting changed on its own (a level pill, the Options picker): saved like any other, so Send waits for its answer. */
    private void applyOption(final String configId, final Object value) {
        saveSettings(null, new Change(false, configId, value));
    }

    /** How long a saved setting may take to be answered before it counts as not saved. */
    private static final long SETTING_ANSWER_MILLIS = 30_000;

    /**
     * Every setting the person changes (model, effort, a mode, an option): sent one after the other, in the order tapped, on the session's own queue
     * ({@link AcpApp#saves}, one per session for the whole process), so waiting for the answers never holds up Stop, a permission answer, a take-over or a
     * refresh, and leaving the screen never cancels a save: it still runs to its answer, in order. Send (and Steer) stay off, on this screen or one opened
     * again for the same session, until the last one has been answered, so a message cannot overtake them. A refusal, a lost answer or a timeout stops the
     * save at that setting, says so (on the next screen of the session if none is open), and frees Send: the draft is still in the box and the person sends
     * it, or saves again. {@code onAccepted} runs (on the main thread) only when all took, even if the screen has gone, so it must not touch it.
     */
    private void saveSettings(final Runnable onAccepted, final Change... changes) {
        saves.submit(new SaveJob(link, acp, devicePin(), id, records, key, changes), onAccepted);
        renderComposer();
    }

    /** The pin of the device this phone is paired with now (null when unpaired): what a save is bound to when it is submitted, and what a default is remembered under. */
    private String devicePin() {
        PhoneLink.Pairing pairing = link.paired();
        return pairing == null ? null : pairing.devicePin;
    }

    /** The work of one save, on the queue's thread: holds no screen, only what the session needs, and the device it was submitted for. */
    private static final class SaveJob implements AcpSettingSaves.Job {
        /** The device this phone is paired with is not the one the save was submitted for any more. */
        private static final class Elsewhere extends IOException { }

        private final Link link;
        private final AcpLink acp;
        private final String pin, id, key;
        private final AcpRecords records;
        private final Change[] changes;

        SaveJob(Link link, AcpLink acp, String pin, String id, AcpRecords records, String key, Change[] changes) {
            this.link = link; this.acp = acp; this.pin = pin; this.id = id; this.records = records; this.key = key; this.changes = changes;
        }

        /** Throws {@link Elsewhere} once the paired device is another: the link is the app's one, so a call made now would reach that other device with this session's id. */
        void here() throws Elsewhere {
            PhoneLink.Pairing now = link.paired();
            if (!java.util.Objects.equals(now == null ? null : now.devicePin, pin)) throw new Elsewhere();
        }

        @Override public String run() {
            try {
                String refused = null;
                for (int i = 0; i < changes.length && refused == null; i++) refused = settle(acp, id, changes[i], this);
                here(); // an answer that came while another device was paired is not known to be this one's
                if (refused != null) return AcpWording.settingRefused("", refused);
                records.acted(key, System.currentTimeMillis());
                return null;
            } catch (Elsewhere moved) {
                return AcpSettingSaves.DROPPED;
            } catch (AcpLink.NotController other) {
                return AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (AcpLink.Failure refused) {
                try { here(); } catch (Elsewhere moved) { return AcpSettingSaves.DROPPED; }
                return AcpWording.settingRefused(refused.code, refused.getMessage());
            } catch (IOException failed) {
                try { here(); } catch (Elsewhere moved) { return AcpSettingSaves.DROPPED; }
                return AcpWording.SETTING_FAILED;
            }
        }
    }

    /**
     * Sends one setting and returns once the broker has answered it: null when it took, the agent's refusal (its message, maybe empty) when it did not. The
     * HTTP 202 only says the call was recorded; its JSON-RPC answer is a {@code response} event after the recorded call (docs/ACP.md 6.2): at once for a
     * resting task (the broker keeps the choice and answers itself), the adapter's own for a running one. Read here from the event log after the call's
     * seq, by the id of the call as the log recorded it; no answer within {@link #SETTING_ANSWER_MILLIS} is an IOException.
     */
    private static String settle(AcpLink acp, String id, Change change, SaveJob device) throws IOException {
        device.here();
        Map<String, Object> recorded = change.mode ? acp.setMode(id, String.valueOf(change.value), PhoneLink.SYSTEM) : acp.setConfigOption(id, change.configId, change.value, PhoneLink.SYSTEM);
        long seq = AcpValues.lng(recorded, "seq", 0);
        if (seq <= 0) throw new IOException("the host did not say where it recorded the setting");
        long deadline = System.currentTimeMillis() + SETTING_ANSWER_MILLIS;
        long cursor = seq - 1;
        String callId = null;
        while (true) {
            long began = System.currentTimeMillis();
            if (began >= deadline) throw new IOException("the setting was not answered in time");
            device.here();
            AcpLink.Page page = acp.events(id, cursor, (int) Math.max(1, Math.min(10, (deadline - began) / 1000)), 50);
            if (page.gap) throw new IOException("the log moved on before the answer to the setting was read");
            for (Map<String, Object> event : page.events) {
                long at = AcpValues.lng(event, "seq", 0);
                if (at <= cursor) continue;
                cursor = at;
                Map<String, Object> msg = AcpValues.map(event, "msg");
                if (callId == null) {
                    if (at != seq) throw new IOException("the recorded setting is missing from the log");
                    callId = String.valueOf(msg.get("id"));
                    continue;
                }
                if ("response".equals(AcpValues.str(event, "kind")) && callId.equals(String.valueOf(msg.get("id")))) {
                    Map<String, Object> error = AcpValues.map(msg, "error");
                    return error.isEmpty() ? null : AcpValues.str(error, "message");
                }
            }
            long spent = System.currentTimeMillis() - began;
            if (page.events.isEmpty() && spent < 500) { // a host that answers at once with nothing
                try { Thread.sleep(500 - spent); } catch (InterruptedException stopped) { Thread.currentThread().interrupt(); throw new IOException("interrupted"); }
            }
        }
    }

    // --- Superpowers bottom sheet (D94) -------------------------------------------------------------------------------------------------------------

    /** "Branch from here" is offered only when the host has the unstable fork switched on and this agent says it can fork. */
    private boolean canBranch() {
        Map<String, Object> capabilities = AcpValues.map(AcpValues.map(AcpValues.map(snapshot, "acp"), "agent_capabilities"), "sessionCapabilities");
        return forkOn && capabilities.get("fork") != null && AcpValues.bool(AcpValues.map(snapshot, "adapter"), "can_fork", true);
    }

    private void showSuperpowers() {
        final AcpSuperpowersSheet.State st = new AcpSuperpowersSheet.State();
        st.harnessName = harnessName();
        st.deviceName = device();
        st.sessionId = id;
        st.workDir = AcpValues.str(snapshot, "work_dir");

        boolean starting = state.isEmpty() || "starting".equals(state) || "queued".equals(state);
        Map<String, Object> mOpt = modelOption();
        if ((state.isEmpty() && unreachable()) || mOpt == null || "failed".equals(state)) {
            st.modelLabel = null;
        } else if (starting) {
            st.modelLabel = AcpWording.MODEL_STARTING;
            st.modelTappable = false;
        } else if (AcpValues.str(mOpt, "currentValue").isEmpty()) {
            st.modelLabel = AcpModes.choices(mOpt).isEmpty() ? null : AcpWording.MODEL_CHOOSE;
            st.modelNeedsChoice = st.modelLabel != null;
            st.modelTappable = st.modelLabel != null;
        } else {
            st.modelLabel = AcpModes.currentName(mOpt);
            st.modelTappable = true;
        }
        st.levels = (levels != null && !state.isEmpty() && !"failed".equals(state)) ? levels : null;
        st.levelsEnabled = !starting;

        st.browserAvailable = AcpLink.APP.equals(backend) && AcpValues.bool(snapshot, "browser_available", false) && !browserUnavailable;
        st.browserOpen = browserView != null && browserView.isOpen();
        st.browserHasPage = browserHasPage();

        st.vibeApplies = AcpVibeMode.applies(harnessId()) && !state.isEmpty() && !"failed".equals(state);
        List<AcpModes.Choice> modes = AcpModes.modes(timeline.availableModes);
        if (st.vibeApplies) {
            String current = timeline.currentModeId == null ? "" : timeline.currentModeId;
            st.vibeWide = vibeWithoutAsking();
            st.vibeSome = !st.vibeWide && !current.isEmpty() && !AcpVibeMode.ASK.equals(current);
            st.vibeBlanket = AcpVibeMode.AUTO.equals(current);
            st.vibeEnabled = !starting && AcpVibeMode.other(current, modes) != null;
            st.vibeKeep = pendingModeDiffers();
        }

        final List<Map<String, Object>> modeOptionHolder = new ArrayList<>();
        boolean modeAsOption = false;
        for (Map<String, Object> opt : timeline.configOptions) if ("mode".equals(AcpValues.str(opt, "category"))) modeAsOption = true;
        for (Map<String, Object> opt : timeline.configOptions) {
            java.util.Set<String> optVals = new java.util.HashSet<>(), modeIds = new java.util.HashSet<>();
            for (AcpModes.Choice c : AcpModes.choices(opt)) optVals.add(c.value);
            for (AcpModes.Choice m : modes) modeIds.add(m.value);
            if (!optVals.isEmpty() && optVals.equals(modeIds)) modeAsOption = true;
        }
        if (!st.vibeApplies && !modes.isEmpty() && !modeAsOption) {
            st.hasMode = true;
            String cur = timeline.currentModeId;
            st.modeName = cur;
            for (AcpModes.Choice m : modes) if (m.value.equals(cur)) st.modeName = m.name;
        }
        for (Map<String, Object> opt : AcpModes.ordered(timeline.configOptions)) {
            String optId = AcpValues.str(opt, "id");
            String cat = AcpValues.str(opt, "category");
            if (optId.isEmpty() || "model".equals(cat) || (st.levels != null && optId.equals(st.levels.optionId))) continue; // only the option the pills show leaves this list
            if (!st.vibeApplies && "mode".equals(cat) && !st.hasMode) {
                st.hasMode = true;
                modeOptionHolder.add(opt);
                st.modeName = AcpValues.str(opt, "currentValue").isEmpty() ? AcpWording.NOT_CHOSEN : AcpModes.currentName(opt);
                continue;
            }
            st.extraOptions.add(opt);
        }

        Map<String, Object> rem = remote();
        st.hasContinue = !rem.isEmpty() && !state.isEmpty() && !"failed".equals(state);
        if (st.hasContinue) {
            st.continueState = AcpValues.str(rem, "state");
            if ("connected".equals(st.continueState)) { st.continueText = AcpWording.CONTINUE_CONNECTED; st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_OFF; }
            else if ("connecting".equals(st.continueState)) { st.continueText = AcpWording.CONTINUE_CONNECTING; st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_OFF; }
            else if ("turning_off".equals(st.continueState)) { st.continueText = AcpWording.CONTINUE_TURNING_OFF; }
            else if ("not_connected".equals(st.continueState)) { st.continueText = AcpWording.continueNotConnected(AcpValues.str(rem, "reason")); st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_OFF; }
            else if ("unavailable".equals(st.continueState)) { st.continueText = AcpWording.CONTINUE_UNAVAILABLE; st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_OFF; }
            else if ("waiting".equals(st.continueState)) { st.continueText = AcpWording.CONTINUE_WAITING; st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_OFF; }
            else { st.continueText = AcpWording.CONTINUE_OFF; st.continueButtonLabel = AcpWording.CONTINUE_BUTTON_ON; st.continueTurnOn = true; }
        }

        st.hasCommands = !pickable().isEmpty();
        Map<String, Object> lastTurn = AcpValues.map(snapshot, "last_turn");
        st.hasLastTurn = !lastTurn.isEmpty();
        st.canBranch = canBranch();
        st.usageText = currentUsageText();
        AcpUsage.Turn turnUsage = AcpUsage.turn(AcpValues.map(lastTurn, "usage"));
        if (turnUsage.known() && !timeline.appWroteAfter(AcpValues.dbl(lastTurn, "ended", -1))) st.turnUsageText = AcpWording.turnUsage(turnUsage);

        AcpSuperpowersSheet.show(this, st, new AcpSuperpowersSheet.Callbacks() {
            @Override public void openModelSheet() { AcpSessionActivity.this.openModelSheet(); }
            @Override public void chooseEffort(String value) { chooseLevel(value); }
            @Override public void toggleBrowser() { AcpSessionActivity.this.toggleBrowser(); }
            @Override public void setVibeWide(boolean toWide) { AcpSessionActivity.this.setVibeWide(toWide); }
            @Override public void keepVibeMode() { AcpSessionActivity.this.keepVibeMode(); }
            @Override public void openModePicker() {
                if (!modeOptionHolder.isEmpty()) pickOption(modeOptionHolder.get(0)); else pickMode();
            }
            @Override public void setContinue(boolean turnOn) { changeContinue(turnOn); }
            @Override public void retryContinue() { AcpSessionActivity.this.retryContinue(); }
            @Override public void openPreferences() {
                AcpRecords.Pad sent = records.pad(key);
                PreferencesViews.sent(AcpSessionActivity.this, sent == null ? "" : sent.text);
            }
            @Override public void openCommands() { pickCommand(); }
            @Override public void openOption(Map<String, Object> option) { pickOption(option); }
            @Override public void openFiles() { AcpSessionActivity.this.openFiles(); }
            @Override public void openWorkspacePath() {
                AcpViews.showRealPath(AcpSessionActivity.this, st.workDir, AcpPaths.describe(st.workDir, st.workDir, id));
            }
            @Override public void branch() {
                confirm(AcpWording.BRANCH_TITLE, AcpWording.BRANCH_EXPLAIN, AcpWording.BRANCH, new Runnable() { @Override public void run() { branchSession(); } });
            }
            @Override public void freeUp() {
                confirm(AcpWording.pauseTitle(device()), AcpWording.pauseExplain(device()), AcpWording.PAUSE_CONFIRM, new Runnable() { @Override public void run() { closeSession(); } });
            }
            @Override public void refresh() { retryNow(); }
            @Override public void report() {
                ReportSheet.show(AcpSessionActivity.this, snapshot == null ? null : AcpValues.str(snapshot, "harness"), id);
            }
            @Override public void delete() {
                AcpDeleteDialog.show(AcpSessionActivity.this, AcpValues.bool(AcpValues.map(snapshot, "adapter"), "deletes_harness_copy", false), AcpValues.str(snapshot, "harness"), new AcpDeleteDialog.Chosen() {
                    @Override public void delete(boolean keepHarnessCopy) { deleteSession(keepHarnessCopy); }
                });
            }
        });
    }

    private View divider() {
        View line = new View(this);
        line.setBackgroundColor(Ui.DECORATIVE_BORDER);
        line.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(this, 1)));
        return line;
    }

    private void branchSession() {
        composerProblem = AcpWording.BRANCHING;
        renderComposer();
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            String made = null;
            try {
                made = AcpValues.str(acp.fork(id, null), "id");
                if (made.isEmpty()) problem = AcpWording.BRANCH_FAILED;
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (AcpLink.Failure refused) {
                problem = AcpWording.branchRefused(refused.code, refused.getMessage(), device());
            } catch (IOException failed) {
                problem = AcpWording.BRANCH_FAILED;
            }
            final String shown = problem, newId = made;
            main.post(new Runnable() { @Override public void run() {
                composerProblem = shown == null ? "" : shown;
                renderComposer();
                if (shown == null) startActivity(new Intent(AcpSessionActivity.this, AcpSessionActivity.class).putExtra(EXTRA_BACKEND, backend).putExtra(EXTRA_ID, newId));
            } });
        } });
    }

    private void confirm(String title, String message, String yes, final Runnable go) {
        new AlertDialog.Builder(this).setTitle(title).setMessage(message)
            .setPositiveButton(yes, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { go.run(); } })
            .setNegativeButton(Wording.CANCEL, null).show();
    }

    private void closeSession() {
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            try {
                acp.close(id);
                records.acted(key, System.currentTimeMillis());
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (IOException failed) {
                problem = AcpWording.PAUSE_FAILED;
            }
            final String shown = problem;
            main.post(new Runnable() { @Override public void run() { if (shown != null) { composerProblem = shown; renderComposer(); } else refreshSnapshot(); } });
        } });
    }

    private void deleteSession(final boolean keepHarnessCopy) {
        worker.submit(new Runnable() { @Override public void run() {
            String problem = null;
            String told = null;
            AcpApp.keepLastTask(AcpSessionActivity.this, backend, snapshot); // New task's "Last task" outlives the conversation (issue #110)
            try {
                Map<String, Object> answer = acp.delete(id, keepHarnessCopy);
                told = AcpWording.deleteResult(AcpValues.str(snapshot, "harness"), AcpValues.str(answer, "harness_copy"), AcpValues.str(answer, "harness_copy_reason"), keepHarnessCopy, device());
            } catch (AcpLink.NotController other) {
                problem = AcpWording.SEND_NEEDS_TAKEOVER;
            } catch (IOException failed) {
                problem = AcpWording.DELETE_FAILED;
            }
            final String shown = problem, result = told;
            main.post(new Runnable() { @Override public void run() {
                if (shown != null) { composerProblem = shown; renderComposer(); return; }
                records.forget(key);
                AcpApp.dropTimeline(key);
                AcpOpen.background(new Runnable() { @Override public void run() { AcpOutputsProvider.purgeSession(AcpSessionActivity.this, backend, id); } }); // its opened copies go with it
                AcpApp.carryNotice(result);
                finish();
            } });
        } });
    }
}
