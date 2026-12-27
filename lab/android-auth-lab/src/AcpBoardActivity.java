package com.vokativ.phoneagent.authlab;

import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The board (D43, "Gate Grouped V2"): every session of the device in four tinted groups by whose move it is (Needs you, Working on it, Didn't
 * finish, Done), one relative time on each row, "New task" at the foot. It asks the device only while it is in front (D35: nothing in the
 * background), at the pace of {@link PollPace}; the times count up by themselves every second. A one-shot task of the old job path is a row too,
 * so an agent without ACP is still on the board. Both backends are listed when the device offers both (docs/ACP.md section 12).
 *
 * Every word is in {@link AcpWording}; titles and error texts are data from the device.
 */
public final class AcpBoardActivity extends BackStepActivity implements BoardViews.Host {
    private static final long TICK_MILLIS = 1000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final PollPace pace = new PollPace();
    private final Map<String, List<Map<String, Object>>> sessions = new HashMap<>();
    private final Map<String, String> problems = new HashMap<>();
    private final Set<AcpBoard.Group> collapsed = EnumSet.noneOf(AcpBoard.Group.class);
    private final List<BoardViews.TimeView> times = new ArrayList<>();
    private Link link;
    private AcpRecords records;
    private List<AcpBackends.Backend> backends = new ArrayList<>();
    private boolean resumed, loaded, acpAvailable = true;
    private double skewSeconds;
    private String shownKey = "";
    /** What the device said about earlier conversations not on the board (docs/ACP.md 6.7); asked again after {@link #IMPORT_ASK_MILLIS}, and at once when the board comes back in front. */
    private AcpImportCount importable = new AcpImportCount();
    private long importAskedAt;
    private Button importButton;
    private static final long IMPORT_ASK_MILLIS = 30_000;
    private int refreshes;

    private LinearLayout groupsBox, statusBox, filterChips;
    private HorizontalScrollView filterScroll;
    private BoardViews.SearchBar searchBar;
    private String searchQuery = "", agentFilter = "", filterKey = "";
    private TextView headline;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (saved != null) {
            searchQuery = saved.getString("search_query", "");
            agentFilter = saved.getString("agent_filter", "");
        }
        records = AcpApp.records(this);
        LinearLayout root = Ui.column(this);
        root.setFocusableInTouchMode(true);
        int pad = Ui.dp(this, 16);
        root.setPadding(pad, pad / 2, pad, pad / 2);
        LinearLayout top = Ui.row(this);
        top.setGravity(android.view.Gravity.CENTER_VERTICAL);
        top.addView(AcpViews.iconButton(this, Glyphs.Icon.BACK, AcpWording.BACK, new View.OnClickListener() { @Override public void onClick(View view) { finish(); } }));
        headline = Ui.text(this, AcpWording.BOARD_TITLE, 24, Ui.TEXT, true);
        AcpViews.heading(headline);
        top.addView(headline, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        Button refresh = Ui.button(this, Ui.Kind.OUTLINE, AcpWording.REFRESH, new View.OnClickListener() { @Override public void onClick(View view) { pace.restart(); refreshNow(); } });
        refresh.setContentDescription(AcpWording.REFRESH_DESCRIPTION);
        top.addView(refresh);
        root.addView(top);
        root.addView(Ui.text(this, AcpWording.BOARD_HINT, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 2)); // how the list and a conversation relate (R2-35)
        statusBox = Ui.column(this);
        root.addView(statusBox);
        searchBar = BoardViews.searchBar(this, searchQuery, new BoardViews.SearchListener() {
            @Override public void onQueryChanged(String query) {
                searchQuery = query;
                backStep(!searchQuery.trim().isEmpty());
                render();
            }
        });
        searchBar.view.setVisibility(View.GONE);
        root.addView(searchBar.view, Ui.wide(this, 6));
        filterScroll = new HorizontalScrollView(this);
        filterScroll.setHorizontalScrollBarEnabled(false);
        filterChips = Ui.row(this);
        filterScroll.addView(filterChips);
        filterScroll.setVisibility(View.GONE);
        root.addView(filterScroll, Ui.wide(this, 2));
        ScrollView scroll = new ScrollView(this);
        groupsBox = Ui.column(this);
        scroll.addView(groupsBox);
        root.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        Button create = Ui.button(this, Ui.Kind.PRIMARY, AcpWording.NEW_TASK, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpNewActivity.start(AcpBoardActivity.this); }
        });
        root.addView(create, Ui.wide(this, 6));
        // Bringing in an earlier conversation (R2-34): the entry is on the board only while the device reports conversations of its agents that are not on the board
        // yet, with one line saying how many (owner, 13 November 2026); it is always in Settings. Hidden, with no placeholder, when none are known.
        importButton = Ui.button(this, Ui.Kind.TEXT_ONLY, "", new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(AcpBoardActivity.this, AcpImportActivity.class)); }
        });
        importButton.setVisibility(View.GONE);
        root.addView(importButton, Ui.wide(this, 2));
        Ui.fitSystemBars(root);
        setContentView(root);
        backStep(!searchQuery.trim().isEmpty());
        try {
            link = Link.App.get(this);
            groupsBox.addView(AcpViews.working(this, AcpWording.boardLoading(AcpApp.deviceName(this))), Ui.wide(this, 16)); // never a blank screen while the device answers (R6-43)
        } catch (IOException keyProblem) {
            groupsBox.addView(Ui.text(this, Wording.PAIR_FAILED, 16, Ui.BAD, false));
        }
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("search_query", searchQuery);
        out.putString("agent_filter", agentFilter);
    }

    @Override protected void onBackStep() {
        if (!searchQuery.trim().isEmpty()) {
            searchQuery = "";
            if (searchBar != null) {
                searchBar.setQuerySilent("");
                searchBar.input.clearFocus();
            }
            backStep(false);
            render();
        }
    }

    @Override protected void onResume() {
        super.onResume();
        if (link == null) return;
        resumed = true;
        String carried = AcpApp.takeNotice();
        if (carried != null || !info.isEmpty()) { info = carried == null ? "" : carried; statusKey = ""; } // said once, on the first board after the delete
        if (!notice.isEmpty()) { notice = ""; statusKey = ""; } // a delete failure is said once too
        link.setObserver(new PhoneLink.Listener() {
            @Override public void onConnection(PhoneLink.Connection state) {
                main.post(new Runnable() { @Override public void run() { if (resumed) { renderStatus(); if (state.state == PhoneLink.State.CONNECTED) { pace.restart(); refreshNow(); } } } });
            }
        });
        link.start();
        pace.restart();
        importAskedAt = 0; // coming back in front (an import may just have been made): the device is asked how many are left
        refreshNow();
        main.postDelayed(ticker, TICK_MILLIS);
    }

    @Override protected void onPause() {
        resumed = false;
        main.removeCallbacks(ticker);
        main.removeCallbacks(pollTask);
        if (link != null) { link.setObserver(null); link.stop(); }
        super.onPause();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            long now = System.currentTimeMillis();
            for (BoardViews.TimeView time : times) time.show(now, skewSeconds);
            renderStatus();
            main.postDelayed(this, TICK_MILLIS);
        }
    };

    private final Runnable pollTask = new Runnable() { @Override public void run() { refreshNow(); } };

    // --- asking the device -----------------------------------------------------------------------------------------------------------------

    private void refreshNow() {
        main.removeCallbacks(pollTask);
        if (worker.isShutdown()) return;
        final int generation = ++refreshes;
        final boolean ask = System.currentTimeMillis() - importAskedAt >= IMPORT_ASK_MILLIS;
        worker.submit(new Runnable() { @Override public void run() {
            final BoardFeed.Result result = BoardFeed.fetch(AcpBoardActivity.this, link, ask);
            main.post(new Runnable() { @Override public void run() {
                if (!resumed || generation != refreshes) return;
                backends = result.backends;
                java.util.Set<String> offered = new java.util.HashSet<>();
                for (AcpBackends.Backend backend : result.backends) offered.add(backend.id);
                sessions.keySet().retainAll(offered); // a backend the device no longer confirms leaves the board with its rows
                for (Map.Entry<String, List<Map<String, Object>>> entry : result.fresh.entrySet()) sessions.put(entry.getKey(), entry.getValue());
                problems.clear();
                problems.putAll(result.failed);
                if (result.skewSeconds != 0) skewSeconds = result.skewSeconds;
                acpAvailable = result.acpAvailable;
                if (result.importable != null) { importable = result.importable; importAskedAt = System.currentTimeMillis(); }
                renderImport();
                loaded = true;
                pace.polled(signature());
                render();
                main.postDelayed(pollTask, pace.delayMillis());
            } });
        } });
    }

    private String signature() {
        StringBuilder out = new StringBuilder();
        for (AcpBackends.Backend backend : backends) {
            List<Map<String, Object>> list = sessions.get(backend.id);
            if (list == null) continue;
            for (Map<String, Object> session : list) out.append(AcpValues.str(session, "id")).append(':').append(AcpValues.str(session, "state")).append(':').append(AcpValues.dbl(session, "updated", 0)).append(';');
        }
        return out.toString() + TaskActivity.record(this).get().state + TaskActivity.record(this).get().finalJson;
    }

    /** The board's import line: shown while the device reported at least one earlier conversation that is not on the board, else hidden without a placeholder. */
    private void renderImport() {
        if (importButton == null) return;
        if (!importable.show()) { importButton.setVisibility(View.GONE); return; }
        importButton.setText(AcpWording.importFound(importable.count(), importable.more(), AcpApp.deviceName(this)));
        importButton.setVisibility(View.VISIBLE);
    }

    // --- drawing -------------------------------------------------------------------------------------------------------------------------------

    private List<AcpBoard.Row> rows() { return BoardFeed.rows(this, backends, sessions, records, AcpApp.asksLog(this), skewSeconds); }

    private void renderStatus() {
        if (statusBox == null || link == null) return;
        PhoneLink.Connection connection = link.connection();
        String key = connection.state + ":" + problems + ":" + acpAvailable + ":" + loaded + ":" + notice + ":" + info;
        if (key.equals(statusKey)) return;
        statusKey = key;
        statusBox.removeAllViews();
        if (connection.state == PhoneLink.State.RECONNECTING) {
            LinearLayout panel = AcpViews.panel(this, Ui.NEEDS_TINT, 10);
            PhoneLink.Pairing pairing = link.paired();
            panel.addView(Ui.text(this, Wording.reconnecting(pairing == null ? "" : pairing.deviceName), 14, Ui.TEXT, false));
            panel.addView(Ui.button(this, Ui.Kind.TONAL, Wording.TRY_NOW, new View.OnClickListener() { @Override public void onClick(View view) { link.reconnectNow(); } }), Ui.wide(this, 4));
            statusBox.addView(panel, Ui.wide(this, 4));
        } else if (connection.state == PhoneLink.State.UNPAIRED) {
            statusBox.addView(Ui.text(this, Wording.UNPAIRED, 14, Ui.BAD, false), Ui.wide(this, 4));
        }
        if (!info.isEmpty()) statusBox.addView(Ui.text(this, info, 14, Ui.TEXT, false), Ui.wide(this, 4));
        if (!notice.isEmpty()) statusBox.addView(Ui.text(this, notice, 14, Ui.BAD, false), Ui.wide(this, 4));
        for (Map.Entry<String, String> problem : problems.entrySet()) {
            if ("off".equals(problem.getValue())) continue;
            statusBox.addView(Ui.text(this, AcpWording.backendProblem(AcpLink.VM.equals(problem.getKey()), AcpApp.deviceName(this)), 13, Ui.MUTED, false), Ui.wide(this, 4));
        }
    }

    private String statusKey = "", notice = "", info = "";

    private void render() {
        renderStatus();
        List<AcpBoard.Row> all = rows();
        for (AcpBoard.Row row : all) if (AcpBoard.startedHereAndFinished(row, records)) AcpApp.preferences(this).taskSucceeded(); // the home card about preferences is due after this phone's first finished task
        boolean unreadable = false; // a backend that did not answer: its tasks are unknown, so the chosen agent is not judged gone
        for (String why : problems.values()) if (!"off".equals(why)) unreadable = true;
        List<AcpBoard.AgentCount> agents = AcpBoard.agentCounts(all);
        if (loaded && !unreadable && !agentFilter.isEmpty() && !AcpBoard.hasAgent(agents, agentFilter)) agentFilter = ""; // the chosen agent has no tasks left: back to All
        boolean hasRowsOrFilter = !all.isEmpty() || !searchQuery.isEmpty() || !agentFilter.isEmpty();
        if (searchBar != null) searchBar.view.setVisibility(hasRowsOrFilter ? View.VISIBLE : View.GONE);
        boolean showFilters = !agents.isEmpty() || !agentFilter.isEmpty();
        if (filterScroll != null) {
            filterScroll.setVisibility(showFilters ? View.VISIBLE : View.GONE);
            if (showFilters) {
                StringBuilder fk = new StringBuilder();
                fk.append(all.size()).append('|').append(agentFilter);
                for (AcpBoard.AgentCount a : agents) fk.append('|').append(a.harness).append(':').append(a.count);
                if (!fk.toString().equals(filterKey)) {
                    filterKey = fk.toString();
                    BoardViews.fillAgentChips(this, filterChips, all.size(), agents, agentFilter, new BoardViews.AgentChosen() {
                        @Override public void onAgent(String harness) {
                            agentFilter = harness;
                            render();
                        }
                    });
                }
            } else {
                filterKey = "";
            }
        }
        List<AcpBoard.Row> shown = AcpBoard.filter(all, agentFilter, searchQuery);
        boolean narrowed = AcpBoard.narrowed(agentFilter, searchQuery); // while narrowed every group with a match is open; the saved collapse applies again once it clears
        StringBuilder key = new StringBuilder();
        for (AcpBoard.Group group : AcpBoard.Group.values()) for (AcpBoard.Row row : AcpBoard.inGroup(shown, group)) key.append(row.key).append(row.state).append(row.waiting).append(row.unseen).append(row.title).append(row.reason).append(row.turnSeq).append(row.asks).append(';');
        key.append(narrowed).append(narrowed ? "" : collapsed.toString()).append(backends.size()).append(problems.keySet()).append(unreadable).append(loaded).append(agents.size() > 1).append(all.isEmpty()).append('|').append(searchQuery).append('|').append(agentFilter);
        if (key.toString().equals(shownKey)) return;
        shownKey = key.toString();
        groupsBox.removeAllViews();
        times.clear();
        if (all.isEmpty()) {
            boolean unread = false; // a backend that could not be read: "no tasks yet" would be a guess, so the loading line stays while the board keeps asking
            for (String why : problems.values()) if (!"off".equals(why)) unread = true;
            if (!loaded || unread) { groupsBox.addView(AcpViews.working(this, AcpWording.boardLoading(AcpApp.deviceName(this))), Ui.wide(this, 16)); return; }
            groupsBox.addView(Ui.text(this, AcpWording.BOARD_EMPTY, 16, Ui.TEXT, false), Ui.wide(this, 16));
            if (loaded) groupsBox.addView(Ui.text(this, AcpWording.groupsExplained(AcpApp.deviceName(this)), 14, Ui.MUTED, false), Ui.wide(this, 8));
            if (loaded && !acpAvailable) groupsBox.addView(Ui.text(this, AcpWording.noAcpOnDevice(AcpApp.deviceName(this)), 14, Ui.MUTED, false), Ui.wide(this, 8));
            return;
        }
        if (shown.isEmpty()) {
            groupsBox.addView(Ui.text(this, unreadable || !loaded ? AcpWording.BOARD_NO_MATCH_PARTIAL : AcpWording.BOARD_NO_MATCH, Ui.SP_BODY, Ui.MUTED, false), Ui.wide(this, 16));
            groupsBox.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.BOARD_CLEAR_FILTERS, new View.OnClickListener() {
                @Override public void onClick(View view) {
                    agentFilter = "";
                    searchQuery = "";
                    if (searchBar != null) { searchBar.setQuerySilent(""); searchBar.input.clearFocus(); }
                    backStep(false);
                    render();
                }
            }), Ui.wide(this, 10));
            return;
        }
        boolean shields = agents.size() > 1; // with tasks of more than one agent on the board, each row shows whose it is (R6-38)
        for (AcpBoard.Group group : AcpBoard.Group.values()) {
            List<AcpBoard.Row> inGroup = AcpBoard.inGroup(shown, group);
            if (inGroup.isEmpty()) continue;
            groupsBox.addView(groupView(group, inGroup, shields, narrowed), Ui.wide(this, 12));
        }
        long now = System.currentTimeMillis();
        for (BoardViews.TimeView time : times) time.show(now, skewSeconds);
    }

    private View groupView(final AcpBoard.Group group, List<AcpBoard.Row> rows, boolean shields, boolean narrowed) {
        boolean open = AcpBoard.groupOpen(collapsed, group, narrowed);
        Runnable toggle = group == AcpBoard.Group.NEEDS_YOU || narrowed ? null : new Runnable() {
            @Override public void run() {
                if (!collapsed.remove(group)) collapsed.add(group);
                shownKey = "";
                render();
            }
        };
        return BoardViews.group(this, group, rows, open, toggle, AcpBackends.usable(backends).size() > 1, shields, skewSeconds, times, this);
    }

    // --- acting on a row ---------------------------------------------------------------------------------------------------------------------------

    @Override public void open(AcpBoard.Row row) {
        if (row.legacy) { startActivity(new Intent(this, TaskActivity.class)); return; }
        startActivity(new Intent(this, AcpSessionActivity.class).putExtra(AcpSessionActivity.EXTRA_BACKEND, row.backend).putExtra(AcpSessionActivity.EXTRA_ID, row.id));
    }

    @Override public void menu(final AcpBoard.Row row) {
        BoardViews.showMenu(this, main, worker, sessions, records, row, new Runnable() {
            @Override public void run() { open(row); }
        }, new BoardViews.DeleteDone() {
            @Override public void onDone(String infoMsg, String errorMsg) {
                notice = errorMsg == null ? "" : errorMsg;
                info = infoMsg == null ? "" : infoMsg;
                statusKey = "";
                renderStatus();
                pace.restart();
                refreshNow();
            }
        });
    }
}
