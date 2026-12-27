package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "Import from an agent's history" (docs/ACP.md section 6.7): the agent's own saved conversations ({@code GET /harness-sessions}), per agent and
 * per backend, and one tap to bring one in as a paused session with its earlier messages. The host makes a new work directory for it; the folder the
 * agent knew it under is only shown as a hint. An imported conversation that is already here opens instead of being made twice.
 */
public final class AcpImportActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private List<AcpBackends.Backend> backends = new ArrayList<>();
    private final Map<String, List<Map<String, Object>>> harnesses = new HashMap<>();
    private final List<Map<String, Object>> found = new ArrayList<>();
    private final AcpImportSelection selection = new AcpImportSelection(AcpLink.APP);
    private String cursor = "", problem = "", working = "";
    private boolean loaded, listed, busy, destroyed;
    private LinearLayout form;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        ScrollView scroll = new ScrollView(this);
        LinearLayout page = Ui.column(this);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad, pad, pad);
        LinearLayout top = Ui.row(this); // a visible Back, as on the other screens (Back audit, 21 November 2026)
        top.addView(AcpViews.iconButton(this, Glyphs.Icon.BACK, AcpWording.BACK, new View.OnClickListener() { @Override public void onClick(View view) { finish(); } }));
        TextView title = Ui.text(this, AcpWording.IMPORT_TITLE, 24, Ui.TEXT, true);
        AcpViews.heading(title);
        top.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        page.addView(top);
        TextView explain = Ui.text(this, "", 14, Ui.MUTED, false);
        explain.setText(Ui.marked(AcpWording.importExplain(AcpApp.deviceName(this))));
        page.addView(explain, Ui.wide(this, 6));
        form = Ui.column(this);
        page.addView(form, Ui.wide(this, 8));
        scroll.addView(page);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        form.addView(AcpViews.working(this, AcpWording.IMPORT_LOADING));
        worker.submit(new Runnable() { @Override public void run() {
            final List<AcpBackends.Backend> usable = AcpBackends.usable(AcpApp.backends(AcpImportActivity.this));
            final Map<String, List<Map<String, Object>>> got = new HashMap<>();
            for (AcpBackends.Backend backend : usable) {
                try {
                    got.put(backend.id, AcpValues.maps(AcpApp.link(AcpImportActivity.this, backend.id).harnesses(false).get("harnesses")));
                } catch (IOException unavailable) {
                    got.put(backend.id, new ArrayList<Map<String, Object>>());
                }
            }
            main.post(new Runnable() { @Override public void run() {
                if (destroyed) return;
                backends = usable;
                harnesses.putAll(got);
                if (!usable.isEmpty() && !got.containsKey(selection.backend())) selection.selectBackend(usable.get(0).id);
                loaded = true;
                render();
            } });
        } });
    }

    @Override protected void onDestroy() {
        destroyed = true;
        worker.shutdownNow();
        super.onDestroy();
    }

    /** The agents of this backend that can show their own sessions: available, and not known to lack {@code sessionCapabilities.list}. */
    private List<Map<String, Object>> listable() {
        List<Map<String, Object>> out = new ArrayList<>();
        limitNote = "";
        List<Map<String, Object>> all = harnesses.get(selection.backend());
        if (all == null) return out;
        for (Map<String, Object> harness : all) {
            if (!AcpValues.bool(harness, "available", false)) continue;
            Map<String, Object> adapter = AcpValues.map(harness, "adapter");
            if (!AcpValues.bool(adapter, "can_import", true)) { // the host says this agent cannot import (docs/ACP.md 6.7)
                if (limitNote.isEmpty() && AcpValues.str(adapter, "limit_note") != null) limitNote = AcpValues.str(adapter, "limit_note");
                continue;
            }
            Map<String, Object> caps = AcpValues.map(AcpValues.map(harness, "agent_capabilities"), "sessionCapabilities");
            boolean known = !AcpValues.map(harness, "agent_capabilities").isEmpty();
            if (known && caps.get("list") == null) continue;
            out.add(harness);
        }
        return out;
    }

    /** The host's note of the first agent skipped for {@code adapter.can_import} false in the last {@link #listable()}; shown when no agent is left. */
    private String limitNote = "";

    private void render() {
        form.removeAllViews();
        if (backends.size() > 1) {
            form.addView(Ui.text(this, AcpWording.WHERE_TITLE, 16, Ui.TEXT, true));
            form.addView(WhereChooser.build(this, backends, selection.backend(), !busy, new WhereChooser.Listener() {
                @Override public void chosen(String id) {
                    if (selection.selectBackend(id)) { listed = false; found.clear(); problem = ""; cursor = ""; working = ""; busy = false; render(); }
                }
            }), Ui.wide(this, 2));
        }
        List<Map<String, Object>> options = listable();
        form.addView(Ui.text(this, AcpWording.IMPORT_WHICH, 16, Ui.TEXT, true), Ui.wide(this, 12));
        if (options.isEmpty()) {
            if (!loaded) { form.addView(AcpViews.working(this, AcpWording.IMPORT_LOADING), Ui.wide(this, 4)); return; }
            form.addView(Ui.text(this, limitNote.isEmpty() ? AcpWording.importNoAgent(AcpApp.deviceName(this)) : limitNote, 15, Ui.TEXT, false), Ui.wide(this, 4));
            return;
        }
        RadioGroup which = new RadioGroup(this);
        for (Map<String, Object> harness : options) {
            String name = AcpValues.str(harness, "name");
            RadioButton button = new RadioButton(this);
            button.setText(AcpWording.harnessName(name));
            button.setMinHeight(Ui.dp(this, 48));
            button.setId(View.generateViewId());
            button.setTag(name);
            which.addView(button);
            button.setEnabled(!busy);
            if (name.equals(selection.harness())) which.check(button.getId());
        }
        which.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(RadioGroup group, int checkedId) {
                View button = group.findViewById(checkedId);
                if (button != null && button.getTag() != null && selection.selectHarness((String) button.getTag())) { listed = false; found.clear(); problem = ""; cursor = ""; working = ""; busy = false; render(); }
            }
        });
        form.addView(which, Ui.wide(this, 2));
        Button show = Ui.button(this, Ui.Kind.TONAL, AcpWording.IMPORT_SHOW, new View.OnClickListener() { @Override public void onClick(View view) { found.clear(); cursor = ""; list(); } });
        show.setEnabled(selection.harness() != null && !busy);
        form.addView(show, Ui.wide(this, 8));
        if (!working.isEmpty()) {
            form.addView(AcpViews.working(this, working), Ui.wide(this, 8)); // a moving ring while the agent is asked (R2-32)
        }
        if (!problem.isEmpty()) {
            TextView line = Ui.text(this, problem, 14, Ui.BAD, false);
            line.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            form.addView(line, Ui.wide(this, 8));
        }
        if (listed && found.isEmpty() && problem.isEmpty() && working.isEmpty()) form.addView(Ui.text(this, AcpWording.importNone(AcpApp.deviceName(this)), 15, Ui.TEXT, false), Ui.wide(this, 8));
        for (final Map<String, Object> session : found) form.addView(sessionCard(session), Ui.wide(this, 10));
        if (!cursor.isEmpty()) {
            Button more = Ui.button(this, Ui.Kind.TONAL, AcpWording.IMPORT_MORE, new View.OnClickListener() { @Override public void onClick(View view) { list(); } });
            more.setEnabled(!busy);
            form.addView(more, Ui.wide(this, 10));
        }
    }

    private View sessionCard(final Map<String, Object> session) {
        LinearLayout card = Ui.card(this);
        String title = AcpValues.str(session, "title").trim();
        card.addView(Ui.text(this, title.isEmpty() ? AcpWording.UNTITLED : title, 16, Ui.TEXT, true));
        String where = AcpWording.folderHint(AcpValues.str(session, "cwd"));
        String when = AcpWording.updatedHint(session.get("updated_at"), System.currentTimeMillis());
        String hint = where.isEmpty() ? when : when.isEmpty() ? where : where + " \u00b7 " + when;
        if (!hint.isEmpty()) card.addView(Ui.text(this, hint, 13, Ui.MUTED, false), Ui.wide(this, 2));
        final String already = session.get("imported") instanceof String ? (String) session.get("imported") : "";
        final String sessionId = AcpValues.str(session, "session_id");
        final String shownTitle = title;
        final AcpImportSelection.Ticket shown = selection.ticket(); // this card belongs to the backend and agent it was listed for
        Button go = Ui.button(this, Ui.Kind.TONAL, already.isEmpty() ? AcpWording.IMPORT_ONE : AcpWording.IMPORT_OPEN, new View.OnClickListener() {
            @Override public void onClick(View view) { if (already.isEmpty()) importOne(shown, sessionId, shownTitle); else open(shown.backend, already); }
        });
        go.setEnabled(!busy);
        go.setContentDescription(AcpWording.importDescription(already.isEmpty(), title));
        card.addView(go, Ui.wide(this, 6));
        return card;
    }

    private void open(String backend, String id) {
        startActivity(new Intent(this, AcpSessionActivity.class).putExtra(AcpSessionActivity.EXTRA_BACKEND, backend).putExtra(AcpSessionActivity.EXTRA_ID, id));
        finish();
    }

    /** One page of the list. The host starts the agent's program for it, which can take a while on a slow device. */
    private void list() {
        if (selection.harness() == null || busy) return;
        busy = true; problem = ""; working = AcpWording.IMPORT_ASKING; listed = false;
        render();
        final AcpImportSelection.Ticket ticket = selection.ticket();
        final String harness = ticket.harness, backend = ticket.backend, from = cursor;
        worker.submit(new Runnable() { @Override public void run() {
            String bad = "";
            List<Map<String, Object>> page = new ArrayList<>();
            String next = "";
            try {
                Map<String, Object> answer = AcpApp.link(AcpImportActivity.this, backend).harnessSessions(harness, from);
                page = AcpValues.maps(answer.get("sessions"));
                next = AcpValues.str(answer, "next_cursor");
            } catch (AcpLink.Failure refused) {
                bad = AcpWording.listRefused(refused.code, refused.status, refused.getMessage(), AcpApp.deviceName(AcpImportActivity.this));
            } catch (PhoneLink.NotPairedException unpaired) {
                bad = Wording.UNPAIRED;
            } catch (IOException noAnswer) {
                bad = AcpWording.importSlow(AcpApp.deviceName(AcpImportActivity.this));
            }
            final String shownBad = bad, shownNext = next;
            final List<Map<String, Object>> shownPage = page;
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || !selection.current(ticket)) return; // another backend or agent was chosen meanwhile: this page is not theirs
                busy = false; working = ""; listed = true; problem = shownBad;
                found.addAll(shownPage);
                cursor = shownNext;
                render();
            } });
        } });
    }

    private void importOne(final AcpImportSelection.Ticket ticket, final String sessionId, final String title) {
        if (ticket.harness == null || busy || !selection.current(ticket)) return;
        busy = true; problem = ""; working = AcpWording.IMPORTING;
        render();
        final String harness = ticket.harness, backend = ticket.backend;
        worker.submit(new Runnable() { @Override public void run() {
            String bad = "", made = "";
            try {
                made = AcpValues.str(AcpApp.link(AcpImportActivity.this, backend).importSession(harness, sessionId, title), "id");
                if (made.isEmpty()) bad = AcpWording.IMPORT_FAILED;
            } catch (AcpLink.Failure refused) {
                if ("already_imported".equals(refused.code)) made = AcpValues.str(refused.body, "id");
                if (made.isEmpty()) bad = AcpWording.importRefused(refused.code, refused.getMessage(), AcpApp.deviceName(AcpImportActivity.this));
            } catch (PhoneLink.NotPairedException unpaired) {
                bad = Wording.UNPAIRED;
            } catch (IOException noAnswer) {
                bad = AcpWording.importSlow(AcpApp.deviceName(AcpImportActivity.this));
            }
            final String shownBad = bad, newId = made;
            main.post(new Runnable() { @Override public void run() {
                if (destroyed) return;
                if (!newId.isEmpty()) { open(backend, newId); return; } // made on that backend, whatever is selected now
                if (!selection.current(ticket)) return;
                busy = false; working = "";
                problem = shownBad;
                render();
            } });
        } });
    }
}
