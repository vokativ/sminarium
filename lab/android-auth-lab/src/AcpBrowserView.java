package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewConfiguration;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.IOException;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;

/**
 * The panel above a conversation that shows the page the agent has open in its browser and lets the user take the page over (docs/BROWSER.md "Live view and
 * taking the page over", 7 December 2026): the page's picture, who has the page, "Use the page" and "Give it back", and while the user holds the page a box
 * to type into it and the keys Backspace, Enter, Back and Reload. The rules of timing and of where a touch lands are {@link AcpBrowserPace}'s.
 *
 * <p><b>Refresh.</b> The picture is asked for only while the panel is open and the screen is in front: one request at a time, the next a second after the last (or
 * when it ended, if it took longer), backing off 1, 2, 4, 8 seconds on failures, and 5, 10, 30 seconds after the host says its browser is closed for now (501; the chip and the panel stay, with the host's words). All of it runs on this view's own single thread, which also carries the hold, the
 * release and every input, so what the user does reaches the page in the order it was done. The activity calls {@link #resume}, {@link #pause} and {@link #destroy}.
 *
 * <p><b>The hold.</b> Frames from the holder keep the lease alive. Leaving the screen, closing the panel or destroying the screen gives
 * the page back. If the release cannot get through, the host's lease ends by itself.
 *
 * <p><b>What is typed</b> goes from the box straight into one request and is never logged, stored, put in a note or kept in the screen's saved state.
 */
final class AcpBrowserView extends LinearLayout {
    interface Listener {
        /** This backend cannot show a browser page: the screen hides the card, overlay and Superpowers tile. Main thread. */
        void unavailable();
        /** The user tapped Back/Close in the full-screen browser header. Main thread. */
        void closeRequested();
        /** Latest page metadata or state changed from a frame or waitForPage, so the quiet card stays fresh when closed. Main thread. */
        void pageMetaChanged(String url, String title, Map<String, Object> state);
    }

    /** Quiet inline card docked inside chat only while the agent has a browser page open (zero polling while closed). */
    static final class Card extends LinearLayout {
        private final TextView titleView, statusView, detailView;
        private final Button takeBtn;

        Card(Context context, final Runnable onUse, final Runnable onWatch) {
            super(context);
            setOrientation(VERTICAL);
            setBackground(AcpViews.fillStroke(context, Ui.SURFACE, Ui.ACCENT, 14, 1));
            int pad = Ui.dp(context, 12);
            setPadding(pad, pad, pad, pad);

            LinearLayout top = Ui.row(context);
            top.setGravity(Gravity.CENTER_VERTICAL);
            LinearLayout titles = Ui.column(context);
            titleView = Ui.text(context, AcpWording.TILE_BROWSER, 14, Ui.TEXT, true);
            titleView.setSingleLine(true);
            titleView.setEllipsize(TextUtils.TruncateAt.END);
            titles.addView(titleView);
            statusView = Ui.text(context, AcpWording.BROWSER_OPEN, 12, Ui.ACCENT, true);
            statusView.setSingleLine(true);
            statusView.setEllipsize(TextUtils.TruncateAt.END);
            titles.addView(statusView);
            LayoutParams titlesLp = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            titlesLp.rightMargin = Ui.dp(context, 8);
            top.addView(titles, titlesLp);

            takeBtn = Ui.button(context, Ui.Kind.TONAL, AcpWording.BROWSER_TAKE, new View.OnClickListener() {
                @Override public void onClick(View view) { if (onUse != null) onUse.run(); }
            });
            takeBtn.setTextSize(13);
            takeBtn.setMinimumHeight(Ui.dp(context, Ui.TARGET));
            takeBtn.setContentDescription(AcpWording.BROWSER_TAKE);
            top.addView(takeBtn);
            addView(top, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

            LinearLayout strip = Ui.row(context);
            strip.setGravity(Gravity.CENTER_VERTICAL);
            strip.setBackground(AcpViews.fill(context, Ui.SURFACE2, 10));
            strip.setPadding(Ui.dp(context, 10), Ui.dp(context, 6), Ui.dp(context, 10), Ui.dp(context, 6));
            detailView = Ui.text(context, AcpWording.BROWSER_CARD_SUBTITLE, 12, Ui.MUTED, false);
            detailView.setSingleLine(true);
            detailView.setEllipsize(TextUtils.TruncateAt.END);
            LayoutParams detailLp = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            detailLp.rightMargin = Ui.dp(context, 8);
            strip.addView(detailView, detailLp);

            Button watchBtn = Ui.button(context, Ui.Kind.OUTLINE, AcpWording.BROWSER_WATCH, new View.OnClickListener() {
                @Override public void onClick(View view) { if (onWatch != null) onWatch.run(); }
            });
            watchBtn.setTextSize(13);
            watchBtn.setMinimumHeight(Ui.dp(context, Ui.TARGET));
            watchBtn.setContentDescription(AcpWording.BROWSER_SHOW);
            strip.addView(watchBtn);
            LayoutParams stripLp = new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT);
            stripLp.topMargin = Ui.dp(context, 8);
            addView(strip, stripLp);
        }

        void bind(String url, String title, Map<String, Object> state, String clientId) {
            Map<String, Object> safeState = state == null ? AcpValues.object() : state;
            put(titleView, AcpBrowserPace.cardTitle(url, title));
            String line = safeState.isEmpty() ? AcpWording.BROWSER_WAITING : AcpBrowserPace.stateLine(safeState, clientId);
            put(statusView, line);
            boolean other = AcpBrowserPace.heldByOther(safeState, clientId);
            statusView.setTextColor(safeState.isEmpty() || other ? Ui.MUTED : Ui.ACCENT);
            put(detailView, AcpBrowserPace.cardDetail(url, title));
            takeBtn.setEnabled(!safeState.isEmpty() && !other);
        }
    }

    private final AcpLink link;
    private final String sessionId, clientId, phoneName;
    private final Listener listener;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ScheduledThreadPoolExecutor loop;

    // The views.
    private final Picture picture;
    private final TextView stateLine, titleLine, note, emptyState, passwordBanner;
    private final Button takeButton, giveButton, enterButton, backspaceButton;
    private final LinearLayout dock, typeRow, keyRow;
    private final EditText field;

    // Main thread only.
    /** {@code failureNoted}: the note on screen is a failure or a wait that the next picture clears. */
    private boolean open, resumed, destroyed, taking, held, hintShown, failureNoted, frameSyncedForHold;
    private Map<String, Object> browser = AcpValues.object();
    private String lastUrl = "", lastTitle = "";
    private long shownVersion;
    private Runnable clearNote;

    // Shared with the thread.
    private volatile boolean active, stopped, holdingNow;
    private volatile boolean password; // set before publishing the frame, so queued input also checks it
    private volatile long version, openGen, holdGen;
    private final Object lock = new Object();
    private ScheduledFuture<?> pending; // guarded by lock

    AcpBrowserView(Context context, AcpLink link, String sessionId, String phoneName, Listener listener) {
        super(context);
        this.link = link;
        this.sessionId = sessionId;
        this.clientId = link.clientId();
        this.phoneName = phoneName;
        this.listener = listener;
        loop = new ScheduledThreadPoolExecutor(1, new ThreadFactory() {
            @Override public Thread newThread(Runnable task) { Thread thread = new Thread(task, "browser-live"); thread.setDaemon(true); return thread; }
        });
        loop.setRemoveOnCancelPolicy(true);
        loop.setExecuteExistingDelayedTasksAfterShutdownPolicy(false); // a release already queued still runs; a refresh waiting for its time does not

        setOrientation(VERTICAL);
        setBackgroundColor(Ui.PAGE);
        setPadding(0, 0, 0, 0);
        setVisibility(GONE);

        LinearLayout header = Ui.row(context);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setBackgroundColor(Ui.SURFACE);
        header.setPadding(Ui.dp(context, 8), Ui.dp(context, 6), Ui.dp(context, 8), Ui.dp(context, 6));
        header.setMinimumHeight(Ui.dp(context, 56));
        View closeButton = AcpViews.iconButton(context, Glyphs.Icon.BACK, AcpWording.BROWSER_HIDE, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpBrowserView.this.listener.closeRequested(); }
        });
        header.addView(closeButton);

        LinearLayout titles = Ui.column(context);
        titles.setPadding(Ui.dp(context, 6), 0, Ui.dp(context, 6), 0);
        titleLine = Ui.text(context, AcpWording.TILE_BROWSER, 14, Ui.TEXT, true);
        titleLine.setSingleLine(true);
        titleLine.setEllipsize(TextUtils.TruncateAt.END);
        titles.addView(titleLine);
        stateLine = Ui.text(context, "", 12, Ui.MUTED, false);
        stateLine.setSingleLine(true);
        stateLine.setEllipsize(TextUtils.TruncateAt.END);
        titles.addView(stateLine);
        header.addView(titles, new LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f));

        takeButton = Ui.button(context, Ui.Kind.TONAL, AcpWording.BROWSER_TAKE, new View.OnClickListener() { @Override public void onClick(View view) { take(); } });
        takeButton.setTextSize(13);
        takeButton.setMinimumHeight(Ui.dp(context, Ui.TARGET));
        header.addView(takeButton);
        giveButton = Ui.button(context, Ui.Kind.TONAL, AcpWording.BROWSER_GIVE, new View.OnClickListener() { @Override public void onClick(View view) { giveBack(); } });
        giveButton.setTextSize(13);
        giveButton.setMinimumHeight(Ui.dp(context, Ui.TARGET));
        giveButton.setVisibility(GONE);
        header.addView(giveButton);
        addView(header, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

        View topDivider = new View(context);
        topDivider.setBackgroundColor(Ui.DECORATIVE_BORDER);
        addView(topDivider, new LayoutParams(LayoutParams.MATCH_PARENT, Ui.dp(context, 1)));

        FrameLayout viewport = new FrameLayout(context);
        viewport.setBackgroundColor(Ui.TOOL_BG);
        emptyState = Ui.text(context, AcpWording.BROWSER_EMPTY_HINT, 14, Ui.MUTED, false);
        emptyState.setGravity(Gravity.CENTER);
        int emptyPad = Ui.dp(context, 24);
        emptyState.setPadding(emptyPad, emptyPad, emptyPad, emptyPad);
        FrameLayout.LayoutParams emptyLp = new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT);
        emptyLp.gravity = Gravity.CENTER;
        viewport.addView(emptyState, emptyLp);
        picture = new Picture(context);
        viewport.addView(picture, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        addView(viewport, new LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f));

        note = Ui.text(context, "", 13, Ui.MUTED, false);
        note.setBackgroundColor(Ui.SURFACE2);
        note.setPadding(Ui.dp(context, 14), Ui.dp(context, 6), Ui.dp(context, 14), Ui.dp(context, 6));
        note.setVisibility(GONE);
        addView(note, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

        dock = Ui.column(context);
        dock.setBackgroundColor(Ui.SURFACE);
        View dockDivider = new View(context);
        dockDivider.setBackgroundColor(Ui.DECORATIVE_BORDER);
        dock.addView(dockDivider, new LayoutParams(LayoutParams.MATCH_PARENT, Ui.dp(context, 1)));
        LinearLayout dockInner = Ui.column(context);
        dockInner.setPadding(Ui.dp(context, 10), Ui.dp(context, 8), Ui.dp(context, 10), Ui.dp(context, 8));

        passwordBanner = Ui.text(context, AcpWording.BROWSER_PASSWORD_BANNER, 12, Ui.TEXT, false);
        passwordBanner.setBackground(AcpViews.fillStroke(context, Ui.SURFACE2, Ui.ACCENT, 10, 1));
        passwordBanner.setPadding(Ui.dp(context, 10), Ui.dp(context, 6), Ui.dp(context, 10), Ui.dp(context, 6));
        passwordBanner.setVisibility(GONE);
        LayoutParams bannerLp = Ui.wide(context, 0);
        bannerLp.bottomMargin = Ui.dp(context, 6);
        dockInner.addView(passwordBanner, bannerLp);

        field = new EditText(context);
        field.setHint(AcpWording.BROWSER_TYPE_HINT);
        field.setContentDescription(AcpWording.BROWSER_TYPE_DESCRIPTION);
        field.setSingleLine(true);
        field.setTextSize(Ui.SP_BODY);
        field.setTextColor(Ui.TEXT);
        field.setHintTextColor(Ui.MUTED);
        field.setMinHeight(Ui.dp(context, Ui.TARGET));
        field.setBackground(AcpViews.fillStroke(context, Ui.SURFACE2, Ui.BORDER_STRONG, 22, 1));
        field.setPadding(Ui.dp(context, 14), 0, Ui.dp(context, 14), 0);
        field.setImeOptions(EditorInfo.IME_ACTION_DONE | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        field.setSaveEnabled(false); // what is typed is never kept in the screen's saved state
        field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        field.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override public boolean onEditorAction(TextView view, int action, KeyEvent event) {
                if (event != null && event.getKeyCode() != KeyEvent.KEYCODE_ENTER) return false;
                if (event != null && event.getAction() != KeyEvent.ACTION_DOWN) return true;
                commit(event != null); // the keyboard's own action key puts the text in; a hardware Enter also presses Enter on the page
                return true;
            }
        });
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        field.setSingleLine(true);
        typeRow = Ui.row(context);
        typeRow.setGravity(Gravity.CENTER_VERTICAL);
        typeRow.addView(field, new LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f));
        enterButton = Ui.button(context, Ui.Kind.TONAL, AcpWording.BROWSER_KEY_ENTER, new View.OnClickListener() { @Override public void onClick(View view) { commit(true); } });
        enterButton.setContentDescription(AcpWording.BROWSER_KEY_ENTER_DESCRIPTION);
        enterButton.setTextSize(13);
        enterButton.setMinimumHeight(Ui.dp(context, Ui.TARGET));
        LayoutParams enterLp = new LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT);
        enterLp.leftMargin = Ui.dp(context, 6);
        typeRow.addView(enterButton, enterLp);
        dockInner.addView(typeRow, Ui.wide(context, 0));

        keyRow = Ui.row(context);
        keyRow.addView(keyButton(AcpWording.BROWSER_KEY_BACK, AcpWording.BROWSER_KEY_BACK_DESCRIPTION, "Back", true));
        keyRow.addView(keyButton(AcpWording.BROWSER_KEY_RELOAD, AcpWording.BROWSER_KEY_RELOAD_DESCRIPTION, "Reload", true));
        backspaceButton = keyButton(AcpWording.BROWSER_KEY_BACKSPACE, AcpWording.BROWSER_KEY_BACKSPACE_DESCRIPTION, "Backspace", false);
        keyRow.addView(backspaceButton);
        dockInner.addView(keyRow, Ui.wide(context, 6));
        dock.addView(dockInner, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
        dock.setVisibility(GONE);
        addView(dock, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
        renderControls();
    }

    private Button keyButton(String label, String description, final String key, boolean spaceRight) {
        Button button = Ui.button(getContext(), Ui.Kind.OUTLINE, label, new View.OnClickListener() {
            @Override public void onClick(View view) { sendKey(key); }
        });
        button.setContentDescription(description);
        button.setTextSize(13);
        int small = Ui.dp(getContext(), 4);
        button.setPadding(small, 0, small, 0);
        button.setMinimumHeight(Ui.dp(getContext(), Ui.TARGET));
        button.setSingleLine(true);
        LayoutParams params = new LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f);
        if (spaceRight) params.rightMargin = Ui.dp(getContext(), 6);
        button.setLayoutParams(params);
        return button;
    }

    // --- what the screen calls ----------------------------------------------------------------------------------------------------

    boolean isOpen() { return open; }

    /** The last snapshot can seed the state line and metadata before opening. While open, the frame route is the source of page state. */
    void setState(Map<String, Object> state) {
        if (destroyed || open) return;
        browser = state;
        String stateUrl = AcpValues.str(state, "url");
        String stateTitle = AcpValues.str(state, "title");
        if (!stateUrl.isEmpty() || !stateTitle.isEmpty()) {
            lastUrl = stateUrl;
            lastTitle = stateTitle;
        } else if (state.isEmpty()) {
            lastUrl = "";
            lastTitle = "";
        }
        renderControls();
    }

    /** Opens or closes the full-screen browser view. Closing gives the page back. */
    void setOpen(boolean on) { open(on, false); }

    /** Opens or closes the full-screen browser view, optionally taking control immediately. Closing gives the page back. */
    void open(boolean on, boolean takeNow) {
        if (destroyed) return;
        if (!on) {
            if (!open) return;
            synchronized (lock) { openGen++; }
            open = false;
            frameSyncedForHold = false;
            password = false;
            hideKeyboard();
            if (field.length() > 0) field.setText("");
            field.clearFocus();
            setVisibility(GONE);
            giveBack();
            clearFrame();
            emptyState.setVisibility(VISIBLE);
            clearNoteNow();
            renderControls();
            updateActive();
            return;
        }
        if (open) {
            if (takeNow && !held && !taking && !browser.isEmpty() && !AcpBrowserPace.heldByOther(browser, clientId)) take();
            return;
        }
        final long myOpenGen;
        synchronized (lock) {
            myOpenGen = ++openGen;
            version = 0; // the first picture of an opening is always sent whole
        }
        open = true;
        setVisibility(VISIBLE);
        password = false;
        frameSyncedForHold = false;
        clearNoteNow();
        if (!browser.isEmpty()) {
            failureNoted = true; // the line below goes with the first picture
            showNote(AcpWording.BROWSER_LOADING, false, false);
        }
        if (takeNow && !stopped && !browser.isEmpty() && !AcpBrowserPace.heldByOther(browser, clientId)) {
            final long myHoldGen = ++holdGen;
            taking = true;
            active = resumed && !destroyed && !stopped;
            renderControls();
            loop.execute(new Runnable() { @Override public void run() { hold(myOpenGen, myHoldGen); } });
            return;
        }
        renderControls();
        updateActive();
    }

    private void hideKeyboard() {
        if (!field.hasFocus()) return;
        InputMethodManager keyboard = getContext().getSystemService(InputMethodManager.class);
        if (keyboard != null) keyboard.hideSoftInputFromWindow(field.getWindowToken(), 0);
    }

    /** The screen is in front: refresh again. */
    void resume() {
        if (destroyed) return;
        resumed = true;
        updateActive();
    }

    /** Leaving the front stops refresh and gives the page back. */
    void pause() {
        if (destroyed) return;
        resumed = false;
        updateActive();
        giveBack();
    }

    /** The screen is going: the hold is given back (the request is queued before the thread is told to finish) and nothing more is asked for. */
    void destroy() {
        if (destroyed) return;
        giveBack();
        destroyed = true;
        active = false;
        main.removeCallbacksAndMessages(null);
        picture.clear();
        synchronized (lock) { if (pending != null) pending.cancel(false); }
        loop.shutdown();
    }

    // --- the refresh --------------------------------------------------------------------------------------------------------------

    private void updateActive() {
        boolean now = open && resumed && !destroyed && !stopped;
        active = now;
        if (now) schedule(0);
        else synchronized (lock) { if (pending != null) { pending.cancel(false); pending = null; } }
    }

    /** Asks for a picture in {@code delayMillis}, unless one is already due sooner. Any thread. */
    private void schedule(long delayMillis) {
        synchronized (lock) {
            if (!active || stopped || loop.isShutdown()) return;
            if (pending != null && !pending.isDone() && pending.getDelay(TimeUnit.MILLISECONDS) <= delayMillis) return;
            if (pending != null) pending.cancel(false);
            pending = loop.schedule(step, delayMillis, TimeUnit.MILLISECONDS);
        }
    }

    private final Runnable step = new Runnable() {
        private int failures, resets;

        @Override public void run() {
            final long myOpenGen, myHoldGen, since;
            final boolean asHolder;
            synchronized (lock) {
                pending = null;
                myOpenGen = openGen;
                myHoldGen = holdGen;
                asHolder = holdingNow;
                since = version;
            }
            if (!active || stopped) return;
            long began = SystemClock.elapsedRealtime();
            long delay;
            try {
                Map<String, Object> answer = link.browserFrame(sessionId, since, asHolder ? clientId : null);
                if (myOpenGen != openGen || !active || stopped) return;
                failures = 0;
                resets = 0;
                Bitmap bitmap = null;
                if (AcpValues.has(answer, "password")) password = AcpValues.bool(answer, "password", false);
                boolean fullFrame = !AcpValues.bool(answer, "unchanged", false) && AcpValues.has(answer, "data");
                if (fullFrame) {
                    byte[] jpeg = Base64.getDecoder().decode(AcpValues.str(answer, "data"));
                    bitmap = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.length);
                    if (bitmap == null) fullFrame = false;
                }
                // The cursor belongs to the opening (and hold) this request started in: a reply that outlived a close and reopen must not move the new opening's cursor off 0, or a static page
                // answers `unchanged` to a view that never showed it. It also moves only past a picture that decoded, so an opening asks since=0 until it has a usable whole frame.
                synchronized (lock) {
                    if (fullFrame && myOpenGen == openGen && myHoldGen == holdGen) version = AcpValues.lng(answer, "version", version);
                }
                postFrame(myOpenGen, myHoldGen, asHolder, fullFrame, answer, bitmap);
                delay = AcpBrowserPace.nextFrameDelay(SystemClock.elapsedRealtime() - began);
            } catch (AcpLink.Failure refused) {
                if (myOpenGen != openGen) return;
                if (noPage(refused)) {
                    failures = 0;
                    resets = 0;
                    waitForPage(myOpenGen);
                    delay = AcpBrowserPace.nextFrameDelay(SystemClock.elapsedRealtime() - began);
                } else if (refused.status == 501) {
                    // The host's browser is closed or reset for now (a failed cleanup the next agent call repairs): keep the card and the view, say why, and ask again, slowly. A good picture restores the normal pace.
                    resets++;
                    postUnavailable(myOpenGen, refused);
                    delay = AcpBrowserPace.resetBackoff(resets);
                } else if (refused.status == 404 || refused.status == 403) {
                    stopForGood(refused.status == 403);
                    return;
                } else {
                    failures++;
                    postFailure(myOpenGen);
                    delay = AcpBrowserPace.backoff(failures);
                }
            } catch (PhoneLink.NotPairedException unpaired) {
                if (myOpenGen == openGen) stopForGood(true);
                return;
            } catch (IOException noAnswer) {
                if (myOpenGen != openGen) return;
                failures++;
                postFailure(myOpenGen);
                delay = AcpBrowserPace.backoff(failures);
            } catch (IllegalArgumentException notBase64) {
                if (myOpenGen != openGen) return;
                failures++;
                postFailure(myOpenGen);
                delay = AcpBrowserPace.backoff(failures);
            }
            if (myOpenGen == openGen) schedule(delay);
        }
    };

    private static boolean noPage(AcpLink.Failure refused) { return refused.status == 404 && "no_page".equals(refused.code); }

    /** No page right now: clear the old picture and its controls, but keep asking while the panel is open. */
    private void waitForPage(final long myOpenGen) {
        if (myOpenGen != openGen) return;
        version = 0;
        password = false;
        holdingNow = false;
        holdGen++;
        main.post(new Runnable() { @Override public void run() {
            if (destroyed || !open || myOpenGen != openGen) return;
            held = false;
            taking = false;
            frameSyncedForHold = false;
            browser = AcpValues.object();
            lastUrl = "";
            lastTitle = "";
            clearFrame();
            emptyState.setVisibility(VISIBLE);
            clearNoteNow();
            renderControls();
            listener.pageMetaChanged("", "", browser);
        } });
    }

    private void clearFrame() {
        picture.clear();
        emptyState.setVisibility(VISIBLE);
        shownVersion = 0;
    }

    /** The session is gone or this phone is unpaired or not allowed: do not keep asking for a picture. */
    private void stopForGood(final boolean unpaired) {
        stopped = true;
        active = false;
        holdingNow = false;
        holdGen++;
        main.post(new Runnable() { @Override public void run() {
            if (destroyed) return;
            held = false;
            taking = false;
            frameSyncedForHold = false;
            if (unpaired) {
                clearFrame();
                showNote(Wording.UNPAIRED, true, false);
                renderControls();
                return;
            }
            listener.closeRequested();
            listener.unavailable();
        } });
    }

    private void postFrame(final long myOpenGen, final long myHoldGen, final boolean asHolder, final boolean fullFrame, final Map<String, Object> answer, final Bitmap bitmap) {
        main.post(new Runnable() { @Override public void run() {
            if (destroyed || !open || stopped || myOpenGen != openGen) return;
            if (failureNoted) { failureNoted = false; clearNoteNow(); }
            if (bitmap != null) {
                picture.show(bitmap);
                emptyState.setVisibility(GONE);
                shownVersion = AcpValues.lng(answer, "version", shownVersion);
            }
            Map<String, Object> nextState = AcpValues.map(answer, "state");
            if (AcpValues.has(answer, "url")) lastUrl = AcpValues.str(answer, "url");
            else if (AcpValues.has(nextState, "url")) lastUrl = AcpValues.str(nextState, "url");
            if (AcpValues.has(answer, "title")) lastTitle = AcpValues.str(answer, "title");
            else if (AcpValues.has(nextState, "title")) lastTitle = AcpValues.str(nextState, "title");
            applyState(nextState);
            if (held && asHolder && myHoldGen == holdGen && fullFrame && shownVersion != 0) frameSyncedForHold = true;
            renderControls();
            listener.pageMetaChanged(lastUrl, lastTitle, browser);
        } });
    }

    /** The host's own words for why it has no picture just now; they stay until a picture comes. */
    private void postUnavailable(final long myOpenGen, final AcpLink.Failure refused) {
        final String words = refused.getMessage() == null || refused.getMessage().isEmpty() ? AcpWording.BROWSER_FAILED : refused.getMessage();
        main.post(new Runnable() { @Override public void run() {
            if (destroyed || !open || myOpenGen != openGen) return;
            failureNoted = true;
            showNote(words, true, false);
        } });
    }

    private void postFailure(final long myOpenGen) {
        main.post(new Runnable() { @Override public void run() {
            if (destroyed || !open || myOpenGen != openGen) return;
            failureNoted = true;
            showNote(AcpWording.BROWSER_FAILED, true, false);
        } });
    }

    /** The lease or its time limit may have run out while this phone held the page. */
    private void applyState(Map<String, Object> state) {
        if (state.isEmpty()) return;
        browser = state;
        boolean mine = AcpBrowserPace.heldBy(state, clientId);
        if (held && !mine) {
            held = false;
            frameSyncedForHold = false;
            holdGen++;
            holdingNow = false;
            showNote(AcpWording.BROWSER_LOST, true, true);
        }
    }

    // --- the hold -----------------------------------------------------------------------------------------------------------------

    private void take() {
        if (taking || held || destroyed || stopped || !open) return;
        final long myOpenGen = openGen;
        final long myHoldGen = ++holdGen;
        taking = true;
        frameSyncedForHold = false;
        clearNoteNow();
        renderControls();
        loop.execute(new Runnable() { @Override public void run() { hold(myOpenGen, myHoldGen); } });
    }

    private void hold(final long myOpenGen, final long myHoldGen) {
        if (myOpenGen != openGen || myHoldGen != holdGen || stopped) return;
        try {
            final Map<String, Object> state = AcpValues.map(link.browserHold(sessionId, clientId, phoneName), "state");
            if (myOpenGen != openGen || myHoldGen != holdGen || stopped) return; // closed, reopened or released while this hold ran
            holdingNow = true;
            version = 0; // force the next frame to send full image + current password/editable state for this hold
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || !open || !resumed || stopped || myOpenGen != openGen || myHoldGen != holdGen) {
                    if (myHoldGen == holdGen) holdingNow = false;
                    return;
                }
                taking = false;
                held = true;
                frameSyncedForHold = false;
                browser = state.isEmpty() ? browser : state;
                renderControls();
            } });
            schedule(0); // fetch the fresh frame for this hold right away
        } catch (final AcpLink.Failure refused) {
            if (myOpenGen != openGen) return;
            if (noPage(refused)) { waitForPage(myOpenGen); schedule(0); return; }
            if (refused.status == 404 || refused.status == 403) { stopForGood(refused.status == 403); return; }
            if (myHoldGen != holdGen) { schedule(0); return; }
            final String words = refusal(refused);
            final String who = AcpValues.str(AcpValues.map(refused.body, "holder"), "name");
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || myOpenGen != openGen || myHoldGen != holdGen) return;
                taking = false;
                if (refused.status == 409 && "held".equals(refused.code)) {
                    browser = AcpValues.object("state", "held", "holder", AcpValues.object("client", "", "name", who));
                    showNote(AcpWording.browserOther(who), true, true);
                } else showNote(words, true, true);
                renderControls();
            } });
            schedule(0);
        } catch (PhoneLink.NotPairedException unpaired) {
            if (myOpenGen == openGen) stopForGood(true);
        } catch (IOException noAnswer) {
            if (myOpenGen != openGen) return;
            if (myHoldGen != holdGen) { schedule(0); return; }
            main.post(new Runnable() { @Override public void run() {
                if (!destroyed && myOpenGen == openGen && myHoldGen == holdGen) {
                    taking = false;
                    showNote(AcpWording.BROWSER_TAKE_FAILED, true, true);
                    renderControls();
                }
            } });
            schedule(0);
        }
    }

    private static String refusal(AcpLink.Failure refused) {
        if (refused instanceof AcpLink.NotController) return AcpWording.BROWSER_NOT_CONTROLLER;
        if (refused.status == 504 || "busy_agent".equals(refused.code)) return AcpWording.BROWSER_BUSY_AGENT;
        if (refused.status == 501 && refused.getMessage() != null && !refused.getMessage().isEmpty()) return refused.getMessage(); // the host's browser is closed for now: its own words
        return AcpWording.BROWSER_TAKE_FAILED;
    }

    /** The user gives the page back, or the screen closes the panel, leaves the front or is destroyed. The release is idempotent on the host, so one is sent whenever a hold may exist. */
    private void giveBack() {
        boolean maybe = held || taking || holdingNow;
        holdGen++;
        held = false;
        taking = false;
        frameSyncedForHold = false;
        holdingNow = false;
        if (maybe && !loop.isShutdown()) {
            loop.execute(new Runnable() { @Override public void run() { quietly(); } });
        }
        renderControls();
    }

    /** A release whose failure is told only to a screen that is still there: the host takes the page back by itself when the lease ends. */
    private void quietly() {
        try {
            link.browserRelease(sessionId, clientId);
        } catch (AcpLink.Failure refused) {
            if (refused.status == 403) stopForGood(true);
            else if (refused.status != 404) postNote(AcpWording.BROWSER_RELEASE_FAILED);
        } catch (PhoneLink.NotPairedException unpaired) {
            stopForGood(true);
        } catch (IOException noAnswer) {
            postNote(AcpWording.BROWSER_RELEASE_FAILED);
        }
    }

    /** The host no longer has this phone as the holder. Any thread. */
    private void lostHold(final long myHoldGen) {
        if (myHoldGen != holdGen) return;
        holdGen++;
        holdingNow = false;
        main.post(new Runnable() { @Override public void run() {
            if (destroyed || !held) return;
            held = false;
            frameSyncedForHold = false;
            showNote(AcpWording.BROWSER_LOST, true, true);
            renderControls();
        } });
    }

    // --- inputs -------------------------------------------------------------------------------------------------------------------

    /** The user's touch on the picture. */
    private void touched(AcpBrowserPace.Action action, long frameVersion) {
        if (!held) {
            if (action.isTap() && !hintShown && !taking) { hintShown = true; showNote(AcpWording.BROWSER_HINT_TAP, false, true); }
            return;
        }
        if (!frameSyncedForHold || shownVersion == 0) return;
        if (action.isTap()) {
            send(AcpValues.object("type", "tap", "x", action.x, "y", action.y, "version", frameVersion), null, false);
        } else {
            send(AcpValues.object("type", "scroll", "x", action.x, "y", action.y, "dx", action.dx, "dy", action.dy), null, false);
        }
    }

    private void sendKey(String key) {
        if (!held || !frameSyncedForHold || shownVersion == 0) return;
        send(AcpValues.object("type", "key", "key", key), null, false);
    }

    /** The box's text goes in as text, then, when the user pressed Enter, the key Enter. The box is emptied first: its text is in no field of this class after this. */
    private void commit(boolean enter) {
        if (!held || !frameSyncedForHold || shownVersion == 0 || password) return;
        List<String> parts = AcpBrowserPace.chunks(field.getText().toString());
        field.setText("");
        if (parts.isEmpty() && !enter) return;
        send(null, parts, enter);
    }

    /** One input, or the pieces of a text and then Enter, in one request after another on the thread; {@code single} is null for a text. */
    private void send(final Map<String, Object> single, final List<String> texts, final boolean enter) {
        if (loop.isShutdown()) return;
        final long myOpenGen = openGen;
        final long myHoldGen = holdGen;
        loop.execute(new Runnable() { @Override public void run() {
            if (!holdingNow || myOpenGen != openGen || myHoldGen != holdGen || (texts != null && password)) return;
            try {
                if (single != null) link.browserInput(sessionId, clientId, single);
                if (texts != null) {
                    for (String piece : texts) {
                        if (!holdingNow || myOpenGen != openGen || myHoldGen != holdGen) return;
                        link.browserInput(sessionId, clientId, AcpValues.object("type", "text", "text", piece));
                    }
                    if (enter && holdingNow && myOpenGen == openGen && myHoldGen == holdGen) link.browserInput(sessionId, clientId, AcpValues.object("type", "key", "key", "Enter"));
                }
                if (myOpenGen == openGen) schedule(AcpBrowserPace.AFTER_INPUT_MILLIS);
            } catch (AcpLink.Failure refused) {
                if (myOpenGen != openGen) return;
                if (noPage(refused)) { waitForPage(myOpenGen); schedule(0); }
                else if (refused.status == 403) stopForGood(true);
                else if ("stale_frame".equals(refused.code)) {
                    version = 0;
                    schedule(0); // take a new picture; never repeat the input that was aimed at the old one
                    postNote(AcpWording.BROWSER_STALE);
                } else if (refused instanceof AcpLink.NotController || refused.status == 409 && "not_held".equals(refused.code) || refused.status == 404) lostHold(myHoldGen);
                else postNote(AcpWording.BROWSER_INPUT_FAILED);
            } catch (PhoneLink.NotPairedException unpaired) {
                if (myOpenGen == openGen) stopForGood(true);
            } catch (IOException noAnswer) {
                if (myOpenGen == openGen) postNote(AcpWording.BROWSER_INPUT_FAILED);
            }
        } });
    }

    private void postNote(final String words) {
        main.post(new Runnable() { @Override public void run() { if (!destroyed && open) showNote(words, true, true); } });
    }

    // --- drawing ------------------------------------------------------------------------------------------------------------------

    private void renderControls() {
        boolean mine = held;
        boolean inputReady = mine && frameSyncedForHold && shownVersion != 0;
        boolean hasPage = !browser.isEmpty() || shownVersion != 0;
        put(titleLine, hasPage ? AcpBrowserPace.cardTitle(lastUrl, lastTitle) : AcpWording.TILE_BROWSER);
        if (taking) put(stateLine, AcpWording.BROWSER_TAKING);
        else if (mine) put(stateLine, AcpWording.BROWSER_MINE);
        else if (AcpBrowserPace.heldBy(browser, clientId)) put(stateLine, AcpWording.BROWSER_OPEN); // this phone's hold, given back a moment ago
        else if (browser.isEmpty()) put(stateLine, AcpWording.BROWSER_WAITING);
        else put(stateLine, AcpBrowserPace.stateLine(browser, clientId));
        stateLine.setTextColor(mine ? Ui.ACCENT : Ui.MUTED);
        stateLine.setTypeface(null, mine ? android.graphics.Typeface.BOLD : android.graphics.Typeface.NORMAL);
        takeButton.setVisibility(mine || browser.isEmpty() ? GONE : VISIBLE);
        takeButton.setEnabled(shownVersion != 0 && !taking && !stopped && !AcpBrowserPace.heldByOther(browser, clientId));
        giveButton.setVisibility(mine ? VISIBLE : GONE);
        dock.setVisibility(inputReady ? VISIBLE : GONE);
        typeRow.setVisibility(inputReady ? VISIBLE : GONE);
        keyRow.setVisibility(inputReady ? VISIBLE : GONE);
        picture.setHeld(mine);
        boolean blocked = password;
        passwordBanner.setVisibility(inputReady && blocked ? VISIBLE : GONE);
        if ((!inputReady || blocked) && field.length() > 0) field.setText("");
        if (!inputReady) hideKeyboard();
        if (field.isEnabled() == blocked) {
            if (blocked) {
                hideKeyboard();
                field.clearFocus();
            }
            field.setEnabled(!blocked);
            field.setHint(blocked ? AcpWording.BROWSER_PASSWORD_BLOCKED : AcpWording.BROWSER_TYPE_HINT);
            field.setContentDescription(blocked ? AcpWording.BROWSER_PASSWORD_BLOCKED : AcpWording.BROWSER_TYPE_DESCRIPTION);
            enterButton.setEnabled(!blocked);
            backspaceButton.setEnabled(!blocked);
        }
    }

    /** Sets a line only when it changes: a picture comes every second, and a screen that is redrawn for nothing cannot be read by a test or a screen reader. */
    private static void put(TextView line, String words) {
        if (!words.contentEquals(line.getText())) line.setText(words);
    }

    private void showNote(String words, boolean bad, boolean timed) {
        if (clearNote != null) { main.removeCallbacks(clearNote); clearNote = null; }
        note.setText(words);
        note.setTextColor(bad ? Ui.BAD : Ui.MUTED);
        note.setVisibility(words.isEmpty() ? GONE : VISIBLE);
        if (timed) {
            clearNote = new Runnable() { @Override public void run() { clearNote = null; note.setVisibility(GONE); } };
            main.postDelayed(clearNote, 6000);
        }
    }

    private void clearNoteNow() {
        if (clearNote != null) { main.removeCallbacks(clearNote); clearNote = null; }
        note.setVisibility(GONE);
    }

    /** The page's picture: fitted whole inside its full-screen viewport (scaled down, never cropped, centred), with a frame around it while the user holds the page. */
    private final class Picture extends View {
        private Bitmap bitmap;
        private boolean heldNow;
        private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.ANTI_ALIAS_FLAG), edge = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF target = new RectF();
        private final float slop;
        private AcpBrowserPace.Gesture gesture;
        private long gestureVersion;

        Picture(Context context) {
            super(context);
            slop = ViewConfiguration.get(context).getScaledTouchSlop();
            setContentDescription(AcpWording.BROWSER_PICTURE); // the same words for every picture: a screen reader reads it once, not at each refresh
            setVisibility(GONE);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_YES);
            setBackgroundColor(Ui.TOOL_BG);
            edge.setStyle(Paint.Style.STROKE);
            edge.setStrokeWidth(Ui.dp(context, 3));
            edge.setColor(Ui.ACCENT);
        }

        void show(Bitmap next) {
            bitmap = next;
            setVisibility(VISIBLE);
            invalidate();
        }

        void clear() {
            if (getVisibility() == GONE) return;
            setVisibility(GONE);
            bitmap = null;
            gesture = null;
            invalidate();
        }

        void setHeld(boolean value) {
            if (value != heldNow) { heldNow = value; invalidate(); }
        }

        @Override protected void onDraw(Canvas canvas) {
            if (bitmap != null) {
                AcpBrowserPace.Fit fit = new AcpBrowserPace.Fit(getWidth(), getHeight(), bitmap.getWidth(), bitmap.getHeight());
                target.set(fit.left, fit.top, fit.left + fit.width, fit.top + fit.height);
                canvas.drawBitmap(bitmap, null, target, paint);
            }
            if (heldNow) {
                float half = edge.getStrokeWidth() / 2;
                canvas.drawRect(half, half, getWidth() - half, getHeight() - half, edge);
            }
        }

        @Override public boolean onTouchEvent(MotionEvent event) {
            if (bitmap == null) return false;
            AcpBrowserPace.Action action = null;
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    gestureVersion = shownVersion;
                    if (getParent() != null) getParent().requestDisallowInterceptTouchEvent(true); // a drag on the picture is the page's scroll, not the conversation's
                    gesture = new AcpBrowserPace.Gesture(new AcpBrowserPace.Fit(getWidth(), getHeight(), bitmap.getWidth(), bitmap.getHeight()), slop, AcpBrowserPace.SCROLL_MIN_MILLIS);
                    return gesture.down(event.getX(), event.getY(), event.getEventTime());
                case MotionEvent.ACTION_MOVE:
                    if (gesture != null) action = gesture.move(event.getX(), event.getY(), event.getEventTime());
                    break;
                case MotionEvent.ACTION_UP:
                    if (gesture != null) action = gesture.up(event.getX(), event.getY(), event.getEventTime());
                    gesture = null;
                    if (action != null && action.isTap()) performClick();
                    break;
                case MotionEvent.ACTION_CANCEL:
                    gesture = null;
                    return true;
                default:
                    return true;
            }
            if (action != null) touched(action, gestureVersion);
            return true;
        }

        @Override public boolean performClick() { return super.performClick(); }
    }
}
