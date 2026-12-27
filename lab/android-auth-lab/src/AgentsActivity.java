package com.vokativ.phoneagent.authlab;

import android.content.Intent;
import android.content.res.Configuration;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;

import com.vokativ.phoneagent.lab.HarnessEnv;
import com.vokativ.phoneagent.lab.LabFiles;

import org.json.JSONObject;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Pick the agents, then download them from Google Play in one request (docs/PRODUCT_PACKAGING.md section 8.14, docs/PLAY_MODULES.md). The Play build only:
 * any other build has every agent inside and never opens this screen. In the first run (extra {@link #FIRST_RUN}) it stands between the role question and
 * the setup steps; later it opens from Settings and about. The download itself is {@link AgentDownload}: it goes on without this screen, and one that is
 * running when the screen opens is shown, not started again. A part counts as here only when its programs are in the library folder ({@link AgentParts#here}).
 */
public final class AgentsActivity extends BackStepActivity implements AgentDownload.Screen {
    static final String FIRST_RUN = "first_run";
    private static final String PICKED = "picked";
    private static final int CONFIRM_REQUEST = 21, MAX_WIDTH_DP = 760;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Set<String> picked = new LinkedHashSet<>();
    private final Map<String, Long> sizes = new HashMap<>();
    private AgentDownload download;
    private AgentDownload.State state; // the download on screen; null while picking
    private LinearLayout content;
    private String problem;
    private boolean firstRun, starting, ready, asked;
    // While a download is drawn: updated in place, so a screen reader is not sent back to the top with every byte.
    private ProgressBar bar;
    private TextView progress;
    private AgentDownload.Phase drawn;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        firstRun = getIntent().getBooleanExtra(FIRST_RUN, false);
        if (!ModuleStore.PLAY) { finish(); return; }
        if (saved != null) {
            List<String> before = saved.getStringArrayList(PICKED);
            if (before != null) picked.addAll(before);
        }
        readSizes();
        ScrollView scroll = new ScrollView(this);
        FrameLayout frame = new FrameLayout(this);
        content = Ui.column(this);
        int pad = Ui.dp(this, 20);
        content.setPadding(pad, pad, pad, pad);
        frame.addView(content);
        scroll.addView(frame);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        download = ModuleStore.download(this);
        download.show(this);
        AgentDownload.State running = download.state();
        if (running == null && firstRun && AgentParts.anyReady(dir())) ready = true; // the app was closed after the download and before Continue
        render();
        if (running != null) changed(running); else ModuleStore.store().find();
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putStringArrayList(PICKED, new ArrayList<>(picked));
    }

    @Override protected void onDestroy() {
        worker.shutdown(); // a request on its way still ends: it has taken the device and gives it back
        if (download != null) download.hide(this);
        super.onDestroy();
    }

    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        if (content != null) render();
    }

    @Override protected void onBackStep() { back(); }

    private File dir() { return HarnessEnv.nativeDir(this); }

    /** The sizes bundle.py measured for this build; without them the screen shows no numbers. */
    private void readSizes() {
        try {
            JSONObject table = new JSONObject(new String(LabFiles.readAsset(this, "play-modules.json"), StandardCharsets.UTF_8)).getJSONObject("download_bytes");
            for (Iterator<String> names = table.keys(); names.hasNext(); ) { String name = names.next(); sizes.put(name, table.getLong(name)); }
        } catch (Exception none) {
            sizes.clear();
        }
    }

    // --- what Play says ---------------------------------------------------------------------------------------------------------------------

    @Override public void changed(AgentDownload.State now) {
        if (isDestroyed() || ready) return;
        switch (now.phase) {
            case FAILED: stop(PartsWording.failed(now.error)); return;
            case CANCELED: stop(PartsWording.CANCELED); return;
            case NOT_PLACED: stop(PartsWording.NOT_PLACED); return;
            case DONE:
                ready = true;
                state = null;
                picked.clear();
                render();
                return;
            default: break;
        }
        problem = null;
        state = now;
        if (now.phase != AgentDownload.Phase.CONFIRM) asked = false;
        render();
        if (now.phase == AgentDownload.Phase.CONFIRM && !asked) { asked = true; ModuleStore.store().confirm(this, CONFIRM_REQUEST); }
    }

    private void stop(String why) {
        state = null;
        asked = false;
        problem = why;
        render();
    }

    private void download() {
        final List<String> splits = AgentParts.request(picked, dir());
        if (splits.isEmpty() || starting) return;
        starting = true;
        problem = null;
        worker.submit(new Runnable() { @Override public void run() {
            // Installing a part moves the folder the running programs were started from: a resting agent is stopped, and nothing may be at work.
            final boolean free = JobSessions.yieldAcpDevice(8000) && ModuleStore.reserve();
            main.post(new Runnable() { @Override public void run() {
                starting = false;
                if (isDestroyed()) { if (free && download.state() == null) ModuleStore.free(); return; }
                if (free && !ModuleStore.remember(AgentsActivity.this, splits)) { ModuleStore.free(); stop(PartsWording.NOT_SAVED); return; } // no record, no request: a restart could not find it
                if (free) ModuleStore.store().request(splits); else if (state == null) stop(PartsWording.BUSY);
            } });
        } });
    }

    // --- the screen -------------------------------------------------------------------------------------------------------------------------

    private void render() {
        boolean loading = state != null && !ready;
        if (loading && drawn == state.phase && bar != null) { showProgress(); return; }
        content.removeAllViews();
        bar = null;
        progress = null;
        drawn = loading ? state.phase : null;
        int max = Ui.dp(this, MAX_WIDTH_DP);
        boolean capped = getResources().getDisplayMetrics().widthPixels > max;
        FrameLayout.LayoutParams params = new FrameLayout.LayoutParams(capped ? max : ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.gravity = android.view.Gravity.CENTER_HORIZONTAL;
        content.setLayoutParams(params);
        backStep(firstRun && !loading); // in the first run Back asks the role question again; while a download runs it leaves the app, and the download is found again
        if (ready) renderReady(); else if (loading) renderLoading(); else renderPick();
    }

    private void heading(String text) {
        TextView title = Ui.text(this, text, 26, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        content.addView(title, Ui.wide(this, 12));
    }

    private void line(String text, int color) { content.addView(Ui.text(this, text, Ui.SP_BODY, color, false), Ui.wide(this, 12)); }

    private void renderPick() {
        Button back = Ui.button(this, Ui.Kind.TEXT_ONLY, HostWording.BACK_ARROW, new View.OnClickListener() { @Override public void onClick(View view) { back(); } });
        back.setContentDescription(HostWording.BACK);
        content.addView(back, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        heading(firstRun ? PartsWording.TITLE_FIRST : PartsWording.TITLE_LATER);
        line(firstRun ? PartsWording.INTRO_FIRST : PartsWording.INTRO_LATER, Ui.MUTED);
        final TextView total = Ui.text(this, "", Ui.SP_HEADING, Ui.TEXT, true);
        final Button go = Ui.button(this, Ui.Kind.PRIMARY, "", new View.OnClickListener() { @Override public void onClick(View view) { view.setEnabled(false); download(); } });
        final Runnable update = new Runnable() { @Override public void run() {
            List<String> splits = AgentParts.request(picked, dir());
            long bytes = AgentParts.bytes(splits, sizes);
            total.setText(splits.isEmpty() ? PartsWording.PICK_ONE : PartsWording.total(bytes));
            total.setVisibility(total.length() == 0 ? View.GONE : View.VISIBLE);
            go.setText(PartsWording.button(splits.isEmpty() ? 0 : bytes));
            go.setEnabled(!splits.isEmpty());
        } };
        for (AgentParts.Part part : AgentParts.AGENTS) content.addView(agentRow(part, update), Ui.wide(this, 12));
        if (!AgentParts.here(AgentParts.CORE, dir())) {
            LinearLayout tools = Ui.card(this);
            tools.addView(words(PartsWording.TOOLS, PartsWording.TOOLS_INCLUDED, size(AgentParts.CORE)));
            content.addView(tools, Ui.wide(this, 12));
        }
        if (problem != null) {
            TextView why = Ui.text(this, problem, Ui.SP_BODY, Ui.BAD, true);
            why.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            content.addView(why, Ui.wide(this, 16));
        }
        content.addView(total, Ui.wide(this, 16));
        content.addView(Ui.text(this, PartsWording.WIFI, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 4));
        content.addView(go, Ui.wide(this, 12));
        update.run();
    }

    private String size(AgentParts.Part part) { return PartsWording.megabytes(AgentParts.bytes(Collections.singletonList(part.split), sizes)); }

    private LinearLayout words(String name, String under, String right) {
        LinearLayout row = Ui.row(this);
        LinearLayout left = Ui.column(this);
        left.addView(Ui.text(this, name, Ui.SP_BODY, Ui.TEXT, true));
        left.addView(Ui.text(this, under, Ui.SP_SECONDARY, Ui.MUTED, false));
        row.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(Ui.text(this, right, Ui.SP_BODY, Ui.TEXT, false));
        return row;
    }

    /** One subscription and its agent; the whole card is the check box's target. */
    private View agentRow(final AgentParts.Part part, final Runnable update) {
        boolean here = AgentParts.here(part, dir());
        LinearLayout card = Ui.card(this);
        LinearLayout row = Ui.row(this);
        final CheckBox box = new CheckBox(this);
        box.setChecked(here || picked.contains(part.harness));
        box.setEnabled(!here);
        box.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        String right = here ? PartsWording.HERE : size(part);
        box.setContentDescription(part.subscription + ", " + PartsWording.agent(part.agent) + (right.isEmpty() ? "" : ", " + right));
        row.addView(box);
        LinearLayout text = words(part.subscription, PartsWording.agent(part.agent), right);
        text.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS); // the box says it all
        row.addView(text, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        card.addView(row);
        if (here) return card;
        box.setOnCheckedChangeListener(new android.widget.CompoundButton.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(android.widget.CompoundButton view, boolean on) {
                if (on) picked.add(part.harness); else picked.remove(part.harness);
                update.run();
            }
        });
        card.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { box.toggle(); } });
        card.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        return card;
    }

    private void renderLoading() {
        heading(PartsWording.DOWNLOADING_TITLE);
        boolean placing = state.phase == AgentDownload.Phase.INSTALLED, confirm = state.phase == AgentDownload.Phase.CONFIRM;
        line(placing ? PartsWording.PLACING : confirm ? PartsWording.CONFIRM : PartsWording.KEEP_OPEN, Ui.MUTED);
        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(1000);
        content.addView(bar, Ui.wide(this, 24));
        progress = Ui.text(this, "", Ui.SP_HEADING, Ui.TEXT, true);
        content.addView(progress, Ui.wide(this, 8));
        showProgress();
        if (confirm) {
            content.addView(Ui.button(this, Ui.Kind.PRIMARY, PartsWording.CONFIRM_BUTTON, new View.OnClickListener() {
                @Override public void onClick(View view) { ModuleStore.store().confirm(AgentsActivity.this, CONFIRM_REQUEST); }
            }), Ui.wide(this, 16));
        }
        if (state.phase == AgentDownload.Phase.WAITING || state.phase == AgentDownload.Phase.DOWNLOADING || confirm) {
            content.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, PartsWording.CANCEL, new View.OnClickListener() {
                @Override public void onClick(View view) { download.cancel(); }
            }), Ui.wide(this, 16));
        }
    }

    private void showProgress() {
        boolean counted = state.phase == AgentDownload.Phase.DOWNLOADING && state.total > 0;
        bar.setIndeterminate(!counted);
        if (counted) bar.setProgress((int) (1000 * state.done / state.total));
        progress.setText(counted ? PartsWording.progress(state.done, state.total)
            : state.phase == AgentDownload.Phase.CANCELING ? PartsWording.CANCELING
            : state.phase == AgentDownload.Phase.INSTALLING || state.phase == AgentDownload.Phase.INSTALLED ? PartsWording.INSTALLING : PartsWording.WAITING);
    }

    private void renderReady() {
        heading(PartsWording.READY_TITLE);
        for (AgentParts.Part part : AgentParts.AGENTS) if (AgentParts.ready(part.harness, dir())) line(part.agent, Ui.TEXT);
        line(firstRun ? PartsWording.READY : PartsWording.READY_LATER, Ui.MUTED);
        content.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.CONTINUE, new View.OnClickListener() {
            @Override public void onClick(View view) {
                if (firstRun) FirstRunActivity.afterAgents(AgentsActivity.this);
                finish();
            }
        }), Ui.wide(this, 24));
    }

    private void back() {
        if (firstRun) { // the question is asked again from scratch
            Role.forget(this);
            startActivity(new Intent(this, FirstRunActivity.class));
        }
        finish();
    }
}
