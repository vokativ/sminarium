package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "New task" (issue #118, R2-23, the flow the owner approved on 11 November 2026): pick an agent, then you are in its conversation, empty. The list
 * shows the agents the device says are signed in, then the "Not sure yet" group; a tap on a card is the action (no message box, no Start). With
 * exactly one signed-in agent there is nothing to pick (the owner), so this screen
 * opens that agent's conversation by itself. Where it runs is asked first only when the device offers both the app and Linux mode.
 *
 * The session is made with no first message ({@link AcpCreateFlow} skips an empty prompt), so the create contract is the one it was: the request
 * carries an Idempotency-Key kept on this phone until the device has answered, so a retry after a lost answer or a restart of this app makes no
 * second session, and the preferences are frozen with it and go with the first message sent from the conversation. The conversation screen
 * discards the empty session if the user leaves it without writing; {@link AcpBlank} recovers the ones it could not, the next time this screen opens.
 *
 * When the device cannot hold conversations (packaging, the vault, ACP off; D44), the old one-task path ({@link TaskActivity}) is offered, and only then.
 *
 * Entry points for the other screens: {@link #start(Context)} (New task, the one-sign-in rule applied) and {@link #startWith(Context, String)} (an
 * empty conversation with one named agent, after its sign-in).
 */
public final class AcpNewActivity extends Activity {
    private static final long[] RETRY_MILLIS = {2000, 4000, 8000, 15_000, 30_000};
    /** The agent to open a conversation with, without a list (the host's harness id: codex, claude, agy, vibe, pi, omp). */
    static final String EXTRA_HARNESS = "harness";

    /** New task from any screen: the chooser when two or more agents are signed in, else that one agent's empty conversation. */
    static void start(Context context) { context.startActivity(new Intent(context, AcpNewActivity.class)); }

    /**
     * An empty conversation with {@code harness} (a host harness id), with no list in between, for "Use this agent now" after a sign-in. If the device does
     * not offer that agent for a conversation right now, the ordinary New task list is shown instead.
     */
    static void startWith(Context context, String harness) { context.startActivity(new Intent(context, AcpNewActivity.class).putExtra(EXTRA_HARNESS, harness)); }

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    /** The "Last task" lines' own thread: that optional read never holds up the list or a create (issue #110). */
    private final ExecutorService history = Executors.newSingleThreadExecutor();
    private AcpRecords records;
    private List<AcpBackends.Backend> backends = new ArrayList<>();
    private final Map<String, List<Map<String, Object>>> harnesses = new HashMap<>();
    private String backendId = AcpLink.APP, wanted;
    private boolean sending, destroyed, showingForm, decided;
    private final Set<String> unreachable = new HashSet<>(); // backends whose list could not be fetched (not the same as nothing signed in)
    private final Set<String> checking = new HashSet<>(); // Linux-mode agents whose check is running
    private final Map<String, String> checked = new HashMap<>(); // what this visit's own checks said (signed_in, signed_out, unknown), by agent; cleared when the list is read again
    private final Map<String, Map<String, String>> lastTasks = new HashMap<>(); // backend to harness to its "Last task N ago" line (issue #110)
    private final Set<String> off = new HashSet<>(); // backends where conversations are off (ACP disabled, or an older host without them)
    private volatile boolean cancelled;
    /** A refresh of the agent list (on resume) must not draw over a submission that began after it started: see {@link AcpSubmitFence}. */
    private final AcpSubmitFence fence = new AcpSubmitFence();

    private LinearLayout form;
    private TextView status;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        records = AcpApp.records(this);
        wanted = getIntent().getStringExtra(EXTRA_HARNESS);
        ScrollView scroll = new ScrollView(this);
        LinearLayout page = Ui.column(this);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad, pad, pad);
        LinearLayout top = Ui.row(this); // a visible Back, as on the other screens (Back audit, 21 November 2026)
        top.addView(AcpViews.iconButton(this, Glyphs.Icon.BACK, AcpWording.BACK, new View.OnClickListener() { @Override public void onClick(View view) { finish(); } }));
        TextView title = Ui.text(this, AcpWording.NEW_TASK, 24, Ui.TEXT, true);
        AcpViews.heading(title);
        top.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        page.addView(top);
        form = Ui.column(this);
        page.addView(form, Ui.wide(this, 8));
        scroll.addView(page);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        if (saved != null) { backendId = saved.getString("backend", AcpLink.APP); decided = saved.getBoolean("decided", false); }
        AcpRecords.PendingCreate pending = records.pendingCreate();
        if (pending != null && System.currentTimeMillis() - pending.sinceMillis > AcpRecords.PENDING_MAX_MILLIS) { records.clearPendingCreate(); pending = null; }
        if (pending != null && !pending.isFor(AcpApp.pin(this))) {
            hold(pending); // paired with another device than the one it was made for: never sent without the user's say
        } else if (pending != null) {
            showSending(openingLine(pending.harness));
            run(pending);
        } else {
            showChecking();
            load();
        }
    }

    /** Back from the sign-in screen the list is read again. */
    @Override protected void onResume() {
        super.onResume();
        if (showingForm && !sending) load();
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("backend", backendId);
        out.putBoolean("decided", decided);
    }

    @Override protected void onDestroy() {
        destroyed = true;
        cancelled = true;
        worker.shutdownNow();
        history.shutdownNow();
        super.onDestroy();
    }

    // --- what the device offers ----------------------------------------------------------------------------------------------------------

    /** The wait says what it waits for (R2-22), with a moving ring (R2-32). */
    private void showChecking() {
        form.removeAllViews();
        form.addView(AcpViews.working(this, AcpWording.checkingAgents(AcpApp.deviceName(this))), Ui.wide(this, 8));
    }

    private void load() {
        final int ticket = fence.ticket();
        worker.submit(new Runnable() { @Override public void run() {
            final List<AcpBackends.Backend> found = AcpApp.backends(AcpNewActivity.this);
            final Map<String, List<Map<String, Object>>> got = new HashMap<>();
            final Set<String> failed = new HashSet<>(), disabled = new HashSet<>();
            for (AcpBackends.Backend backend : AcpBackends.usable(found)) {
                try {
                    // The quick list: no adapter is started to learn its capabilities (the conversation learns them from session/new).
                    Map<String, Object> answer = AcpApp.link(AcpNewActivity.this, backend.id).harnessesQuick();
                    got.put(backend.id, AcpValues.maps(answer.get("harnesses")));
                } catch (AcpLink.Failure refused) {
                    got.put(backend.id, new ArrayList<Map<String, Object>>());
                    if (refused.status == 404 || "acp_disabled".equals(refused.code)) disabled.add(backend.id); else failed.add(backend.id);
                } catch (IOException unavailable) {
                    got.put(backend.id, new ArrayList<Map<String, Object>>()); // this backend has nothing to offer now
                    failed.add(backend.id);
                }
            }
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || !fence.allows(ticket)) return; // a submission began (or is waiting for the user's decision): its screen stays
                backends = found;
                checked.clear();
                harnesses.putAll(got);
                unreachable.clear();
                unreachable.addAll(failed);
                off.clear();
                off.addAll(disabled);
                renderForm();
                if (showingForm && !sending) loadLastTasks(ticket, got.keySet()); // only when the list is shown, never for a direct open
            } });
            sweepEmpty();
        } });
    }

    /**
     * Reads the "Last task" lines on their own thread, then draws the list again with them; a submission that began meanwhile keeps its screen. Until
     * they come the last visit's lines stay (no flicker on resume); a backend whose session list cannot be read now loses its lines, never keeps old ones.
     */
    private void loadLastTasks(final int ticket, Set<String> backendIds) {
        final Map<String, List<Map<String, Object>>> agents = new HashMap<>();
        for (String id : backendIds) if (!unreachable.contains(id) && !off.contains(id)) agents.put(id, harnesses.get(id));
        lastTasks.keySet().retainAll(agents.keySet());
        history.submit(new Runnable() { @Override public void run() {
            final Map<String, Map<String, String>> got = new HashMap<>();
            for (Map.Entry<String, List<Map<String, Object>>> entry : agents.entrySet()) got.put(entry.getKey(), lastTaskLines(entry.getKey(), entry.getValue()));
            main.post(new Runnable() { @Override public void run() {
                if (destroyed || !fence.allows(ticket)) return;
                for (Map.Entry<String, Map<String, String>> entry : got.entrySet()) {
                    if (entry.getValue() == null) lastTasks.remove(entry.getKey()); else lastTasks.put(entry.getKey(), entry.getValue());
                }
                if (showingForm && !sending) renderForm();
            } });
        } });
    }

    /**
     * "Last task N ago" per agent of one backend, from the session list the board reads, merged with the newest time this phone kept for each agent of
     * this device (so a deleted conversation does not make it "No tasks yet"); null when the list cannot be had (the line is only a help).
     */
    private Map<String, String> lastTaskLines(String backend, List<Map<String, Object>> agents) {
        if (agents == null) return null;
        Map<String, Object> answer;
        try {
            answer = AcpApp.link(this, backend).sessionsAnswer(BoardFeed.LIST_LIMIT);
        } catch (IOException unavailable) {
            return null;
        }
        List<Map<String, Object>> sessions = AcpValues.maps(answer.get("sessions"));
        Map<String, Double> seen = AcpLastTask.newest(sessions);
        List<String> names = new ArrayList<>();
        for (Map<String, Object> harness : agents) names.add(AcpValues.str(harness, "name"));
        Map<String, Double> remembered = AcpApp.lastTasks(this, backend, names);
        AcpApp.keepLastTasks(this, backend, seen);
        double hostNow = AcpValues.dbl(answer, "now", 0);
        if (hostNow <= 0) hostNow = System.currentTimeMillis() / 1000.0;
        return AcpLastTask.lines(seen, remembered, sessions.size() >= BoardFeed.LIST_LIMIT, hostNow, names);
    }

    /** Empty sessions the user left and the conversation screen could not discard (no answer then, the app killed): deleted now, on the worker. */
    private void sweepEmpty() {
        AcpBlank.sweep(records, System.currentTimeMillis(), new AcpBlank.Host() {
            @Override public Map<String, Object> snapshot(String backend, String id) throws IOException { return AcpApp.link(AcpNewActivity.this, backend).snapshot(id); }

            @Override public void deleteIfEmpty(String backend, String id) throws IOException { AcpApp.link(AcpNewActivity.this, backend).deleteIfEmpty(id); }
        });
    }

    private List<Map<String, Object>> available(String backend) {
        List<Map<String, Object>> out = new ArrayList<>();
        List<Map<String, Object>> all = harnesses.get(backend);
        if (all == null) return out;
        // A paused agent (D65) is never offered, even by a host that still lists it (a Linux-mode VM whose agentd predates the pause)
        for (Map<String, Object> harness : all)
            if (AcpValues.bool(harness, "available", false) && !HarnessModules.paused(AcpValues.str(harness, "name"))) out.add(harness);
        return out;
    }

    /**
     * What New task lists: the host's available agents the phone has confirmed signed in, then those it cannot confirm (the "Not sure yet" group:
     * {@code signed_in} null). An agent the host says is signed out ({@code false}) is never listed, except in Linux mode, where it is listed apart
     * with its Check button (a check found it signed out; the user signs in on the device and checks again).
     */
    private List<Map<String, Object>> offered(String backend) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> harness : available(backend)) if (AcpLink.VM.equals(backend) || !Boolean.FALSE.equals(harness.get("signed_in"))) out.add(harness);
        return out;
    }

    /** The agent's sign-in as New task knows it: this visit's own check first, else the device's last answer; null when not known. */
    private Boolean signedOf(String backend, Map<String, Object> harness) {
        String name = AcpValues.str(harness, "name");
        String mine = AcpLink.VM.equals(backend) ? checked.get(name) : null;
        if (mine != null) return LinuxSignIns.signedIn(mine);
        Object value = harness.get("signed_in");
        return value instanceof Boolean ? (Boolean) value : null;
    }

    private AgentChooser.Entry entryOf(String backend, Map<String, Object> harness) {
        String name = AcpValues.str(harness, "name");
        Boolean signed = signedOf(backend, harness);
        if (!AcpLink.VM.equals(backend)) {
            AgentChooser.Entry entry = new AgentChooser.Entry(name, name, AcpWording.harnessName(name), Boolean.TRUE.equals(signed));
            // Mistral Vibe gets wide permission until the user says otherwise (owner, 21 November 2026): said in one line under it
            if (AcpVibeMode.applies(name)) entry.with(AcpVibePrefs.withoutAsking(this) ? AcpWording.VIBE_NOTE_WIDE : AcpWording.VIBE_NOTE_ASKS);
            if (AcpContinuePrefs.applies(harness)) {
                final boolean on = AcpContinuePrefs.on(this);
                entry.with(on ? AcpWording.CONTINUE_NOTE_ON : AcpWording.CONTINUE_NOTE_OFF).action(on ? AcpWording.CONTINUE_BUTTON_OFF : AcpWording.CONTINUE_BUTTON_ON, AcpWording.continueNewDescription(on),
                    new View.OnClickListener() { @Override public void onClick(View view) { chooseContinue(!on); } });
            }
            return entry.lastTask(lastLine(backend, name));
        }
        String mine = checked.get(name);
        Long ago = mine != null ? Long.valueOf(0) : harness.get("signed_in_checked_ago") instanceof Number ? Long.valueOf(((Number) harness.get("signed_in_checked_ago")).longValue()) : null;
        String note = LinuxSignIns.note(signed, ago, "unknown".equals(mine) || (mine == null && signed == null && ago != null), AcpApp.deviceName(this));
        AgentChooser.State state = signed == null ? AgentChooser.State.UNSURE : signed ? AgentChooser.State.CONFIRMED : AgentChooser.State.SIGNED_OUT;
        return new AgentChooser.Entry(name, name, AcpWording.harnessName(name), state, note, checking.contains(name), signed != null && ago != null).lastTask(lastLine(backend, name));
    }

    private String lastLine(String backend, String name) {
        Map<String, String> lines = lastTasks.get(backend);
        return lines == null ? null : lines.get(name);
    }

    /** Runs the agent's own sign-in command on the device (Linux mode only, only when the user taps "Check"), then shows what it said. */
    private void check(final String harness) {
        if (!checking.add(harness)) return;
        final String backend = backendId;
        renderForm();
        worker.submit(new Runnable() { @Override public void run() {
            String state;
            try {
                state = AcpValues.str(AcpApp.link(AcpNewActivity.this, backend).checkSignIn(harness), "state");
            } catch (IOException unavailable) {
                state = "unknown"; // not reached, or no answer: never taken for "signed out"
            }
            final String got = LinuxSignIns.known(state) ? state : "unknown";
            main.post(new Runnable() { @Override public void run() {
                checking.remove(harness);
                if (destroyed || !backend.equals(backendId)) return;
                checked.put(harness, got);
                if (showingForm && !sending) renderForm();
            } });
        } });
    }

    private void renderForm() {
        showingForm = true;
        form.removeAllViews();
        List<AcpBackends.Backend> usable = AcpBackends.usable(backends);
        boolean both = usable.size() > 1;
        if (!both && !usable.isEmpty()) backendId = usable.get(0).id;
        List<Map<String, Object>> options = offered(backendId);
        if (!decided && !both) { // the one-sign-in rule, and "Use this agent now": once per visit, so Back from the conversation shows the list
            List<Map<String, Object>> choosable = new ArrayList<>();
            for (Map<String, Object> harness : options) if (!Boolean.FALSE.equals(signedOf(backendId, harness))) choosable.add(harness);
            String go = AcpPick.direct(choosable, wanted);
            if (go != null) { decided = true; begin(go); return; }
        }
        if (both) {
            form.addView(Ui.text(this, AcpWording.WHERE_TITLE, 16, Ui.TEXT, true));
            form.addView(WhereChooser.build(this, usable, backendId, true, new WhereChooser.Listener() {
                @Override public void chosen(String id) { backendId = id; renderForm(); }
            }), Ui.wide(this, 2));
        }
        if (AcpBackends.vmNeedsSetup(backends)) form.addView(Ui.text(this, AcpWording.vmNotSetUp(AcpApp.deviceName(this)), 13, Ui.MUTED, false), Ui.wide(this, 4));
        if (status != null && status.getParent() == null && status.getText().length() > 0) form.addView(status, Ui.wide(this, 4)); // a failure of the last try stays said
        if (options.isEmpty()) {
            if (off.contains(backendId) || usable.isEmpty()) {
                oneShot(); // the device cannot hold a conversation: one task at a time is what it offers (D44; R2-24)
            } else if (unreachable.contains(backendId)) {
                form.addView(Ui.text(this, Wording.unreachable(AcpApp.deviceName(this)), 15, Ui.BAD, false), Ui.wide(this, 4));
                form.addView(Ui.button(this, Ui.Kind.TONAL, Wording.TRY_NOW, new View.OnClickListener() {
                    @Override public void onClick(View view) { showChecking(); load(); }
                }), Ui.wide(this, 8));
            } else if (!available(backendId).isEmpty()) {
                form.addView(Ui.text(this, Wording.NO_SIGNED_IN, 15, Ui.TEXT, false), Ui.wide(this, 4));
                form.addView(signInButton(), Ui.wide(this, 8));
            } else {
                oneShot(); // no agent can hold a conversation here (none packaged, or the vault keeps them): the one-task path
            }
            return;
        }
        form.addView(Ui.text(this, AcpWording.WHICH_AGENT, 16, Ui.TEXT, true), Ui.wide(this, 12));
        List<AgentChooser.Entry> entries = new ArrayList<>();
        for (Map<String, Object> harness : options) entries.add(entryOf(backendId, harness));
        final boolean vm = AcpLink.VM.equals(backendId);
        LinearLayout list = AgentChooser.build(this, entries, null, new AgentChooser.Listener() {
            @Override public void chosen(String id) { begin(id); } // the card is the action
        }, vm ? new AgentChooser.Checker() { @Override public void check(String id) { AcpNewActivity.this.check(id); } } : null);
        form.addView(list, Ui.wide(this, 2));
        form.addView(Ui.text(this, Wording.BRAND_DISCLAIMER, Ui.SP_CAPTION, Ui.MUTED, false), Ui.wide(this, 12));
    }

    private View signInButton() {
        return Ui.button(this, Ui.Kind.PRIMARY, AcpWording.OPEN_SIGN_IN, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(AcpNewActivity.this, PhoneActivity.class)); }
        });
    }

    /** The one-task block: only where conversations are not available (R2-24), with what it is in plain words. */
    private void oneShot() {
        LinearLayout card = AcpViews.panel(this, Ui.CODE_BG, 12);
        card.addView(Ui.text(this, AcpWording.oneShotExplained(AcpApp.deviceName(this)), 15, Ui.TEXT, false));
        card.addView(Ui.button(this, Ui.Kind.PRIMARY, AcpWording.ONE_SHOT_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(AcpNewActivity.this, TaskActivity.class)); finish(); }
        }), Ui.wide(this, 8));
        form.addView(card, Ui.wide(this, 8));
    }

    // --- making the conversation ---------------------------------------------------------------------------------------------------------

    private String openingLine(String harness) { return AcpWording.opening(AcpWording.harnessName(harness), AcpApp.deviceName(this)); }

    /** Makes the session with no message: the user writes the first one in the conversation, where the model can be seen and changed first. */
    private void begin(final String harness) {
        if (continuesInApp(harness) && AcpContinuePrefs.on(this) && !AcpContinuePrefs.explained(this)) { explainContinue(new Runnable() { @Override public void run() { begin(harness); } }); return; } // never made with it on before it was explained
        Map<String, Object> config = new HashMap<String, Object>();
        for (Map<String, Object> entry : available(backendId)) if (harness.equals(AcpValues.str(entry, "name"))) config.putAll(AcpValues.map(entry, "recommended_config")); // the host names the test model, not this app
        String preferredModel = AcpModelPrefs.model(this, harness);
        if (preferredModel != null && !preferredModel.isEmpty()) config.put("model", preferredModel);
        if (AcpVibeMode.applies(harness)) config.put("mode", AcpVibePrefs.startMode(this)); // wide permission (the task-folder profile) unless the user chose "Ask first" on this phone for this device
        String pin = AcpApp.pin(this);
        if (pin == null) { say(Wording.UNPAIRED, true); return; }
        boolean toApp = continuesInApp(harness) && AcpContinuePrefs.on(this) && AcpContinuePrefs.explained(this); // docs/ACP.md 6.10: on for a new task of an agent with a native app, after the one explanation
        AcpRecords.PendingCreate pending = new AcpRecords.PendingCreate("k-" + AcpLink.token(20), backendId, harness, "", "", "p-" + AcpLink.token(14),
            config, System.currentTimeMillis(), null, pin, AcpApp.preferences(this).snapshot(), toApp); // the list as it is now, kept with the request: a retry sends the same file and note
        if (!records.setPendingCreate(pending)) { say(AcpWording.CANNOT_SAVE, true); return; }
        showSending(openingLine(harness));
        run(pending);
    }

    /** True when the host says this agent can hand a task to its own app (the app's broker: Claude). Never in Linux mode, which does not offer it. */
    private boolean continuesInApp(String harness) {
        if (AcpLink.VM.equals(backendId)) return false;
        for (Map<String, Object> entry : available(backendId)) if (harness.equals(AcpValues.str(entry, "name"))) return AcpContinuePrefs.applies(entry);
        return false;
    }

    /** The one-time explanation of what Continue in the Claude app sends and where; leaving it with Back or a tap outside makes nothing and shows the list again. */
    private void explainContinue(final Runnable then) {
        new AlertDialog.Builder(this).setTitle(AcpWording.CONTINUE_TITLE).setMessage(AcpWording.continueExplain(AcpApp.deviceName(this)))
            .setPositiveButton(AcpWording.CONTINUE_KEEP_ON, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) { AcpContinuePrefs.markExplained(AcpNewActivity.this); AcpContinuePrefs.remember(AcpNewActivity.this, true); then.run(); }
            })
            .setNegativeButton(AcpWording.CONTINUE_TURN_OFF, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) { AcpContinuePrefs.markExplained(AcpNewActivity.this); AcpContinuePrefs.remember(AcpNewActivity.this, false); then.run(); }
            })
            .setOnCancelListener(new DialogInterface.OnCancelListener() { @Override public void onCancel(DialogInterface dialog) { renderForm(); } }).show();
    }

    /** The button under Claude in New task: the default for new tasks, which the task's own switch changes too. Turning on is explained first, once. */
    private void chooseContinue(final boolean on) {
        if (on && !AcpContinuePrefs.explained(this)) { explainContinue(new Runnable() { @Override public void run() { renderForm(); } }); return; }
        AcpContinuePrefs.remember(this, on);
        renderForm();
    }

    /** A line under the list (a failure), kept when the list is drawn again. */
    private void say(String text, boolean bad) {
        if (status == null) status = Ui.text(this, "", 15, Ui.BAD, false);
        status.setText(text);
        status.setTextColor(bad ? Ui.BAD : Ui.MUTED);
        if (status.getParent() == null) form.addView(status, 0, Ui.wide(this, 4));
    }

    private void showSending(String text) {
        fence.begin();
        form.removeAllViews();
        showingForm = false;
        sending = true;
        LinearLayout row = AcpViews.working(this, text);
        status = AcpViews.workingText(row);
        form.addView(row, Ui.wide(this, 8));
        form.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.CANCEL, new View.OnClickListener() {
            @Override public void onClick(View view) { cancelled = true; }
        }), Ui.wide(this, 12));
    }

    private void tell(final String text) {
        main.post(new Runnable() { @Override public void run() { if (!destroyed && status != null) status.setText(text); } });
    }

    /** A request made for another device than the one this phone is paired with now: said, and the user chooses to move it or drop it. */
    private void hold(final AcpRecords.PendingCreate held) {
        fence.begin();
        sending = false;
        showingForm = false;
        form.removeAllViews();
        form.addView(Ui.text(this, AcpWording.pendingOtherDevice(AcpApp.deviceName(this)), 16, Ui.TEXT, false));
        final String pin = AcpApp.pin(this);
        final AcpRecords.PendingCreate moved = pin == null ? null : held.movedTo(pin, "k-" + AcpLink.token(20), "p-" + AcpLink.token(14));
        if (moved != null) {
            form.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.pendingMove(AcpApp.deviceName(this)), new View.OnClickListener() {
                @Override public void onClick(View view) {
                    if (!records.setPendingCreate(moved)) { form.addView(Ui.text(AcpNewActivity.this, AcpWording.CANNOT_SAVE, 15, Ui.BAD, false)); return; }
                    showSending(openingLine(moved.harness));
                    run(moved);
                }
            }), Ui.wide(this, 12));
        } else if (held.sessionId != null) {
            form.addView(Ui.text(this, AcpWording.PENDING_CREATED_THERE, 15, Ui.MUTED, false), Ui.wide(this, 8));
        }
        form.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.PENDING_DROP, new View.OnClickListener() {
            @Override public void onClick(View view) {
                records.clearPendingCreate();
                fence.end();
                decided = true; // the user is choosing now: show the list
                showChecking();
                load();
            }
        }), Ui.wide(this, 12));
    }

    /** Create (the same key every time), then the first message if a kept request has one (the same id every time), until the device has both or says no. */
    private void run(final AcpRecords.PendingCreate start) {
        cancelled = false;
        final AcpCreateFlow flow = new AcpCreateFlow(records, start, new AcpCreateFlow.Stop() {
            @Override public boolean stopped() { return cancelled || destroyed; }
        }, new AcpCreateFlow.Device() {
            @Override public String pin() { return AcpApp.pin(AcpNewActivity.this); }
        }, AcpApp.phoneName());
        worker.submit(new Runnable() { @Override public void run() {
            int attempt = 0;
            String failure = null;
            String openedId = null;
            boolean held = false;
            while (!cancelled && !destroyed) {
                try {
                    AcpCreateFlow.Result result = flow.step(AcpApp.link(AcpNewActivity.this, flow.pending.backend));
                    if (result == AcpCreateFlow.Result.OPENED) openedId = flow.pending.sessionId;
                    else if (result == AcpCreateFlow.Result.HELD) held = true;
                    break;
                } catch (PhoneLink.NotPairedException unpaired) {
                    failure = Wording.UNPAIRED;
                    break;
                } catch (AcpLink.Failure refused) {
                    if ("idempotency_pending".equals(refused.code)) { sleep(1000); continue; }
                    if (!refused.transientFailure()) { failure = AcpWording.createRefused(refused.code, refused.getMessage(), AcpApp.deviceName(AcpNewActivity.this)); break; }
                    attempt++;
                } catch (IOException noAnswer) {
                    attempt++;
                }
                if (attempt > 0) {
                    tell(AcpWording.tryingAgain(AcpApp.deviceName(AcpNewActivity.this)));
                    sleep(RETRY_MILLIS[Math.min(attempt - 1, RETRY_MILLIS.length - 1)]);
                }
                if (System.currentTimeMillis() - flow.pending.sinceMillis > AcpRecords.PENDING_MAX_MILLIS) { failure = AcpWording.gaveUp(AcpApp.deviceName(AcpNewActivity.this)); break; }
            }
            final String shownFailure = failure;
            final String id = openedId;
            final boolean holdIt = held;
            final AcpRecords.PendingCreate last = flow.pending;
            // A session made with no message is an empty one from the moment the device made it: if nothing is ever written in it, it is discarded.
            if (last.sessionId != null && last.prompt.isEmpty()) records.markBlank(AcpRecords.key(last.backend, last.sessionId), System.currentTimeMillis());
            main.post(new Runnable() { @Override public void run() {
                if (destroyed) return; // the request stays, with its session id if it got one: the next visit goes on from there
                sending = false;
                fence.end();
                if (id != null) {
                    records.clearPendingCreate();
                    records.acted(AcpRecords.key(last.backend, id), System.currentTimeMillis());
                    startActivity(new Intent(AcpNewActivity.this, AcpSessionActivity.class).putExtra(AcpSessionActivity.EXTRA_BACKEND, last.backend)
                        .putExtra(AcpSessionActivity.EXTRA_ID, id).putExtra(AcpSessionActivity.EXTRA_HARNESS, last.harness).putExtra(AcpSessionActivity.EXTRA_NEW, last.prompt.isEmpty()));
                    finish();
                    return;
                }
                if (holdIt) { hold(last); return; }
                String made = null;
                if (cancelled || shownFailure != null) {
                    // A cancel drops the request. A session the device already made stays on the board (with a message only if one was sent), and an empty one is discarded by the next sweep.
                    if (last.sessionId != null) {
                        records.acted(AcpRecords.key(last.backend, last.sessionId), System.currentTimeMillis());
                        if (cancelled && !last.prompt.isEmpty()) made = AcpWording.cancelledAfterCreate(AcpApp.deviceName(AcpNewActivity.this));
                    }
                    records.clearPendingCreate();
                }
                decided = true; // after a cancel or a failure the list is shown, never the same agent again by itself
                status = null;
                renderForm();
                if (made != null) say(made, false);
                if (shownFailure != null) say(shownFailure, true);
            } });
        } });
    }

    private static void sleep(long millis) {
        try { Thread.sleep(millis); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
    }
}
