package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.DocumentsContract;
import android.text.InputFilter;
import android.text.InputType;
import android.util.Base64;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * The task screen of the daily phone (docs/JOB_API.md; owner decision D28: a task is one-shot, there are no follow-ups). It talks to
 * the agent device only through a {@link Link}, as {@link PhoneActivity} does, and is opened from that screen's home while connected.
 *
 *   - compose: which agent (the account state from GET /v1/accounts, the first signed-in one preselected), the prompt, Send;
 *   - sending: POST /v1/jobs {"harness","prompt","timeout"} with a random Idempotency-Key. The same key and body are sent again after
 *     a timeout or a connection error (a growing pause), for up to one hour; a request older than that is never sent again. The key
 *     and the body are kept in this app's private preferences until the device answers 201 or 200, so leaving and coming back resumes;
 *   - tracking: GET /v1/jobs/<id> about once a second while the screen is in front, the state in plain words, the {@code log_tail}
 *     as plain text (never HTML, never links), Cancel while the job is queued or running. A 404 for the job means the device restarted
 *     and the result is unknown: the task is never sent again. The last answer of a finished job is kept too;
 *   - files: after the end, GET /v1/jobs/<id>/files streamed into a document the user picks. The tar is not unpacked (JOB_API: unpacking
 *     safely is an open point); only its headers are read, to list the names and sizes and to check that it ends with tar's marker.
 *
 * Every word is in {@link Wording}; what the job printed and the names in the archive are data from the device and are shown as text.
 */
public final class TaskActivity extends Activity {
    static final String PREFS = "phone_task";
    private static final String ASKED_PREFS = "phone_task_asked";
    private static final int SAVE_REQUEST = 21, TIMEOUT_SECONDS = 1800, PROMPT_LIMIT = 20_000, MAX_LISTED = 200, LOG_BOX_DP = 260;
    private static final long TICK_MILLIS = 1000, GIVE_UP_MILLIS = 60 * 60_000L;
    private static final long[] RETRY_MILLIS = {2000, 4000, 8000, 15_000, 30_000};
    private static final int STAGE_COMPOSE = 0, STAGE_SENDING = 1, STAGE_TRACK = 2;

    /** The offered agents (not the paused ones): the ids of the job API and the names the sign-in cards use. */
    private static final String[] HARNESSES = HarnessModules.offered("codex", "claude", "agy", "pi", "omp", "vibe");
    private static final String[] NAMES = names();

    private static String[] names() {
        String[] all = {Wording.CODEX, Wording.CLAUDE_CODE, Wording.ANTIGRAVITY, Wording.PI, Wording.OH_MY_PI, Wording.MISTRAL_VIBE};
        String[] ids = {"codex", "claude", "agy", "pi", "omp", "vibe"};
        java.util.List<String> out = new java.util.ArrayList<>();
        for (int i = 0; i < ids.length; i++) if (!HarnessModules.paused(ids[i])) out.add(all[i]);
        return out.toArray(new String[0]);
    }

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private Link link;
    private TaskRecord record;
    private boolean resumed;
    private int stage;

    private LinearLayout body;
    private TextView connection;

    // Compose.
    private String chosen; // the agent chosen in the list ({@link #HARNESSES} id), null when none is offered
    private LinearLayout chooserBox;
    private Button sendButton;
    private boolean accountsFailed;
    private EditText promptBox;
    private TextView composeNote;
    private JSONObject accounts;
    private boolean userChose;
    private String draftPrompt = "", draftHarness, composeProblem;

    // Sending.
    private int attempts;
    private boolean sending, gaveUp, destroyed, revoked;
    private TaskRecord.State shownState = TaskRecord.State.NONE;

    // Tracking.
    private String jobId, pollNote;
    private long sentAt;
    private JSONObject lastJob, finalJob;
    private boolean lost, polling, stopping;
    private final PollPace pace = new PollPace(); // how soon the next poll of the job comes: fast while its answers change, slower when they do not

    // The files.
    private boolean saving, filesGood;
    private String filesNote = "", filesText = "";

    // The progress views (sending and tracking).
    private TextView stateLine, detailLine, logTitle, logText, filesLine, filesList;
    private ScrollView logScroll;
    private Button cancelButton, saveButton, newButton, reportButton;
    private String askedHarness; // the agent of the task on screen (the job API's id), for a report; null when not known
    private LinearLayout awayBox; // the away-from-home card, under a task that ended well (D31)
    private boolean awayCardShown;
    private String shownLog;

    private static TaskRecord shared;
    private static final AtomicInteger downloads = new AtomicInteger(); // downloads running in this process

    /** The one task record of this process, over this app's private preferences: every screen reads and changes the same one. */
    static synchronized TaskRecord record(Context context) {
        if (shared == null) {
            final SharedPreferences kept = context.getApplicationContext().getSharedPreferences(PREFS, MODE_PRIVATE);
            shared = new TaskRecord(new TaskRecord.Store() {
                @Override public String get(String name) { return kept.getString(name, null); }

                @Override public boolean commit(Map<String, String> values) {
                    SharedPreferences.Editor edit = kept.edit().clear();
                    for (Map.Entry<String, String> each : values.entrySet()) edit.putString(each.getKey(), each.getValue());
                    return edit.commit();
                }
            });
        }
        return shared;
    }

    /** Drops the kept task (a test run starts with none). */
    static void forget(Context context) {
        record(context).clear();
        dropAsked(context);
    }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        record = record(this);
        cleanStaging();
        ScrollView scroll = new ScrollView(this);
        LinearLayout page = Ui.column(this);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad, pad, pad);
        page.addView(Ui.text(this, Wording.TASK_TITLE, 24, Ui.TEXT, true));
        connection = Ui.text(this, "", 15, Ui.NEEDS_WORD, false);
        connection.setVisibility(View.GONE);
        page.addView(connection, Ui.wide(this, 8));
        body = Ui.column(this);
        page.addView(body, Ui.wide(this, 8));
        scroll.addView(page);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        try {
            link = Link.App.get(this);
        } catch (IOException keyProblem) {
            link = null;
            body.addView(Ui.text(this, Wording.PAIR_FAILED, 16, Ui.BAD, false));
            return;
        }
        if (saved != null) {
            draftPrompt = saved.getString("draft_prompt", "");
            draftHarness = saved.getString("draft_harness");
        }
        load();
        render();
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (stage != STAGE_COMPOSE || promptBox == null) return;
        out.putString("draft_prompt", promptBox.getText().toString());
        if (chosen != null) out.putString("draft_harness", chosen);
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        if (link == null) return;
        link.setObserver(new PhoneLink.Listener() {
            @Override public void onConnection(PhoneLink.Connection state) {
                main.post(new Runnable() { @Override public void run() { if (resumed) updateConnection(); } });
            }
        });
        link.start();
        updateConnection();
        showProgress();
        main.postDelayed(ticker, TICK_MILLIS);
        if (stage == STAGE_COMPOSE) loadAccounts();
        else if (stage == STAGE_SENDING) sendNow();
        else pollFresh();
    }

    @Override protected void onPause() {
        resumed = false;
        main.removeCallbacks(ticker);
        main.removeCallbacks(pollTask);
        main.removeCallbacks(sendTask);
        if (link != null) { link.setObserver(null); link.stop(); }
        super.onPause();
    }

    @Override protected void onDestroy() {
        destroyed = true;
        main.removeCallbacks(ticker);
        main.removeCallbacks(pollTask);
        main.removeCallbacks(sendTask);
        worker.shutdownNow();
        super.onDestroy();
    }

    // --- what is kept ----------------------------------------------------------------------------------------------------------

    /** The screen follows the record: nothing (compose), a request not yet taken (sending), a job (tracking). */
    private void load() {
        TaskRecord.Snapshot kept = record.get();
        shownState = kept.state;
        jobId = kept.jobId;
        sentAt = kept.since;
        finalJob = null;
        if (kept.finalJson != null) {
            try { finalJob = new JSONObject(kept.finalJson); } catch (JSONException unreadable) { finalJob = null; }
        }
        switch (kept.state) {
            case NONE: stage = STAGE_COMPOSE; break;
            case TRACKING: stage = STAGE_TRACK; break;
            default: stage = STAGE_SENDING; break;
        }
        gaveUp = kept.state == TaskRecord.State.PENDING && System.currentTimeMillis() - kept.since >= GIVE_UP_MILLIS;
    }

    /** The record changed (a reply, a revocation, a user action): the screen is brought in line with it. No request is made except from a pending one. */
    private void follow() {
        int was = stage;
        load();
        if (stage == STAGE_TRACK && was != STAGE_TRACK) {
            lastJob = null; lost = false; stopping = false; pollNote = null; revoked = false;
            filesNote = ""; filesText = ""; filesGood = false;
            draftPrompt = ""; draftHarness = null; userChose = false; composeProblem = null; accountsFailed = false;
        }
        if (stage != was) {
            render();
            if (stage == STAGE_COMPOSE) loadAccounts();
        }
        showProgress();
        if (stage == STAGE_TRACK) pollFresh(); else if (stage == STAGE_SENDING) sendNow();
    }

    // --- the screens -----------------------------------------------------------------------------------------------------------

    private void render() {
        body.removeAllViews();
        chooserBox = null; promptBox = null; composeNote = null;
        stateLine = null; detailLine = null; logTitle = null; logText = null; logScroll = null;
        filesLine = null; filesList = null; cancelButton = null; saveButton = null; newButton = null; reportButton = null;
        shownLog = null;
        if (stage == STAGE_COMPOSE) buildCompose(); else { buildProgress(); showProgress(); }
    }

    private void buildCompose() {
        body.addView(Ui.text(this, Wording.TASK_WHICH_AGENT, 18, Ui.TEXT, true));
        chooserBox = Ui.column(this);
        body.addView(chooserBox, Ui.wide(this, 4));
        fillChooser();

        body.addView(Ui.text(this, Wording.TASK_PROMPT_LABEL, 18, Ui.TEXT, true), Ui.wide(this, 16));
        promptBox = new EditText(this);
        promptBox.setHint(Wording.TASK_PROMPT_HINT);
        promptBox.setMinLines(5);
        promptBox.setGravity(Gravity.TOP | Gravity.START);
        promptBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        promptBox.setFilters(new InputFilter[] {new InputFilter.LengthFilter(PROMPT_LIMIT)});
        promptBox.setText(draftPrompt);
        body.addView(promptBox, Ui.wide(this, 4));
        composeNote = Ui.text(this, composeProblem == null ? "" : composeProblem, 15, Ui.BAD, false);
        body.addView(composeNote, Ui.wide(this, 8));
        sendButton = Ui.button(this, Ui.Kind.PRIMARY, Wording.SEND, new View.OnClickListener() {
            @Override public void onClick(View view) { startSend(); }
        });
        sendButton.setVisibility(chosen != null ? View.VISIBLE : View.GONE); // nothing to send to: no disabled button
        body.addView(sendButton, Ui.wide(this, 8));
    }

    /**
     * The list of agents: confirmed signed-in first, then a "Not sure yet" group of the ones the phone cannot confirm; an agent that is signed
     * out is never listed. While the account list has not come, or could not be fetched, the list says so (that is not "no one is signed in").
     */
    private void fillChooser() {
        chooserBox.removeAllViews();
        if (accounts == null) {
            chosen = null;
            if (accountsFailed) {
                chooserBox.addView(Ui.text(this, Wording.unreachable(deviceName()), 15, Ui.BAD, false));
                chooserBox.addView(Ui.button(this, Ui.Kind.TONAL, Wording.TRY_NOW, new View.OnClickListener() {
                    @Override public void onClick(View view) { accountsFailed = false; fillChooser(); loadAccounts(); }
                }), Ui.wide(this, 8));
            } else {
                chooserBox.addView(Ui.text(this, Wording.ACCOUNT_CHECKING, 15, Ui.MUTED, false));
            }
            return;
        }
        java.util.List<AgentChooser.Entry> entries = new java.util.ArrayList<>();
        for (int i = 0; i < HARNESSES.length; i++) {
            String state = accountState(HARNESSES[i]);
            if ("signed_in".equals(state)) entries.add(new AgentChooser.Entry(HARNESSES[i], HARNESSES[i], NAMES[i], true));
            else if (!"signed_out".equals(state)) entries.add(new AgentChooser.Entry(HARNESSES[i], HARNESSES[i], NAMES[i], false));
        }
        if (entries.isEmpty()) {
            chosen = null;
            chooserBox.addView(Ui.text(this, Wording.NO_SIGNED_IN, 15, Ui.TEXT, false));
            chooserBox.addView(Ui.button(this, Ui.Kind.PRIMARY, AcpWording.OPEN_SIGN_IN, new View.OnClickListener() {
                @Override public void onClick(View view) { startActivity(new Intent(TaskActivity.this, PhoneActivity.class)); }
            }), Ui.wide(this, 8));
        } else {
            String keep = chosen != null ? chosen : draftHarness;
            AgentChooser.Listener listener = new AgentChooser.Listener() {
                @Override public void chosen(String id) { chosen = id; userChose = true; }
            };
            chooserBox.addView(AgentChooser.build(this, entries, keep, listener));
            chosen = null;
            for (AgentChooser.Entry entry : entries) if (entry.id.equals(keep)) chosen = keep;
            if (chosen == null) for (AgentChooser.Entry entry : entries) if (chosen == null && entry.confirmed()) chosen = entry.id;
            if (chosen == null) chosen = entries.get(0).id;
        }
        chooserBox.addView(Ui.text(this, Wording.BRAND_DISCLAIMER, Ui.SP_CAPTION, Ui.MUTED, false), Ui.wide(this, 8));
        if (sendButton != null) sendButton.setVisibility(chosen != null ? View.VISIBLE : View.GONE);
    }

    private static int indexOfHarness(String harness) {
        for (int i = 0; harness != null && i < HARNESSES.length; i++) if (HARNESSES[i].equals(harness)) return i;
        return -1;
    }

    /** "signed_in", "signed_out" or "unknown" for one agent, or null while the account list has not come. */
    private String accountState(String harness) {
        JSONArray list = accounts == null ? null : accounts.optJSONArray("accounts");
        if (list == null) return null;
        for (int i = 0; i < list.length(); i++) {
            JSONObject entry = list.optJSONObject(i);
            if (entry != null && harness.equals(entry.optString("harness"))) return entry.optBoolean("installed", true) ? entry.optString("state", "unknown") : "signed_out"; // not downloaded to the device: it cannot take a task
        }
        return "unknown";
    }

    private void loadAccounts() {
        if (destroyed) return;
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            JSONObject reply = null;
            try {
                PhoneLink.Reply answer = used.call("GET", "/v1/accounts", null);
                if (answer.status == 200) reply = new JSONObject(answer.text());
            } catch (IOException | JSONException unavailable) {
                reply = null; // the list then says it could not be fetched
            }
            final JSONObject shown = reply;
            main.post(new Runnable() { @Override public void run() {
                if (shown == null) {
                    if (accounts == null) accountsFailed = true; // an older answer stays on screen
                } else {
                    accounts = shown;
                    accountsFailed = false;
                }
                if (stage != STAGE_COMPOSE || chooserBox == null) return;
                fillChooser(); // the draft in the message box is not touched
            } });
        } });
    }

    // --- sending ---------------------------------------------------------------------------------------------------------------

    private void startSend() {
        if (promptBox == null) return;
        String prompt = promptBox.getText().toString().trim();
        if (prompt.isEmpty()) { composeNote.setText(Wording.TASK_EMPTY); return; }
        if (chosen == null) { composeNote.setText(Wording.NO_SIGNED_IN); return; }
        int pick = indexOfHarness(chosen);
        String request;
        try {
            request = new JSONObject().put("harness", HARNESSES[pick]).put("prompt", prompt).put("timeout", TIMEOUT_SECONDS).toString();
        } catch (JSONException bad) {
            composeNote.setText(Wording.taskNotSent(deviceName()));
            return;
        }
        PhoneLink.Pairing pairing = link.paired();
        if (pairing == null || link.connection().state == PhoneLink.State.UNPAIRED) { composeNote.setText(Wording.UNPAIRED); return; }
        InputMethodManager keyboard = getSystemService(InputMethodManager.class);
        if (keyboard != null) keyboard.hideSoftInputFromWindow(promptBox.getWindowToken(), 0);
        draftPrompt = prompt;
        draftHarness = HARNESSES[pick];
        composeProblem = null;
        String key = newKey();
        // Kept before the first byte leaves, so a restart in the middle resumes with the same key. Without a durable record nothing is sent.
        long since = System.currentTimeMillis();
        keepAsked(since, HARNESSES[pick], prompt);
        if (!record.begin(key, request, pairing.devicePin, since)) {
            if (record.get().state != TaskRecord.State.NONE) { follow(); return; } // a late reply changed what is kept: the screen shows that
            composeProblem = Wording.TASK_NOT_KEPT;
            composeNote.setText(composeProblem);
            return;
        }
        attempts = 0;
        follow();
    }

    /** 32 characters of [A-Za-z0-9_-], random, one per user action (JOB_API: 16 to 64). */
    private static String newKey() {
        byte[] random = new byte[24];
        new SecureRandom().nextBytes(random);
        return Base64.encodeToString(random, Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP);
    }

    private final Runnable sendTask = new Runnable() { @Override public void run() { sendNow(); } };

    /** One try of POST /v1/jobs with the kept key and body. The record is settled on the worker, whether or not a screen is still there. */
    private void sendNow() {
        TaskRecord.Snapshot kept = record.get();
        if (!resumed || destroyed || sending || kept.state != TaskRecord.State.PENDING || gaveUp) return;
        PhoneLink.Pairing pairing = link.paired();
        if (pairing == null || !kept.pin.equals(pairing.devicePin)) return; // another device, or none: never sent from here
        if (System.currentTimeMillis() - kept.since >= GIVE_UP_MILLIS) { gaveUp = true; showProgress(); return; } // never retry a request older than one hour
        sending = true;
        final String key = kept.key, pin = kept.pin;
        final byte[] payload = kept.body.getBytes(StandardCharsets.UTF_8);
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            int status = -1;
            try {
                PhoneLink.Reply reply = used.call("POST", "/v1/jobs", payload, key);
                status = reply.status;
                if (status == 201 || status == 200) {
                    String id = new JSONObject(reply.text()).optString("id", null);
                    if (TaskRecord.validId(id)) record.accepted(key, id); // a valid id wins in any state that still holds the key; it is followed in memory even if the write fails
                }
            } catch (PhoneLink.NotPairedException unpaired) {
                record.revoked(pin); // the request may or may not have been taken: never sent again, the key kept for a late answer
                status = -1;
            } catch (IOException | JSONException unavailable) {
                status = -1; // no answer, or one that was not understood: the same key and body go again, and the device replays the first job
            }
            boolean retry = status == -1 || status == 409 || status >= 500 || status == 200 || status == 201;
            if (status == 422) record.conflict(key); // the key belongs to other bytes: the device may hold a task, never sent again
            else if (!retry) record.refused(key); // 400 and the like: sending the same thing again cannot work
            final boolean declined = !retry && status != 422;
            main.post(new Runnable() { @Override public void run() { answered(declined); } });
        } });
    }

    private void answered(boolean declined) {
        sending = false;
        if (destroyed) return;
        TaskRecord.Snapshot kept = record.get();
        if (kept.state != TaskRecord.State.PENDING) { // taken, conflicted, revoked or refused: the record says which
            if (declined && kept.state == TaskRecord.State.NONE) composeProblem = Wording.taskNotSent(deviceName());
            follow();
            return;
        }
        // No answer, a first request still being handled (409), the device's own trouble, or a success that cannot be read (the job may exist):
        // the same key and body again, a little later.
        attempts++;
        showProgress();
        main.removeCallbacks(sendTask);
        if (resumed && !gaveUp) main.postDelayed(sendTask, RETRY_MILLIS[Math.min(attempts - 1, RETRY_MILLIS.length - 1)]);
    }

    /** True if a device other than the owner of the kept task is paired. */
    private boolean foreign() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing != null && !record.ownedBy(pairing.devicePin);
    }

    /**
     * What is kept belongs to the device it was made for. This device no longer knowing this phone makes a request in flight UNKNOWN (the
     * same call PhoneActivity makes); a job is no longer polled then, nor while another device is paired.
     */
    private void enforceOwner() {
        if (link == null || destroyed) return;
        PhoneLink.Pairing pairing = link.paired();
        boolean gone = pairing == null || link.connection().state == PhoneLink.State.UNPAIRED;
        if (gone) record.revoked(pairing == null ? null : pairing.devicePin);
        if (record.get().state != shownState) follow();
        if (stage != STAGE_TRACK) return;
        boolean was = revoked;
        boolean other = foreign();
        revoked = gone || other;
        if (gone) pollNote = Wording.UNPAIRED;
        else if (other) pollNote = Wording.taskOtherDevice(deviceName());
        else if (was) { pollNote = null; schedulePoll(); }
    }

    /** "New task" after the end, or to leave a task of unknown fate: nothing of the old one is kept. */
    private void newTask() {
        if (!record.clear()) { filesNote = Wording.TASK_NOT_CLEARED; filesText = ""; filesGood = false; showProgress(); return; }
        dropAsked(this);
        main.removeCallbacks(pollTask);
        main.removeCallbacks(sendTask);
        lastJob = null; lost = false; stopping = false; pollNote = null; revoked = false; attempts = 0;
        filesNote = ""; filesText = ""; filesGood = false;
        draftPrompt = ""; draftHarness = null; userChose = false; composeProblem = null;
        follow();
    }

    // --- tracking --------------------------------------------------------------------------------------------------------------

    private final Runnable pollTask = new Runnable() { @Override public void run() { pollNow(); } };

    private void schedulePoll() {
        main.removeCallbacks(pollTask);
        if (resumed && !destroyed && !revoked && stage == STAGE_TRACK && finalJob == null && !lost) main.postDelayed(pollTask, pace.delayMillis());
    }

    /** A poll that starts the fast pace again: the job was just sent, or the screen came back. */
    private void pollFresh() {
        pace.restart();
        pollNow();
    }

    /** One poll of the job on the worker; the next is scheduled after the answer, after {@link PollPace#delayMillis} (one second while the answers change). */
    private void pollNow() {
        if (!resumed || destroyed || revoked || stage != STAGE_TRACK || jobId == null || polling || finalJob != null || lost) return;
        polling = true;
        final String id = jobId;
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            JSONObject job = null;
            int code = 0;
            boolean refused = false;
            try {
                PhoneLink.Reply answer = used.call("GET", "/v1/jobs/" + id, null);
                code = answer.status;
                if (code == 200) job = new JSONObject(answer.text());
            } catch (PhoneLink.NotPairedException unpaired) {
                refused = true;
            } catch (IOException | JSONException unavailable) {
                code = -1;
            }
            final JSONObject shown = job;
            final int httpStatus = code;
            final boolean unpaired = refused;
            main.post(new Runnable() { @Override public void run() {
                polling = false;
                pace.polled(shown == null ? null : shown.toString());
                if (destroyed || stage != STAGE_TRACK || !id.equals(jobId)) return;
                if (unpaired) { revoked = true; pollNote = Wording.UNPAIRED; }
                else if (httpStatus == 404) { lost = true; pollNote = null; } // the device restarted: the result is unknown, and the task is never sent again
                else if (shown != null) applyJob(shown);
                else pollNote = Wording.unreachable(deviceName());
                showProgress();
                schedulePoll();
            } });
        } });
    }

    private static boolean isFinal(JSONObject job) {
        String state = job.optString("state");
        return state.equals("exited") || state.equals("cancelled") || state.equals("failed");
    }

    private void applyJob(JSONObject job) {
        lastJob = job;
        pollNote = null;
        if (isFinal(job)) {
            finalJob = job;
            stopping = false;
            record.finished(jobId, job.toString()); // if the write fails the screen still shows it, and a restart polls the job again
        }
    }

    private void cancelTask() {
        if (jobId == null || stopping || finalJob != null) return;
        stopping = true;
        pace.restart(); // the user is waiting for "stopped": look every second again, not every five
        schedulePoll();
        showProgress();
        final String id = jobId;
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            boolean failed = false;
            try {
                PhoneLink.Reply reply = used.call("POST", "/v1/jobs/" + id + "/cancel", "{}".getBytes(StandardCharsets.UTF_8));
                failed = reply.status != 200;
            } catch (IOException unavailable) {
                failed = true;
            }
            final boolean notStopped = failed;
            main.post(new Runnable() { @Override public void run() {
                if (!id.equals(jobId) || !notStopped) return;
                stopping = false;
                pollNote = Wording.unreachable(deviceName());
                showProgress();
            } });
        } });
    }

    /**
     * What was asked, kept beside the record (never inside it: the record rewrites its whole map and drops the body once the job is
     * tracked). It belongs to the record with the same {@code since}; anything else is stale and not shown.
     */
    private void keepAsked(long since, String harness, String prompt) {
        getSharedPreferences(ASKED_PREFS, MODE_PRIVATE).edit().clear()
            .putLong("since", since).putString("harness", harness).putString("prompt", prompt).commit();
    }

    private static void dropAsked(Context context) {
        context.getApplicationContext().getSharedPreferences(ASKED_PREFS, MODE_PRIVATE).edit().clear().commit();
    }

    /** The agent's name and the prompt, above the state line; nothing when neither is known. */
    private void addAsked() {
        TaskRecord.Snapshot kept = record.get();
        String harness = null, prompt = null;
        SharedPreferences asked = getSharedPreferences(ASKED_PREFS, MODE_PRIVATE);
        if (asked.getLong("since", -1) == kept.since) { harness = asked.getString("harness", null); prompt = asked.getString("prompt", null); }
        if (prompt == null && kept.body != null) {
            try {
                JSONObject request = new JSONObject(kept.body);
                harness = request.optString("harness", null);
                prompt = request.optString("prompt", null);
            } catch (JSONException ignored) { }
        }
        askedHarness = harness;
        if (prompt == null || prompt.isEmpty()) return;
        int index = indexOfHarness(harness);
        body.addView(Ui.text(this, index < 0 ? Wording.TASK_ASKED_UNNAMED : Wording.taskAsked(NAMES[index]), 16, Ui.TEXT, true));
        TextView said = Ui.text(this, Wording.askedExcerpt(prompt), 15, Ui.MUTED, false);
        said.setTextIsSelectable(true);
        body.addView(said, Ui.wide(this, 4));
    }

    private void buildProgress() {
        addAsked();
        stateLine = Ui.text(this, "", 20, Ui.TEXT, true);
        body.addView(stateLine, Ui.wide(this, 4));
        detailLine = Ui.text(this, "", 15, Ui.MUTED, false);
        body.addView(detailLine, Ui.wide(this, 4));
        cancelButton = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.CANCEL, new View.OnClickListener() { @Override public void onClick(View view) { cancelTask(); } });
        body.addView(cancelButton, Ui.wide(this, 12));

        logTitle = Ui.text(this, Wording.TASK_LOG_TITLE, 16, Ui.TEXT, true);
        body.addView(logTitle, Ui.wide(this, 16));
        logScroll = new ScrollView(this);
        logScroll.setBackgroundColor(Ui.SURFACE2);
        logScroll.setOnTouchListener(new View.OnTouchListener() {
            @Override public boolean onTouch(View view, MotionEvent event) { // the box scrolls inside the page
                view.getParent().requestDisallowInterceptTouchEvent(true);
                return false;
            }
        });
        logText = Ui.text(this, "", 13, Ui.TEXT, false);
        logText.setTypeface(Typeface.MONOSPACE);
        logText.setTextIsSelectable(true);
        int pad = Ui.dp(this, 8);
        logText.setPadding(pad, pad, pad, pad);
        logScroll.addView(logText);
        LinearLayout.LayoutParams box = Ui.wide(this, 4);
        box.height = Ui.dp(this, LOG_BOX_DP);
        body.addView(logScroll, box);

        saveButton = Ui.button(this, Ui.Kind.TONAL, Wording.SAVE_FILES, new View.OnClickListener() { @Override public void onClick(View view) { saveFiles(); } });
        body.addView(saveButton, Ui.wide(this, 12));
        filesLine = Ui.text(this, "", 15, Ui.TEXT, true);
        body.addView(filesLine, Ui.wide(this, 6));
        filesList = Ui.text(this, "", 13, Ui.MUTED, false);
        filesList.setTypeface(Typeface.MONOSPACE);
        body.addView(filesList, Ui.wide(this, 4));
        newButton = Ui.button(this, Ui.Kind.PRIMARY, Wording.NEW_TASK, new View.OnClickListener() { @Override public void onClick(View view) { newTask(); } });
        body.addView(newButton, Ui.wide(this, 16));
        awayBox = Ui.column(this);
        awayCardShown = false;
        body.addView(awayBox, Ui.wide(this, 4));
        // Play's AI-generated-content rule: the agent's output on this screen can be reported without leaving the app (PLAY_CONSOLE.md section 4).
        reportButton = Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.REPORT_SESSION, new View.OnClickListener() {
            @Override public void onClick(View view) { if (jobId != null) ReportSheet.show(TaskActivity.this, askedHarness, jobId); }
        });
        reportButton.setTextColor(Ui.MUTED);
        body.addView(reportButton, Ui.wide(this, 16));
    }

    /** What the job's answer says, in words. */
    private String jobLine(JSONObject job) {
        String state = job.optString("state");
        if (!isFinal(job) && stopping) return Wording.TASK_STOPPING;
        switch (state) {
            case "running": return Wording.TASK_WORKING;
            case "exited":
                if (job.optBoolean("timed_out", false)) return Wording.TASK_RAN_OUT;
                return job.optInt("exit", -1) == 0 ? Wording.TASK_FINISHED : Wording.TASK_ERROR;
            case "cancelled": return Wording.TASK_STOPPED;
            case "failed": return currentDevice() ? Wording.taskCouldNotRun(deviceName()) : Wording.TASK_COULD_NOT_RUN_OLD;
            default: return Wording.taskWaiting(deviceName()); // queued
        }
    }

    /** Whether the device paired now is the one that holds this task (a retained task survives unpairing and a new pairing). */
    private boolean currentDevice() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing != null && record.ownedBy(pairing.devicePin);
    }

    /** The paired device's name, or null when there is none. */
    private String deviceName() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing == null ? null : pairing.deviceName;
    }

    /** Draws the sending and tracking screens from the fields. In place: only the log and the file list are replaced, and only when they change. */
    private void showProgress() {
        if (stateLine == null) return;
        String line, detail = "";
        int color = Ui.TEXT;
        boolean showCancel = false, showLog = false, showSave = false, showNew = false, succeeded = false;
        String log = "";
        if (stage == STAGE_SENDING) {
            if (foreign()) { line = Wording.taskOtherDevice(deviceName()); color = Ui.BAD; showNew = true; }
            else if (shownState == TaskRecord.State.CONFLICT) { line = Wording.taskConflict(deviceName()); color = Ui.BAD; showNew = true; }
            else if (shownState == TaskRecord.State.UNKNOWN) { line = Wording.taskUnknownAfterRevoke(deviceName()); color = Ui.BAD; showNew = true; }
            else if (gaveUp) { line = Wording.taskSendUnknown(deviceName()); color = Ui.BAD; showNew = true; }
            else { line = Wording.taskSending(deviceName()); if (attempts > 0) detail = Wording.taskRetrying(deviceName()); }
        } else {
            JSONObject job = finalJob != null ? finalJob : lastJob;
            if (lost) {
                line = currentDevice() ? Wording.taskLost(deviceName()) : Wording.TASK_LOST_OLD; color = Ui.BAD; showNew = true;
            } else if (job == null) {
                line = stopping ? Wording.TASK_STOPPING : Wording.taskWaiting(deviceName());
                showCancel = !stopping;
                detail = pollNote != null ? pollNote : "";
                if (revoked) { showNew = true; detail = detail.isEmpty() ? Wording.TASK_OLD_DEVICE_NOTE : detail + '\n' + Wording.TASK_OLD_DEVICE_NOTE; }
            } else {
                boolean over = isFinal(job);
                String state = job.optString("state");
                line = jobLine(job);
                if (over) {
                    color = state.equals("exited") && !job.optBoolean("timed_out", false) && job.optInt("exit", -1) == 0 ? Ui.GOOD
                        : state.equals("cancelled") ? Ui.TEXT : Ui.BAD;
                    showSave = !saving;
                    succeeded = color == Ui.GOOD; // exit 0, not timed out: the first of these is when the away card is offered
                    showNew = true;
                } else {
                    showCancel = !stopping;
                    long seconds = Math.max(0, (System.currentTimeMillis() - sentAt) / 1000);
                    detail = pollNote != null ? pollNote : Wording.taskElapsed(seconds);
                    if (revoked) { showNew = true; detail = detail + '\n' + Wording.TASK_OLD_DEVICE_NOTE; }
                }
                showLog = !state.equals("queued");
                if (showLog) {
                    log = plain(job.optString("log_tail", ""));
                    if (log.isEmpty() && over) log = Wording.TASK_NO_OUTPUT;
                }
            }
        }
        stateLine.setText(line);
        stateLine.setTextColor(color);
        detailLine.setText(detail);
        detailLine.setVisibility(detail.isEmpty() ? View.GONE : View.VISIBLE);
        cancelButton.setVisibility(showCancel ? View.VISIBLE : View.GONE);
        logTitle.setVisibility(showLog ? View.VISIBLE : View.GONE);
        logScroll.setVisibility(showLog ? View.VISIBLE : View.GONE);
        if (showLog && !log.equals(shownLog)) {
            shownLog = log;
            logText.setText(log);
            logScroll.post(new Runnable() { @Override public void run() { if (logScroll != null) logScroll.fullScroll(View.FOCUS_DOWN); } });
        }
        saveButton.setVisibility(showSave ? View.VISIBLE : View.GONE);
        newButton.setVisibility(showNew ? View.VISIBLE : View.GONE);
        reportButton.setVisibility(showLog && jobId != null ? View.VISIBLE : View.GONE); // once the agent has output to report
        filesLine.setVisibility(filesNote.isEmpty() ? View.GONE : View.VISIBLE);
        filesLine.setText(filesNote);
        filesLine.setTextColor(filesGood ? Ui.GOOD : saving ? Ui.MUTED : Ui.BAD);
        filesList.setText(filesText);
        filesList.setVisibility(filesText.isEmpty() ? View.GONE : View.VISIBLE);
        updateAway(succeeded);
    }

    /**
     * D31: "after the first task succeeds". A task of the paired device that ended with exit 0 is written down (the first one counts), and the
     * card is shown under it while the user has not answered. Stage SENDING and a task of another device never count.
     */
    private void updateAway(boolean succeeded) {
        if (awayBox == null || link == null) return;
        PhoneLink.Pairing pairing = link.paired();
        String pin = record.get().pin;
        boolean mine = succeeded && pairing != null && pin != null && pin.equals(pairing.devicePin);
        AwaySetup setup = AwayActivity.setup(this);
        if (mine) setup.taskSucceeded(pin, System.currentTimeMillis());
        boolean show = mine && setup.cardVisible(pin);
        if (show == awayCardShown) return;
        awayCardShown = show;
        awayBox.removeAllViews();
        if (show) {
            awayBox.addView(AwayViews.card(this, pin, pairing.deviceName, new Runnable() {
                @Override public void run() { awayCardShown = false; awayBox.removeAllViews(); }
            }), Ui.wide(this, 8));
        }
    }

    /** The job's log as plain text: what a terminal would not show as letters (colour codes, other control characters) is left out. */
    static String plain(String text) {
        StringBuilder out = new StringBuilder(text.length());
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == 27) { // an escape sequence: ESC [ ... final byte, or ESC and one more character
                i++;
                if (i < text.length() && text.charAt(i) == '[') {
                    i++;
                    while (i < text.length() && (text.charAt(i) < 0x40 || text.charAt(i) > 0x7e)) i++;
                }
            } else if (c == '\n' || c == '\t') {
                out.append(c);
            } else if (c >= 32 && c != 127) {
                out.append(c);
            }
        }
        return out.toString();
    }

    // --- the connection line and the clock -------------------------------------------------------------------------------------

    private void updateConnection() {
        if (link == null) return;
        enforceOwner();
        PhoneLink.Pairing pairing = link.paired();
        PhoneLink.Connection state = link.connection();
        String text = "";
        if (pairing == null || state.state == PhoneLink.State.UNPAIRED) text = Wording.UNPAIRED;
        else if (state.state == PhoneLink.State.RECONNECTING) {
            text = Wording.reconnecting(pairing.deviceName);
            // D82, owner, 25 November 2026: a running task that loses the device away from home, with this phone's Tailscale on, names the device's Tailscale.
            boolean tracking = stage == STAGE_TRACK && jobId != null && finalJob == null && !lost && !revoked // the device still knows this task and this pairing owns it
                && lastJob != null && "running".equals(lastJob.optString("state")); // and its last answer said running, not queued
            String warning = tracking ? AwayOutage.warning(this, link, pairing.deviceName) : null;
            if (warning != null) text = Wording.reconnectingWarned(pairing.deviceName, warning);
        }
        connection.setText(text);
        connection.setVisibility(text.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            updateConnection();
            if (stage != STAGE_COMPOSE) showProgress();
            main.postDelayed(this, TICK_MILLIS);
        }
    };

    // --- the files -------------------------------------------------------------------------------------------------------------

    private void saveFiles() {
        if (jobId == null || saving) return;
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/x-tar");
        intent.putExtra(Intent.EXTRA_TITLE, Wording.filesName(jobId));
        try {
            startActivityForResult(intent, SAVE_REQUEST);
        } catch (ActivityNotFoundException none) {
            filesNote = Wording.TASK_FILES_NO_PICKER; filesText = ""; filesGood = false;
            showProgress();
        }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != SAVE_REQUEST || result != RESULT_OK || data == null || data.getData() == null) return;
        download(data.getData());
    }

    /**
     * Streams GET /v1/jobs/<id>/files into a private temporary file, reading the tar headers as the bytes go by. Only an archive that ends
     * with tar's end-of-archive marker is copied into the chosen document; anything else never reaches it. If a document that was already
     * written to cannot be removed after a failure, the words say so.
     */
    private void download(final Uri target) {
        if (jobId == null || saving || destroyed) return;
        saving = true;
        downloads.incrementAndGet();
        filesNote = Wording.TASK_FILES_SAVING; filesText = ""; filesGood = false;
        showProgress();
        final String id = jobId;
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            final TarScan scan = new TarScan();
            String failure = null;
            File temp = null;
            boolean written = false; // the chosen document has had bytes put into it
            boolean stagingLeft = false; // the private copy could not be removed
            try {
                temp = File.createTempFile("files-", ".tar", stagingDir());
                final OutputStream file = new FileOutputStream(temp);
                int status;
                try {
                    OutputStream sink = new OutputStream() {
                        @Override public void write(int value) throws IOException { write(new byte[] {(byte) value}, 0, 1); }

                        @Override public void write(byte[] data, int offset, int length) throws IOException {
                            file.write(data, offset, length);
                            scan.write(data, offset, length);
                        }
                    };
                    status = used.download("/v1/jobs/" + id + "/files", sink);
                } finally {
                    file.close();
                }
                if (status == 404) failure = Wording.taskFilesGone(deviceName());
                else if (status != 200) failure = Wording.TASK_FILES_FAILED;
                else if (!scan.complete()) failure = Wording.TASK_FILES_INCOMPLETE;
                if (failure == null) {
                    OutputStream out = getContentResolver().openOutputStream(target, "wt");
                    if (out == null) throw new IOException();
                    written = true;
                    InputStream in = new FileInputStream(temp);
                    try {
                        byte[] buffer = new byte[16 * 1024];
                        for (int n = in.read(buffer); n >= 0; n = in.read(buffer)) out.write(buffer, 0, n);
                        out.close();
                    } finally {
                        in.close();
                        try { out.close(); } catch (IOException ignored) { /* the first close already reported what mattered */ }
                    }
                }
            } catch (PhoneLink.NotPairedException refused) {
                failure = Wording.UNPAIRED;
            } catch (PhoneLink.DownloadException local) {
                failure = local.tooLarge ? Wording.TASK_FILES_TOO_BIG : Wording.TASK_FILES_FAILED;
            } catch (IOException broken) {
                failure = written || temp == null ? Wording.TASK_FILES_FAILED : scan.bytes > 0 ? Wording.TASK_FILES_INCOMPLETE : Wording.unreachable(deviceName());
            } catch (RuntimeException refusedByPicker) {
                failure = Wording.TASK_FILES_FAILED;
            } finally {
                if (temp != null && !temp.delete()) stagingLeft = true;
                downloads.decrementAndGet();
            }
            if (failure != null) {
                boolean removed = removeDocument(target);
                if (written && !removed) failure = Wording.TASK_FILES_LEFT;
            }
            final String problem = failure;
            final boolean leftOver = stagingLeft;
            main.post(new Runnable() { @Override public void run() {
                saving = false;
                if (problem != null) {
                    filesNote = problem; filesText = ""; filesGood = false;
                } else {
                    filesNote = Wording.filesSaved(scan.members);
                    filesGood = true;
                    StringBuilder lines = new StringBuilder();
                    for (int i = 0; i < scan.names.size(); i++) lines.append(Wording.fileLine(scan.names.get(i), scan.sizes.get(i))).append('\n');
                    if (scan.members > scan.names.size()) lines.append(Wording.moreFiles(scan.members - scan.names.size())).append('\n');
                    lines.append(Wording.TASK_FILES_ABOUT);
                    filesText = lines.toString();
                }
                if (leftOver) filesNote = filesNote + '\n' + Wording.TASK_STAGING_LEFT;
                showProgress();
            } });
        } });
    }

    /** Where downloads are staged: a directory of their own, so that what an interrupted one left can be found and removed. */
    private File stagingDir() throws IOException {
        File dir = new File(getCacheDir(), "task-files");
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException();
        return dir;
    }

    /** Removes what an earlier process left in the staging directory, unless a download is running in this one. */
    private void cleanStaging() {
        if (downloads.get() > 0) return;
        File[] left = new File(getCacheDir(), "task-files").listFiles();
        if (left == null) return;
        boolean stuck = false;
        for (File each : left) if (!each.delete()) stuck = true;
        if (stuck) { filesNote = Wording.TASK_STAGING_LEFT; filesGood = false; }
    }

    /** True if the document the picker made is gone. */
    private boolean removeDocument(Uri target) {
        try {
            return DocumentsContract.deleteDocument(getContentResolver(), target);
        } catch (Exception refused) {
            return false;
        }
    }

    /**
     * Reads a tar stream as it passes and keeps only what it needs: the names and sizes of the members (from the headers, with the PAX and
     * GNU long-name records applied) and whether it ended with tar's marker (two zero blocks after the last member). Nothing is unpacked,
     * and a header whose checksum is wrong makes the archive bad. What comes after the marker (the padding of the last record) is ignored.
     */
    private static final class TarScan {
        private static final int BLOCK = 512, CAPTURE_MAX = 64 * 1024;
        private final byte[] header = new byte[BLOCK];
        private final ByteArrayOutputStream captured = new ByteArrayOutputStream();
        private int have, zeroBlocks, kind;
        private long skip, captureLeft, nextSize = -1;
        private String nextName;
        private boolean ended, bad;
        long bytes;
        int members;
        final List<String> names = new ArrayList<>();
        final List<Long> sizes = new ArrayList<>();

        boolean complete() { return ended && !bad; }

        void write(byte[] data, int offset, int length) {
            bytes += length;
            while (length > 0 && !ended && !bad) {
                if (skip > 0) {
                    int n = (int) Math.min(skip, length);
                    if (captureLeft > 0) {
                        int taken = (int) Math.min(captureLeft, n);
                        captured.write(data, offset, taken);
                        captureLeft -= taken;
                    }
                    offset += n; length -= n; skip -= n;
                    if (skip == 0) dataOver();
                } else {
                    int n = Math.min(BLOCK - have, length);
                    System.arraycopy(data, offset, header, have, n);
                    have += n; offset += n; length -= n;
                    if (have == BLOCK) { have = 0; block(); }
                }
            }
        }

        private static long padded(long size) { return (size + BLOCK - 1) / BLOCK * BLOCK; }

        private void block() {
            boolean zero = true;
            for (byte each : header) if (each != 0) { zero = false; break; }
            if (zero) {
                if (++zeroBlocks >= 2) ended = true;
                return;
            }
            zeroBlocks = 0;
            if (!checksumHolds()) { bad = true; return; }
            int type = header[156] == 0 ? '0' : header[156];
            long own = number(124, 12);
            if (own < 0 || own > (1L << 50)) { bad = true; return; }
            if (type == 'x' || type == 'g' || type == 'L' || type == 'K') { // records about the next member: PAX, GNU long name
                kind = type;
                captured.reset();
                captureLeft = (type == 'x' || type == 'L') && own <= CAPTURE_MAX ? own : 0;
                skip = padded(own);
                if (skip == 0) dataOver();
                return;
            }
            String name = nextName != null ? nextName : headerName();
            long size = nextSize >= 0 ? nextSize : own;
            nextName = null;
            nextSize = -1;
            boolean noData = type >= '1' && type <= '6'; // links, devices, a directory, a FIFO
            if (size > (1L << 50)) { bad = true; return; }
            members++;
            if (names.size() < MAX_LISTED) {
                names.add(clean(name));
                sizes.add(noData ? -1L : size);
            }
            skip = noData ? 0 : padded(size);
        }

        private void dataOver() {
            byte[] data = captured.toByteArray();
            captured.reset();
            if (kind == 'L' && data.length > 0) {
                int end = 0;
                while (end < data.length && data[end] != 0) end++;
                nextName = new String(data, 0, end, StandardCharsets.UTF_8);
            } else if (kind == 'x') {
                pax(data);
            }
            kind = 0;
        }

        /** PAX records, "<length> <key>=<value>\n" each: only path and size matter here. */
        private void pax(byte[] data) {
            int position = 0;
            while (position < data.length) {
                int space = position;
                while (space < data.length && data[space] != ' ') space++;
                if (space >= data.length) return;
                long length;
                try { length = Long.parseLong(new String(data, position, space - position, StandardCharsets.UTF_8)); } catch (NumberFormatException notANumber) { return; }
                if (length < space - position + 2 || position + length > data.length) return;
                String record = new String(data, space + 1, (int) (position + length - space - 2), StandardCharsets.UTF_8);
                int equals = record.indexOf('=');
                if (equals > 0) {
                    String key = record.substring(0, equals), value = record.substring(equals + 1);
                    if (key.equals("path")) {
                        nextName = value;
                    } else if (key.equals("size")) {
                        try { nextSize = Long.parseLong(value); } catch (NumberFormatException ignored) { nextSize = -1; }
                    }
                }
                position += (int) length;
            }
        }

        private boolean checksumHolds() {
            long stored = number(148, 8);
            if (stored < 0) return false;
            long unsigned = 0, signed = 0;
            for (int i = 0; i < BLOCK; i++) {
                int value = i >= 148 && i < 156 ? ' ' : header[i];
                unsigned += value & 0xff;
                signed += value;
            }
            return stored == unsigned || stored == signed;
        }

        /** An octal field (leading spaces, digits, then NULs or spaces), or GNU's base-256 form; -1 if it is neither. */
        private long number(int offset, int length) {
            if ((header[offset] & 0x80) != 0) {
                long value = header[offset] & 0x7f;
                for (int i = 1; i < length; i++) {
                    if (value > (Long.MAX_VALUE >> 8)) return -1;
                    value = (value << 8) | (header[offset + i] & 0xff);
                }
                return value;
            }
            long value = 0;
            int i = offset, end = offset + length;
            while (i < end && header[i] == ' ') i++;
            for (; i < end && header[i] >= '0' && header[i] <= '7'; i++) value = value * 8 + (header[i] - '0');
            while (i < end && (header[i] == 0 || header[i] == ' ')) i++;
            return i == end ? value : -1;
        }

        private String text(int offset, int length) {
            int end = offset;
            while (end < offset + length && header[end] != 0) end++;
            return new String(header, offset, end - offset, StandardCharsets.UTF_8);
        }

        /** The name of the member: ustar's prefix and name; the old GNU format has no prefix. */
        private String headerName() {
            String name = text(0, 100);
            boolean ustar = header[257] == 'u' && header[258] == 's' && header[259] == 't' && header[260] == 'a' && header[261] == 'r' && header[262] == 0;
            if (ustar) {
                String prefix = text(345, 155);
                if (!prefix.isEmpty()) return prefix + "/" + name;
            }
            return name;
        }

        /** A name is the agent's to choose: control and invisible formatting characters become '?', and it is cut at 200 characters. */
        private static String clean(String name) {
            StringBuilder out = new StringBuilder();
            for (int i = 0; i < name.length() && out.length() < 200; i++) {
                char c = name.charAt(i);
                boolean hidden = c < 32 || c == 127 || Character.getType(c) == Character.FORMAT || Character.getType(c) == Character.CONTROL;
                out.append(hidden ? '?' : c);
            }
            return out.toString();
        }
    }
}
