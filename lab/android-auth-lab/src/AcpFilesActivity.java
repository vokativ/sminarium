package com.vokativ.phoneagent.authlab;

import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.InputType;
import android.text.TextUtils;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * What the agent left in the task's folder (design 24 November 2026 section 2.2, owner-approved mock-up "folders first, breadcrumbs, collapsed
 * generated/cache folders excluded from search until shown, task-wide search and type filters"). The host lists the folder as flat relative paths
 * (docs/ACP.md section 4, the list route); {@link AcpFolders} turns that into one folder at a time, folders first with their file counts, then files
 * newest first, with breadcrumbs, a type filter and a task-wide name search; {@link AcpPointed} puts what the agent named ("The agent pointed you to
 * these") and what changed this turn on top of the task's root. A row opens through {@link AcpOpen}; its menu saves, shares or mentions the file.
 * Opening a file counts as the user's own action on the session (it resets the time on the board).
 *
 * <p>A host without the list route (an older app, Linux mode) answers 404: then the screen is what it was, the host's tar stream
 * (docs/ACP.md section 4) kept in this app's cache while the screen is open, listed from its headers, one text file read out of it into memory, at most
 * 256 KiB; nothing is unpacked to disk and no name from the archive is used as a path.
 */
public final class AcpFilesActivity extends BackStepActivity {
    static final String EXTRA_MENTION = "mention", EXTRA_SIZE = "mention_size", EXTRA_OPEN = "open";
    /** The host's clock (seconds) when the turn began: the files changed since are "Changed this turn". Absent: no such section. */
    static final String EXTRA_SINCE = "changed_since";
    // The turn's last agent message and its links (resource_link, view_image, a saved picture) are not in the Intent: Binder's buffer is 1 MB for the process. Read from AcpApp.lastTurn.
    private static final long MAX_ARCHIVE = 32L << 20;
    private static final int PAGE_ROWS = 150, SEARCH_DELAY_MS = 200, PAGE_PAD_DP = 20, PICTURE_CELL_DP = 104, PICTURE_GAP_DP = 6;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private AcpThumbs thumbs;
    private final List<ThumbCell> thumbCells = new ArrayList<>();
    private String backend, id, workDir, shownWords;
    private TextView where;
    private LinearLayout controls, body;
    private ScrollView scroll;
    private HorizontalScrollView crumbScroll;
    private LinearLayout crumbs, chips;
    private EditText search;
    private TextView clear;
    private boolean destroyed;
    private Boolean padSent;

    // The list route's state.
    private AcpFolders.Listing files;
    private String dir = "", query = "";
    private int group = AcpFolders.ALL, shown = PAGE_ROWS;
    private boolean showGenerated, generatedLoaded;
    private String openAfterGenerated; // a link's file, opened once the list with the generated folders has come
    private List<AcpFolders.Item> pointed = Collections.emptyList();
    private Double since;
    private AcpPointed.Turn turn;
    private final Runnable searchNow = new Runnable() { @Override public void run() { if (!destroyed && files != null) { shown = PAGE_ROWS; render(); } } };

    // The tar fallback's state.
    private File archive;
    private AcpTar.Listing listing;
    private AcpTar.Entry open;
    private String openText;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        backend = getIntent().getStringExtra(AcpSessionActivity.EXTRA_BACKEND);
        id = getIntent().getStringExtra(AcpSessionActivity.EXTRA_ID);
        double turnStart = getIntent().getDoubleExtra(EXTRA_SINCE, Double.NaN);
        since = Double.isNaN(turnStart) ? null : Double.valueOf(turnStart);
        if (backend != null && id != null) turn = AcpApp.lastTurn(AcpRecords.key(backend, id));
        thumbs = new AcpThumbs(this, backend, id);
        LinearLayout page = Ui.column(this);
        int pad = Ui.dp(this, PAGE_PAD_DP);
        page.setPadding(pad, pad, pad, 0);
        TextView title = Ui.text(this, AcpFilesWording.TITLE, 24, Ui.TEXT, true);
        AcpViews.heading(title);
        page.addView(title);
        Map<String, Object> shownSnapshot = backend == null || id == null ? null : AcpApp.snapshot(AcpRecords.key(backend, id));
        workDir = shownSnapshot == null ? "" : AcpValues.str(shownSnapshot, "work_dir");
        where = Ui.text(this, "", Ui.SP_SECONDARY, Ui.LINK, false);
        if (!workDir.isEmpty()) { // where these files are, in the app's words; a tap shows the real path (R4-07)
            shownWords = AcpPaths.describe(workDir, workDir, id);
            if (shownWords == null) shownWords = workDir;
            where.setText(shownWords);
            where.setMinHeight(Ui.dp(this, Ui.TARGET));
            where.setGravity(Gravity.CENTER_VERTICAL);
            where.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { AcpViews.showRealPath(AcpFilesActivity.this, workDir, shownWords); } });
            page.addView(where);
        }
        controls = buildControls();
        controls.setVisibility(View.GONE);
        page.addView(controls);
        body = Ui.column(this);
        body.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
            @Override public void onLayoutChange(View view, int left, int top, int right, int bottom, int oldLeft, int oldTop, int oldRight, int oldBottom) { reflowIfWidthChanged(right - left); }
        });
        scroll = new ScrollView(this);
        scroll.addView(body);
        scroll.setOnScrollChangeListener(new View.OnScrollChangeListener() { @Override public void onScrollChange(View view, int x, int y, int oldX, int oldY) { refreshThumbs(); } });
        scroll.addOnLayoutChangeListener(new View.OnLayoutChangeListener() { // a window that grew taller (split screen) shows rows that no scroll brought in
            @Override public void onLayoutChange(View view, int left, int top, int right, int bottom, int oldLeft, int oldTop, int oldRight, int oldBottom) {
                if (bottom - top != oldBottom - oldTop) scroll.post(new Runnable() { @Override public void run() { refreshThumbs(); } });
            }
        });
        page.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        Ui.fitSystemBars(page);
        setContentView(page);
        int gap = Ui.dp(this, 8);
        body.setPadding(0, gap, 0, pad);
        body.addView(Ui.text(this, AcpWording.filesLoading(AcpApp.deviceName(this)), 16, Ui.MUTED, false));
        if (backend == null || id == null) { finish(); return; }
        worker.submit(new Runnable() { @Override public void run() { fetch(); } });
    }

    @Override protected void onDestroy() {
        destroyed = true;
        main.removeCallbacks(searchNow);
        thumbs.close();
        worker.shutdownNow();
        if (archive != null) archive.delete();
        super.onDestroy();
    }

    /** Back: out of a search, then up one folder, then out of the screen. In the tar fallback, from an open file to the list. */
    @Override protected void onBackStep() {
        if (files == null) { open = null; openText = null; renderTar(); return; }
        if (!query.trim().isEmpty()) { search.setText(""); query = ""; shown = PAGE_ROWS; render(); return; }
        String up = AcpFolders.Listing.up(dir);
        if (up != null) { dir = up; shown = PAGE_ROWS; render(); scroll.scrollTo(0, 0); }
    }

    // --- loading ---------------------------------------------------------------------------------------------------------------------------

    private void fetch() {
        Map<String, Object> reply = null;
        String problem = null;
        boolean gone = false, byRoute = false;
        try {
            reply = AcpApp.link(this, backend).listFiles(id, since, false);
        } catch (AcpLink.Failure refused) {
            if (refused.status != 404) { problem = AcpWording.filesFailed(AcpApp.deviceName(this)); byRoute = AcpMediaFetch.opensByRouteAfterListFailure(refused); }
            else if (!AcpFolders.routeMissing(refused.status, refused.body)) gone = true;
            // any other 404: a host without the list route (an older app, Linux mode), the tar stream below
        } catch (IOException failed) {
            problem = AcpWording.filesFailed(AcpApp.deviceName(this));
            byRoute = AcpMediaFetch.opensByRouteAfterListFailure(failed); // a refused pairing is not: it ends here
        }
        if (problem != null) {
            fail(problem);
            final String wanted = getIntent().getStringExtra(EXTRA_OPEN);
            if (byRoute && wanted != null) { // a link of the conversation: the list was busy or unreachable, the file route may not be
                final String path = AcpFolders.linkedPath(wanted);
                main.post(new Runnable() { @Override public void run() { if (!destroyed) openByRoute(path); } });
            }
            return;
        }
        if (gone) { fail(AcpFilesWording.gone(AcpApp.deviceName(this))); return; }
        if (reply == null) { fetchTar(); return; }
        final AcpFolders.Listing found = AcpFolders.Listing.parse(reply);
        // what the agent pointed to: matched here, off the main thread (the answer is the agent's text, bounded by AcpPointed.turn)
        final List<AcpFolders.Item> named = found.workDirExists && turn != null ? AcpPointed.pointed(found, workDir, turn.text, turn.links, since != null) : Collections.<AcpFolders.Item>emptyList();
        main.post(new Runnable() { @Override public void run() { if (!destroyed) startBrowse(found, named); } });
    }

    private void fail(final String message) {
        main.post(new Runnable() { @Override public void run() {
            if (destroyed) return;
            body.removeAllViews();
            body.addView(Ui.text(AcpFilesActivity.this, message, 16, Ui.BAD, false));
        } });
    }

    private void startBrowse(AcpFolders.Listing found, List<AcpFolders.Item> named) {
        files = found;
        if (!files.workDirExists) { body.removeAllViews(); body.addView(Ui.text(this, AcpFilesWording.gone(AcpApp.deviceName(this)), 16, Ui.BAD, false)); return; }
        pointed = named;
        controls.setVisibility(View.VISIBLE);
        String wanted = getIntent().getStringExtra(EXTRA_OPEN); // a link in the agent's message: open that file at once
        render();
        if (wanted != null) openLinked(AcpFolders.linkedPath(wanted));
    }

    /** A link in the agent's message: opens that file; a file the first list lacks because it lies under build/, dist/ and the like is asked for once with the generated folders. */
    private void openLinked(String wanted) {
        AcpFolders.Item hit = files.find(wanted);
        if (hit != null) { openItem(hit); return; }
        if (AcpFolders.askGeneratedForLink(files, wanted, generatedLoaded)) { openAfterGenerated = wanted; loadGenerated(); return; }
        openByRoute(wanted);
    }

    /**
     * No list holds the linked file (cut at a bound, deeper than the list goes, under a generated folder that did not come, or the list could not be had): the file route is asked for it
     * exactly (the transfer reads the declared length first and asks before a big one). The route's own refusal says it cannot be found; the screen never just stays on the list.
     */
    private void openByRoute(String wanted) {
        AcpOpen.open(this, backend, id, wanted, 0, AcpFileTypes.isSecretName(wanted));
    }

    private void loadGenerated() {
        body.removeAllViews();
        body.addView(Ui.text(this, AcpFilesWording.GENERATED_LOADING, 16, Ui.MUTED, false));
        worker.submit(new Runnable() { @Override public void run() {
            Map<String, Object> reply = null;
            try {
                reply = AcpApp.link(AcpFilesActivity.this, backend).listFiles(id, since, true);
            } catch (IOException failed) {
                reply = null;
            }
            final AcpFolders.Listing found = reply == null ? null : AcpFolders.Listing.parse(reply);
            main.post(new Runnable() { @Override public void run() {
                if (destroyed) return;
                if (found == null) Toast.makeText(AcpFilesActivity.this, AcpWording.filesFailed(AcpApp.deviceName(AcpFilesActivity.this)), Toast.LENGTH_LONG).show();
                else { // the list with the generated folders in it names none as hidden: keep the first reply's, so "Hide" can fold them and the dashed row comes back
                    files = new AcpFolders.Listing(found.now, found.workDirExists, found.truncated, found.all, files.hidden);
                    generatedLoaded = true;
                    showGenerated = true;
                }
                render();
                String wanted = openAfterGenerated; // the link that made this list necessary
                openAfterGenerated = null;
                if (wanted != null) {
                    AcpFolders.Item hit = found == null ? null : files.find(wanted);
                    if (hit != null) openItem(hit); else openByRoute(wanted);
                }
            } });
        } });
    }

    // --- the list ----------------------------------------------------------------------------------------------------------------------------

    private LinearLayout buildControls() {
        LinearLayout column = Ui.column(this);
        crumbScroll = new HorizontalScrollView(this);
        crumbScroll.setHorizontalScrollBarEnabled(false);
        crumbs = Ui.row(this);
        crumbScroll.addView(crumbs);
        column.addView(crumbScroll);
        LinearLayout box = Ui.row(this);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Ui.SURFACE);
        shape.setCornerRadius(Ui.dp(this, 24));
        shape.setStroke(Ui.dp(this, 1), Ui.BORDER_STRONG);
        box.setBackground(shape);
        search = new EditText(this);
        search.setHint(AcpFilesWording.SEARCH_HINT);
        search.setSingleLine(true);
        search.setInputType(InputType.TYPE_CLASS_TEXT);
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        search.setTextSize(Ui.SP_BODY);
        search.setTextColor(Ui.TEXT);
        search.setHintTextColor(Ui.MUTED);
        search.setBackground(null);
        search.setMinHeight(Ui.dp(this, Ui.TARGET));
        search.setPadding(Ui.dp(this, 16), 0, Ui.dp(this, 8), 0);
        search.setContentDescription(AcpFilesWording.SEARCH_HINT);
        search.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) { }
            @Override public void onTextChanged(CharSequence s, int start, int before, int count) { }
            @Override public void afterTextChanged(Editable s) {
                query = s.toString();
                clear.setVisibility(query.isEmpty() ? View.GONE : View.VISIBLE);
                main.removeCallbacks(searchNow);
                main.postDelayed(searchNow, SEARCH_DELAY_MS);
            }
        });
        search.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override public boolean onEditorAction(TextView view, int action, android.view.KeyEvent event) {
                InputMethodManager keyboard = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
                if (keyboard != null) keyboard.hideSoftInputFromWindow(view.getWindowToken(), 0);
                return true;
            }
        });
        box.addView(search, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        clear = Ui.text(this, "\u00d7", 22, Ui.MUTED, false);
        clear.setGravity(Gravity.CENTER);
        clear.setMinWidth(Ui.dp(this, Ui.TARGET));
        clear.setMinHeight(Ui.dp(this, Ui.TARGET));
        clear.setContentDescription(AcpFilesWording.CLEAR_SEARCH);
        clear.setVisibility(View.GONE);
        clear.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { clearSearch(); } });
        box.addView(clear);
        column.addView(box, Ui.wide(this, 2));
        HorizontalScrollView chipScroll = new HorizontalScrollView(this);
        chipScroll.setHorizontalScrollBarEnabled(false);
        chips = Ui.row(this);
        chipScroll.addView(chips);
        column.addView(chipScroll);
        return column;
    }

    private void clearSearch() {
        search.setText("");
        query = "";
        shown = PAGE_ROWS;
        main.removeCallbacks(searchNow);
        render();
    }

    private void renderCrumbs(boolean searching, boolean grid) {
        crumbs.removeAllViews();
        TextView home = Ui.text(this, AcpFilesWording.ROOT_ICON, 16, Ui.MUTED, false);
        home.setGravity(Gravity.CENTER_VERTICAL);
        home.setPadding(0, 0, Ui.dp(this, 6), 0);
        home.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        crumbs.addView(home, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, Ui.dp(this, Ui.TARGET)));
        List<AcpFolders.Crumb> parts = AcpFolders.Listing.crumbs(searching || grid ? "" : dir);
        for (int i = 0; i < parts.size(); i++) {
            final AcpFolders.Crumb part = parts.get(i);
            boolean last = i == parts.size() - 1;
            String name = part.name.isEmpty() ? AcpFilesWording.ROOT : part.name;
            if (i > 0) {
                TextView separator = Ui.text(this, AcpFilesWording.CRUMB_SEPARATOR, Ui.SP_SECONDARY, Ui.MUTED, false);
                separator.setGravity(Gravity.CENTER_VERTICAL);
                separator.setPadding(Ui.dp(this, 6), 0, Ui.dp(this, 6), 0);
                separator.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                crumbs.addView(separator, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, Ui.dp(this, Ui.TARGET)));
            }
            TextView view = Ui.text(this, name, 13, last && !searching ? Ui.TEXT : Ui.LINK, last && !searching);
            view.setSingleLine(true);
            view.setGravity(Gravity.CENTER_VERTICAL);
            if (last && !searching) {
                view.setPadding(Ui.dp(this, 8), 0, Ui.dp(this, 8), 0);
            } else {
                view.setPaintFlags(view.getPaintFlags() | Paint.UNDERLINE_TEXT_FLAG);
                view.setContentDescription(AcpFilesWording.crumbDescription(name));
                view.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) { goTo(part.path); } });
            }
            crumbs.addView(view, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, Ui.dp(this, Ui.TARGET)));
        }
        if (searching) {
            TextView scope = Ui.text(this, "  " + AcpFilesWording.SEARCH_SCOPE, 12, Ui.MUTED, false);
            scope.setGravity(Gravity.CENTER_VERTICAL);
            crumbs.addView(scope, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, Ui.dp(this, Ui.TARGET)));
        }
        crumbScroll.post(new Runnable() { @Override public void run() { crumbScroll.fullScroll(View.FOCUS_RIGHT); } });
    }

    private void goTo(String path) {
        dir = path;
        shown = PAGE_ROWS;
        render();
        scroll.scrollTo(0, 0);
    }

    private void renderChips() {
        chips.removeAllViews();
        for (int g = AcpFolders.ALL; g <= AcpFolders.OTHER; g++) {
            final int chosen = g;
            boolean on = g == group;
            TextView chip = Ui.text(this, AcpFilesWording.group(g), 13, on ? Ui.ON_ACCENT : Ui.TEXT, on);
            chip.setGravity(Gravity.CENTER);
            chip.setSelected(on);
            GradientDrawable shape = new GradientDrawable();
            shape.setColor(on ? Ui.ACCENT : Ui.SURFACE);
            shape.setCornerRadius(Ui.dp(this, 16));
            shape.setStroke(Ui.dp(this, 1), on ? Ui.ACCENT : Ui.BORDER_STRONG);
            chip.setBackground(new InsetDrawable(shape, 0, Ui.dp(this, 8), 0, Ui.dp(this, 8)));
            chip.setMinHeight(Ui.dp(this, Ui.TARGET));
            chip.setPadding(Ui.dp(this, 14), 0, Ui.dp(this, 14), 0);
            chip.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { group = chosen; shown = PAGE_ROWS; render(); } });
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            params.rightMargin = Ui.dp(this, 2);
            chips.addView(chip, params);
        }
    }

    private void render() {
        body.removeAllViews();
        final boolean searching = !query.trim().isEmpty();
        final boolean grid = !searching && group == AcpFolders.PICTURES; // the Pictures chip with no search: every picture of the task as a grid, whatever folder is open
        thumbs.cancelQueued();
        thumbCells.clear();
        backStep(searching || (!dir.isEmpty() && !grid));
        renderCrumbs(searching, grid);
        renderChips();
        int total = files.count(showGenerated);
        where.setText(shownWords == null ? AcpFilesWording.count(total) : AcpFilesWording.subtitle(shownWords, total));
        List<AcpFolders.Hidden> hidden = files.hiddenIn(searching || grid ? "" : dir);
        boolean hasGenerated = false;
        for (AcpFolders.Item item : files.all) if (item.generated) { hasGenerated = true; break; }
        if (grid) {
            List<AcpFolders.PictureGroup> groups = files.pictureGroups(showGenerated);
            if (groups.isEmpty()) { renderEmpty(total, hidden); return; }
            if (!showGenerated && !hidden.isEmpty()) body.addView(generatedRow(hidden));
            addPictures(groups);
            scroll.post(new Runnable() { @Override public void run() { refreshThumbs(); } });
            if (showGenerated && hasGenerated) body.addView(hideGeneratedRow());
            if (files.truncated) body.addView(Ui.text(this, AcpFilesWording.TRUNCATED, 13, Ui.MUTED, false), Ui.wide(this, 12));
            return;
        }
        AcpFolders.Page page = files.view(dir, group, query, showGenerated);
        if (searching) {
            if (page.files.isEmpty()) { renderNoMatch(total, hidden); return; }
            body.addView(section(AcpFilesWording.matches(page.files.size(), group), group == AcpFolders.ALL ? "" : AcpFilesWording.ORDER_NEWEST));
            addFiles(page.files, true);
        } else {
            boolean top = dir.isEmpty() && group == AcpFolders.ALL;
            if (top) renderTop();
            if (page.empty()) { renderEmpty(total, hidden); return; }
            body.addView(section(top ? AcpFilesWording.BROWSE : AcpFilesWording.IN_FOLDER, AcpFilesWording.ORDER_NOTE));
            for (final AcpFolders.Folder folder : page.folders) body.addView(folderRow(folder));
            if (!showGenerated && !hidden.isEmpty()) body.addView(generatedRow(hidden));
            addFiles(page.files, false);
            if (showGenerated && hasGenerated) body.addView(hideGeneratedRow());
        }
        if (files.truncated) body.addView(Ui.text(this, AcpFilesWording.TRUNCATED, 13, Ui.MUTED, false), Ui.wide(this, 12));
    }

    /** "The agent pointed you to these" and "Changed this turn", at the task's root only. */
    private void renderTop() {
        if (!pointed.isEmpty()) {
            body.addView(section(AcpFilesWording.POINTED, ""));
            for (AcpFolders.Item item : pointed) body.addView(fileRow(item, true, false));
        }
        AcpPointed.Changed changed = AcpPointed.changed(files, pointed, AcpPointed.CHANGED_LINE);
        if (!changed.shown.isEmpty()) {
            body.addView(section(AcpFilesWording.CHANGED, changed.more > 0 ? AcpFilesWording.more(changed.more) : ""));
            body.addView(AcpChangedLine.chips(this, new AcpPointed.Changed(changed.shown, 0), new AcpChangedLine.Listener() {
                @Override public void open(AcpFolders.Item item) { openItem(item); }
                @Override public void more() { }
            }));
        }
    }

    private void addFiles(List<AcpFolders.Item> list, boolean inSearch) {
        int count = Math.min(shown, list.size());
        for (int i = 0; i < count; i++) body.addView(fileRow(list.get(i), false, inSearch));
        if (list.size() > count) {
            body.addView(Ui.button(this, Ui.Kind.TONAL, AcpFilesWording.showMore(list.size() - count), new View.OnClickListener() {
                @Override public void onClick(View view) { shown += PAGE_ROWS; render(); }
            }), Ui.wide(this, 8));
        }
    }

    /**
     * The Pictures chip: one heading per folder (the folder's path, "This task (top level)" for the root, and its picture count), then that folder's pictures as square previews in rows. The page's
     * limit counts pictures over all folders; "Show more" adds the next ones.
     */
    private void addPictures(List<AcpFolders.PictureGroup> groups) {
        int total = 0;
        for (AcpFolders.PictureGroup one : groups) total += one.items.size();
        int gap = Ui.dp(this, PICTURE_GAP_DP);
        int measured = body.getWidth(); // the list's own width: what is left of the screen after the page's padding, the bars and a cut-out
        int available = measured > 0 ? measured : getResources().getDisplayMetrics().widthPixels - 2 * Ui.dp(this, PAGE_PAD_DP);
        gridWidth = available;
        int columns = Math.max(2, available / Ui.dp(this, PICTURE_CELL_DP));
        int cell = Math.max(1, (available - gap * (columns - 1)) / columns);
        int left = Math.min(shown, total);
        for (AcpFolders.PictureGroup one : groups) {
            if (left <= 0) break;
            body.addView(section(AcpFilesWording.parentLine(one.folder), AcpFilesWording.count(one.items.size())));
            int count = Math.min(left, one.items.size());
            LinearLayout line = null;
            for (int i = 0; i < count; i++) {
                if (i % columns == 0) {
                    line = Ui.row(this);
                    LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                    if (i > 0) rowParams.topMargin = gap;
                    body.addView(line, rowParams);
                }
                LinearLayout.LayoutParams cellParams = new LinearLayout.LayoutParams(cell, cell);
                if (i % columns != 0) cellParams.leftMargin = gap;
                line.addView(pictureCell(one.items.get(i), cell), cellParams);
            }
            left -= count;
        }
        if (total > Math.min(shown, total)) {
            body.addView(Ui.button(this, Ui.Kind.TONAL, AcpFilesWording.showMore(total - Math.min(shown, total)), new View.OnClickListener() {
                @Override public void onClick(View view) { shown += PAGE_ROWS; render(); }
            }), Ui.wide(this, 8));
        }
    }

    /** One square of the grid: the picture's preview (centre-cropped) once it is read, its file-type tile when it cannot be previewed; a tap opens it, a long press is its menu. */
    private View pictureCell(final AcpFolders.Item item, final int cell) {
        final FrameLayout box = new FrameLayout(this);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Ui.SURFACE);
        shape.setCornerRadius(Ui.dp(this, 8));
        box.setBackground(shape);
        box.setClipToOutline(true);
        box.setForeground(Ui.ripple(this));
        box.setContentDescription(AcpFilesWording.rowDescription(item.name, item.size, files.now, item.mtime, item.secret, item.changed));
        box.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { openItem(item); } });
        box.setOnLongClickListener(new View.OnLongClickListener() { @Override public boolean onLongClick(View view) { menu(box, item); return true; } });
        thumbCells.add(new ThumbCell(box, item, cell)); // its picture is read only while the square is on or near the screen (refreshThumbs)
        return box;
    }

    /** A preview square of the Pictures grid and what it holds now: the picture while it is on or near the screen, nothing (the plain square) when it is far off, its type tile when it cannot be previewed. */
    private static final class ThumbCell {
        final FrameLayout box;
        final AcpFolders.Item item;
        final int size;
        ImageView image;
        boolean asked, tiled;
        volatile boolean near;

        ThumbCell(FrameLayout box, AcpFolders.Item item, int size) { this.box = box; this.item = item; this.size = size; }
    }

    /** True from the moment the screen is left for another (a picture opened, the phone's home): no preview is read for a screen nobody looks at. */
    private boolean stopped;

    @Override protected void onStop() {
        stopped = true;
        main.removeCallbacks(pairingWatch);
        thumbs.cancelQueued();
        for (ThumbCell one : thumbCells) one.near = false; // a request still queued is dropped when its turn comes (and the cell told); one already running finishes and is not asked twice
        super.onStop();
    }

    /** An idle grid still notices a pairing that ended: every few seconds the squares are looked at again (a preview that may no longer be shown is let go). */
    private final Runnable pairingWatch = new Runnable() { @Override public void run() {
        if (destroyed || stopped) return;
        refreshThumbs();
        main.postDelayed(this, 2000);
    } };

    @Override protected void onStart() {
        super.onStart();
        stopped = false;
        main.removeCallbacks(pairingWatch);
        main.postDelayed(pairingWatch, 2000);
        scroll.post(new Runnable() { @Override public void run() { refreshThumbs(); } });
    }

    /**
     * Loads the previews of the squares within half a screen above and one and a half below the visible part, and lets go of the others: the screen holds at most about three screens of
     * decoded pictures however many pictures the task has. Called after a drawing, on every scroll and when the list's height changes.
     */
    private void refreshThumbs() {
        if (destroyed || thumbCells.isEmpty()) return;
        int[] where = new int[2], at = new int[2];
        scroll.getLocationOnScreen(where);
        int top = where[1], height = scroll.getHeight();
        for (final ThumbCell one : new ArrayList<>(thumbCells)) {
            if (!thumbs.wanted(one.item)) {
                if (one.image != null) { one.box.removeView(one.image); one.image = null; } // a preview that may no longer be shown (the pairing ended): let go of it
                if (!one.tiled) { one.tiled = true; addTile(one.box, one.item, one.size); }
                continue;
            }
            one.box.getLocationOnScreen(at);
            boolean near = !stopped && at[1] + one.size > top - height / 2 && at[1] < top + height + height / 2;
            one.near = near; // read by the worker: a request for a square that is no longer near is dropped before anything is fetched
            if (near && one.image == null && !one.asked) {
                one.asked = true;
                thumbs.load(one.item, one.size, new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return one.near; } }, new AcpThumbs.Done() {
                    @Override public void done(Bitmap bitmap) {
                        one.asked = false;
                        if (destroyed || !thumbCells.contains(one) || one.image != null || !one.near) return; // scrolled away while it was read: not attached (the next pass asks again when it is near)
                        if (bitmap == null) { refreshThumbs(); return; } // the tile is drawn by the pass that finds it unwanted
                        ImageView image = new ImageView(AcpFilesActivity.this);
                        image.setScaleType(ImageView.ScaleType.CENTER_CROP);
                        image.setImageBitmap(bitmap);
                        image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                        one.image = image;
                        one.box.addView(image, 0, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                    }
                });
            } else if (!near && one.image != null) {
                one.box.removeView(one.image);
                one.image = null;
            }
        }
    }

    /** The width the grid's squares were sized for; a layout of the list at another width (a turn of the phone, a bar or a cut-out appearing) makes the grid again. */
    private int gridWidth;

    private void reflowIfWidthChanged(int width) {
        if (destroyed || files == null || gridWidth <= 0 || width <= 0 || width == gridWidth || group != AcpFolders.PICTURES || !query.trim().isEmpty()) return;
        gridWidth = width;
        main.post(new Runnable() { @Override public void run() { if (!destroyed) render(); } });
    }

    private void addTile(FrameLayout box, AcpFolders.Item item, int cellPx) {
        int tileDp = Math.max(24, Math.round(cellPx / getResources().getDisplayMetrics().density / 2));
        box.addView(AcpIcons.tile(this, item.name, tileDp, AcpChangedLine.tint(item.name)), 0, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER));
    }

    private void renderEmpty(int total, List<AcpFolders.Hidden> hidden) {
        if (group != AcpFolders.ALL && total > 0) {
            card(AcpFilesWording.noneOfType(group), "", AcpFilesWording.group(AcpFolders.ALL), new Runnable() {
                @Override public void run() { group = AcpFolders.ALL; render(); }
            }, null, null);
            return;
        }
        String up = AcpFolders.Listing.up(dir);
        String help = !hidden.isEmpty() && !showGenerated ? AcpFilesWording.onlyGenerated(files.hiddenFiles(dir)) : dir.isEmpty() ? AcpFilesWording.EMPTY_TASK_HELP : "";
        Runnable showHidden = hidden.isEmpty() || showGenerated ? null : new Runnable() { @Override public void run() { showGenerated(); } };
        Runnable upNow = up == null ? null : new Runnable() { @Override public void run() { onBackStep(); } };
        card(dir.isEmpty() ? AcpFilesWording.EMPTY_TASK : AcpFilesWording.EMPTY_FOLDER, help, showHidden == null ? null : AcpFilesWording.SHOW_GENERATED, showHidden,
            upNow == null ? null : AcpFilesWording.upTo(up.isEmpty() ? AcpFilesWording.ROOT : AcpFolders.nameOf(up)), upNow);
    }

    private void renderNoMatch(int total, List<AcpFolders.Hidden> hidden) {
        Runnable all = group == AcpFolders.ALL ? null : new Runnable() { @Override public void run() { group = AcpFolders.ALL; render(); } };
        card(AcpFilesWording.noMatch(query, group), AcpFilesWording.noMatchHelp(total) + (hidden.isEmpty() || showGenerated ? "" : " " + AcpFilesWording.generatedNotSearched()),
            all == null ? AcpFilesWording.CLEAR_SEARCH : AcpFilesWording.SEARCH_ALL_TYPES, all == null ? new Runnable() { @Override public void run() { clearSearch(); } } : all,
            all == null ? null : AcpFilesWording.CLEAR_SEARCH, all == null ? null : new Runnable() { @Override public void run() { clearSearch(); } });
    }

    /** A centred card: a title, a sentence and up to two buttons (the first one filled). */
    private void card(String title, String help, String first, final Runnable onFirst, String second, final Runnable onSecond) {
        LinearLayout box = Ui.card(this);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        TextView heading = Ui.text(this, title, 16, Ui.TEXT, true);
        heading.setGravity(Gravity.CENTER);
        box.addView(heading);
        if (!help.isEmpty()) {
            TextView note = Ui.text(this, help, Ui.SP_SECONDARY, Ui.MUTED, false);
            note.setGravity(Gravity.CENTER);
            box.addView(note, Ui.wide(this, 4));
        }
        if (first != null) box.addView(Ui.button(this, Ui.Kind.PRIMARY, first, new View.OnClickListener() { @Override public void onClick(View v) { onFirst.run(); } }), Ui.wide(this, 12));
        if (second != null) box.addView(Ui.button(this, Ui.Kind.TONAL, second, new View.OnClickListener() { @Override public void onClick(View v) { onSecond.run(); } }), Ui.wide(this, 8));
        body.addView(box, Ui.wide(this, 12));
    }

    private View section(String left, String right) {
        LinearLayout row = Ui.row(this);
        TextView name = Ui.text(this, left.toUpperCase(java.util.Locale.ROOT), 11, Ui.MUTED, true);
        AcpViews.heading(name);
        row.addView(name, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (!right.isEmpty()) row.addView(Ui.text(this, right, 11, Ui.MUTED, false));
        row.setPadding(0, Ui.dp(this, 14), 0, Ui.dp(this, 4));
        return row;
    }

    private View folderRow(final AcpFolders.Folder folder) {
        LinearLayout row = Ui.row(this);
        row.setMinimumHeight(Ui.dp(this, 56));
        row.setBackground(Ui.ripple(this));
        row.setClickable(true);
        row.setContentDescription(AcpFilesWording.folderDescription(folder.name, folder.files));
        View icon = new FolderIcon(this);
        LinearLayout.LayoutParams iconParams = new LinearLayout.LayoutParams(Ui.dp(this, 40), Ui.dp(this, 40));
        iconParams.rightMargin = Ui.dp(this, 12);
        row.addView(icon, iconParams);
        LinearLayout text = Ui.column(this);
        TextView name = Ui.text(this, AcpFileTypes.cleanName(folder.name), Ui.SP_SECONDARY, Ui.TEXT, true);
        name.setSingleLine(true);
        name.setEllipsize(TextUtils.TruncateAt.END);
        text.addView(name);
        text.addView(Ui.text(this, AcpFilesWording.count(folder.files), 12, Ui.MUTED, false));
        row.addView(text, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView chevron = Ui.text(this, "\u203a", 22, Ui.MUTED, false);
        chevron.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        row.addView(chevron);
        row.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { goTo(folder.path); } });
        return row;
    }

    private View generatedRow(List<AcpFolders.Hidden> hidden) {
        LinearLayout box = Ui.column(this);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Color.TRANSPARENT);
        shape.setCornerRadius(Ui.dp(this, 12));
        shape.setStroke(Ui.dp(this, 2), Ui.BORDER_STRONG, Ui.dp(this, 6), Ui.dp(this, 4));
        box.setBackground(shape);
        box.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        int pad = Ui.dp(this, 12);
        box.setPadding(pad, Ui.dp(this, 8), pad, Ui.dp(this, 8));
        box.setClickable(true);
        box.addView(Ui.text(this, AcpFilesWording.SHOW_GENERATED, Ui.SP_SECONDARY, Ui.LINK, true));
        box.addView(Ui.text(this, AcpFilesWording.generatedNames(hidden), 12, Ui.MUTED, false));
        box.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { showGenerated(); } });
        LinearLayout.LayoutParams params = Ui.wide(this, 8);
        params.bottomMargin = Ui.dp(this, 8);
        box.setLayoutParams(params);
        return box;
    }

    private View hideGeneratedRow() {
        Button hide = Ui.button(this, Ui.Kind.TEXT_ONLY, AcpFilesWording.HIDE_GENERATED, new View.OnClickListener() {
            @Override public void onClick(View view) { showGenerated = false; shown = PAGE_ROWS; render(); }
        });
        hide.setLayoutParams(Ui.wide(this, 8));
        return hide;
    }

    private void showGenerated() {
        if (generatedLoaded) { showGenerated = true; render(); } else loadGenerated();
    }

    private boolean sentPad() {
        if (padSent == null) padSent = backend != null && id != null && AcpApp.records(this).pad(AcpRecords.key(backend, id)) != null;
        return padSent;
    }

    /** One file: its type tile, name (with "changed"), size and age, a note for a file that may hold a secret, and the menu. */
    private View fileRow(final AcpFolders.Item item, boolean pointedRow, boolean inSearch) {
        final LinearLayout row = Ui.row(this);
        row.setMinimumHeight(Ui.dp(this, 56));
        row.setClickable(true);
        row.setBackground(pointedRow ? new android.graphics.drawable.RippleDrawable(android.content.res.ColorStateList.valueOf(Color.argb(0x30, 0x24, 0x25, 0x1f)),
            new android.graphics.drawable.ColorDrawable(Ui.USER_BG), null) : Ui.ripple(this));
        row.setContentDescription(AcpFilesWording.rowDescription(item.name, item.size, files.now, item.mtime, item.secret, item.changed));
        LinearLayout.LayoutParams tileParams = new LinearLayout.LayoutParams(Ui.dp(this, 40), Ui.dp(this, 40));
        tileParams.rightMargin = Ui.dp(this, 12);
        row.addView(AcpIcons.tile(this, item.name, 40, AcpChangedLine.tint(item.name)), tileParams);
        LinearLayout text = Ui.column(this);
        LinearLayout top = Ui.row(this);
        TextView name = Ui.text(this, AcpFileTypes.cleanName(item.name), Ui.SP_SECONDARY, Ui.TEXT, true);
        name.setSingleLine(true);
        name.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        top.addView(name, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        if (item.changed) {
            TextView badge = Ui.text(this, AcpFilesWording.CHANGED_TAG, 10, Ui.NEEDS_WORD, true);
            GradientDrawable shape = new GradientDrawable();
            shape.setColor(Ui.NEEDS_TINT);
            shape.setCornerRadius(Ui.dp(this, 8));
            shape.setStroke(Ui.dp(this, 1), Ui.NEEDS_BAND);
            badge.setBackground(shape);
            badge.setPadding(Ui.dp(this, 5), 0, Ui.dp(this, 5), 0);
            LinearLayout.LayoutParams badgeParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            badgeParams.leftMargin = Ui.dp(this, 6);
            top.addView(badge, badgeParams);
        }
        text.addView(top);
        TextView meta = Ui.text(this, inSearch ? AcpFilesWording.metaInSearch(item.parent, item.size, files.now, item.mtime) : AcpFilesWording.meta(item.size, files.now, item.mtime), 12, Ui.MUTED, false);
        meta.setSingleLine(true);
        meta.setEllipsize(TextUtils.TruncateAt.END);
        text.addView(meta);
        if (item.secret) text.addView(Ui.text(this, AcpFilesWording.SECRET, 12, Ui.DIDNT_WORD, true));
        if (item.path.equals(Preferences.FILE_NAME) && sentPad()) text.addView(Ui.text(this, AcpWording.PAD_FILE_HELP, 12, Ui.MUTED, false)); // the file the phone wrote at the start
        row.addView(text, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        if (pointedRow) {
            TextView star = Ui.text(this, AcpFilesWording.POINTED_OPEN, 12, Ui.ACCENT, true);
            star.setPadding(Ui.dp(this, 6), 0, 0, 0);
            row.addView(star);
        } else if (!AcpFileTypes.inApp(item.name) && AcpFileTypes.isOpenable(item.name)) {
            TextView other = Ui.text(this, AcpFilesWording.OTHER_APP, 11, Ui.MUTED, false);
            other.setPadding(Ui.dp(this, 6), 0, 0, 0);
            row.addView(other);
        }
        TextView dots = Ui.text(this, "\u22ee", 20, Ui.MUTED, true);
        dots.setGravity(Gravity.CENTER);
        dots.setMinWidth(Ui.dp(this, Ui.TARGET));
        dots.setMinHeight(Ui.dp(this, Ui.TARGET));
        dots.setContentDescription(AcpFilesWording.ROW_MENU);
        dots.setClickable(true);
        dots.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { menu(view, item); } });
        row.addView(dots);
        row.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { openItem(item); } });
        row.setOnLongClickListener(new View.OnLongClickListener() { @Override public boolean onLongClick(View view) { menu(row, item); return true; } });
        return row;
    }

    private void acted() { AcpApp.records(this).acted(AcpRecords.key(backend, id), System.currentTimeMillis()); }

    private void openItem(AcpFolders.Item item) {
        acted();
        AcpOpen.open(this, backend, id, item.path, item.size, item.secret);
    }

    private void menu(View anchor, final AcpFolders.Item item) {
        PopupMenu menu = new PopupMenu(this, anchor);
        if (!AcpFileTypes.isExecutable(item.name)) menu.getMenu().add(0, 1, 0, AcpFilesWording.MENU_OPEN);
        menu.getMenu().add(0, 2, 1, AcpFilesWording.MENU_SAVE);
        menu.getMenu().add(0, 3, 2, AcpFilesWording.MENU_SHARE);
        menu.getMenu().add(0, 4, 3, AcpFilesWording.MENU_MENTION);
        menu.getMenu().add(0, 5, 4, AcpFilesWording.MENU_COPY_NAME);
        menu.setOnMenuItemClickListener(new PopupMenu.OnMenuItemClickListener() {
            @Override public boolean onMenuItemClick(android.view.MenuItem choice) {
                switch (choice.getItemId()) {
                    case 1: openItem(item); return true;
                    case 2: acted(); AcpOpen.save(AcpFilesActivity.this, backend, id, item.path, item.size, item.secret); return true;
                    case 3: acted(); AcpOpen.share(AcpFilesActivity.this, backend, id, item.path, item.size, item.secret); return true;
                    case 4: mention(item.path, item.size); return true;
                    case 5:
                        AcpViews.copy(AcpFilesActivity.this, AcpFileTypes.cleanName(item.name));
                        Toast.makeText(AcpFilesActivity.this, AcpFilesWording.NAME_COPIED, Toast.LENGTH_SHORT).show();
                        return true;
                    default: return false;
                }
            }
        });
        menu.show();
    }

    private void mention(String name, long size) {
        setResult(RESULT_OK, new Intent().putExtra(EXTRA_MENTION, name).putExtra(EXTRA_SIZE, size)); // the session screen adds it to the next message
        finish();
    }

    /** A folder drawn with two shapes (decoration only). */
    private static final class FolderIcon extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF rect = new RectF();

        FolderIcon(android.content.Context context) {
            super(context);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        @Override protected void onDraw(Canvas canvas) {
            float w = getWidth(), h = getHeight(), r = w * 0.1f;
            paint.setColor(Color.rgb(0xc9, 0x9a, 0x3e));
            rect.set(w * 0.06f, h * 0.2f, w * 0.46f, h * 0.45f);
            canvas.drawRoundRect(rect, r, r, paint);
            rect.set(w * 0.06f, h * 0.3f, w * 0.94f, h * 0.8f);
            canvas.drawRoundRect(rect, r, r, paint);
            paint.setColor(Color.rgb(0xe8, 0xc2, 0x6a));
            rect.set(w * 0.06f, h * 0.38f, w * 0.94f, h * 0.8f);
            canvas.drawRoundRect(rect, r, r, paint);
        }
    }

    // --- the tar fallback (a host without the list route) --------------------------------------------------------------------------------------

    private void fetchTar() {
        String problem = null;
        File file = new File(getCacheDir(), "acp-files-" + System.nanoTime() + ".tar");
        final boolean[] capped = {false};
        try {
            AcpLink acp = AcpApp.link(this, backend);
            OutputStream sink = new CappedOutput(new FileOutputStream(file), MAX_ARCHIVE, capped);
            int status;
            try {
                status = acp.files(id, sink);
            } finally {
                sink.close();
            }
            if (status != 200) problem = AcpWording.filesFailed(AcpApp.deviceName(this));
            else archive = file;
        } catch (PhoneLink.DownloadException local) {
            problem = capped[0] ? AcpWording.FILES_TOO_LARGE : AcpWording.filesFailed(AcpApp.deviceName(this));
        } catch (IOException failed) {
            problem = capped[0] ? AcpWording.FILES_TOO_LARGE : AcpWording.filesFailed(AcpApp.deviceName(this));
        }
        AcpTar.Listing found = null;
        if (problem == null) {
            try { found = AcpTar.list(file); } catch (IOException damaged) { problem = AcpWording.FILES_DAMAGED; }
        }
        if (problem != null) file.delete();
        final String shownProblem = problem;
        final AcpTar.Listing result = found;
        main.post(new Runnable() { @Override public void run() {
            if (destroyed) return;
            listing = result;
            if (shownProblem != null) { body.removeAllViews(); body.addView(Ui.text(AcpFilesActivity.this, shownProblem, 16, Ui.BAD, false)); return; }
            String wanted = getIntent().getStringExtra(EXTRA_OPEN); // a link in the agent's message: open that file at once
            if (wanted != null && listing != null) for (AcpTar.Entry entry : listing.entries) if (!entry.directory && entry.name.equals(wanted)) { read(entry); return; }
            renderTar();
        } });
    }

    private void renderTar() {
        body.removeAllViews();
        if (open != null) { renderFile(); return; }
        backStep(false);
        List<AcpTar.Entry> entries = new ArrayList<>();
        for (AcpTar.Entry entry : listing.entries) if (!entry.directory) entries.add(entry);
        Collections.sort(entries, new Comparator<AcpTar.Entry>() { @Override public int compare(AcpTar.Entry a, AcpTar.Entry b) { return a.name.compareToIgnoreCase(b.name); } });
        if (entries.isEmpty()) body.addView(Ui.text(this, AcpWording.FILES_NONE, 16, Ui.TEXT, false));
        for (final AcpTar.Entry entry : entries) {
            Button row = Ui.button(this, Ui.Kind.TONAL, entry.name + "\n" + AcpWording.size(entry.size), new View.OnClickListener() { @Override public void onClick(View view) { read(entry); } });
            row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            row.setContentDescription(AcpWording.fileDescription(entry.name, entry.size));
            body.addView(row, Ui.wide(this, 4));
            if (sentPad() && (entry.name.equals(Preferences.FILE_NAME) || entry.name.equals("./" + Preferences.FILE_NAME))) body.addView(Ui.text(this, AcpWording.PAD_FILE_HELP, 13, Ui.MUTED, false), Ui.wide(this, 2)); // the file the phone wrote at the start
        }
        if (!listing.complete) body.addView(Ui.text(this, AcpWording.FILES_INCOMPLETE, 13, Ui.MUTED, false), Ui.wide(this, 12));
        if (listing.truncatedList) body.addView(Ui.text(this, AcpWording.FILES_TOO_MANY, 13, Ui.MUTED, false), Ui.wide(this, 4));
    }

    private void read(final AcpTar.Entry entry) {
        acted();
        open = entry;
        openText = null;
        worker.submit(new Runnable() { @Override public void run() {
            String text = null;
            try {
                byte[] data = AcpTar.read(archive, entry, AcpTar.MAX_TEXT);
                if (AcpTar.looksLikeText(data)) text = new String(data, StandardCharsets.UTF_8);
            } catch (IOException unreadable) {
                text = null;
            }
            final String shownText = text;
            main.post(new Runnable() { @Override public void run() { if (!destroyed && open == entry) { openText = shownText == null ? "" : shownText; renderFileNow(shownText != null); } } });
        } });
        renderFile();
    }

    private void renderFile() {
        body.removeAllViews();
        backStep(true); // an open file: Back is the list
        body.addView(Ui.text(this, open.name, 16, Ui.TEXT, true));
        if (openText == null) body.addView(Ui.text(this, AcpWording.filesLoading(AcpApp.deviceName(this)), 14, Ui.MUTED, false), Ui.wide(this, 8));
    }

    private void renderFileNow(boolean isText) {
        renderFile();
        final AcpTar.Entry mentioned = open;
        body.addView(Ui.button(this, Ui.Kind.PRIMARY, AcpWording.MENTION, new View.OnClickListener() {
            @Override public void onClick(View view) { mention(mentioned.name, mentioned.size); }
        }), Ui.wide(this, 4));
        body.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.BACK_TO_FILES, new View.OnClickListener() { @Override public void onClick(View view) { open = null; openText = null; renderTar(); } }), Ui.wide(this, 4));
        if (!isText) { body.addView(Ui.text(this, AcpWording.FILE_NOT_TEXT, 15, Ui.TEXT, false), Ui.wide(this, 8)); return; }
        if (open.size > AcpTar.MAX_TEXT) body.addView(Ui.text(this, AcpWording.fileCut(open.size), 13, Ui.MUTED, false), Ui.wide(this, 8));
        HorizontalScrollView sideways = new HorizontalScrollView(this);
        TextView text = AcpViews.mono(this, openText, 13, Ui.TEXT);
        text.setTextIsSelectable(true);
        sideways.addView(text);
        body.addView(sideways, Ui.wide(this, 8));
        final String all = openText;
        body.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.COPY_FILE, new View.OnClickListener() { @Override public void onClick(View view) { AcpViews.copy(AcpFilesActivity.this, all); } }), Ui.wide(this, 8));
    }

    /** A sink that fails once it would hold more than {@code limit} bytes (the archive is made by an agent: its size is not trusted). */
    private static final class CappedOutput extends OutputStream {
        private final OutputStream out;
        private final long limit;
        private final boolean[] flag;
        private long written;

        CappedOutput(OutputStream out, long limit, boolean[] flag) { this.out = out; this.limit = limit; this.flag = flag; }

        @Override public void write(int b) throws IOException { write(new byte[] {(byte) b}, 0, 1); }

        @Override public void write(byte[] data, int from, int length) throws IOException {
            written += length;
            if (written > limit) { flag[0] = true; throw new IOException("the files are too large"); }
            out.write(data, from, length);
        }

        @Override public void close() throws IOException { out.close(); }
    }
}
