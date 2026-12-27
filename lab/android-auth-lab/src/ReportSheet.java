package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.InputFilter;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

/**
 * The in-app report (Play's AI-generated-content rule: "report or flag offensive content to developers without needing to exit the app"): a dialog
 * with the form's four reasons (none chosen at first; Send waits for one), an optional note and one sentence on what is sent. Send posts to the
 * developer's Google Form ({@link ReportForm}) off the UI thread; a failure offers the email draft of before as the fallback. Used by the session
 * screen (its More menu) and the one-shot task screen; the caller passes only the agent id and the session or task id, never a message or a file.
 */
final class ReportSheet {
    private final Activity activity;
    private final String agent, sessionId;
    private final Handler main = new Handler(Looper.getMainLooper());
    private RadioGroup reasons;
    private EditText note;
    private TextView problem;
    private String reason;
    private boolean sending;

    private ReportSheet(Activity activity, String agent, String sessionId) {
        this.activity = activity; this.agent = agent; this.sessionId = sessionId;
    }

    /** agent: the host's id of the agent (null or blank when not known: "unknown"); sessionId: the ACP session id or the one-shot job id. */
    static void show(Activity activity, String agent, String sessionId) {
        new ReportSheet(activity, agent, sessionId).open();
    }

    private void open() {
        LinearLayout box = Ui.column(activity);
        int pad = Ui.dp(activity, 20);
        box.setPadding(pad, pad / 2, pad, 0);
        box.addView(Ui.text(activity, AcpWording.REPORT_REASON, 16, Ui.TEXT, true));
        reasons = new RadioGroup(activity);
        for (String each : ReportForm.REASONS) { // the form's own option strings, shown as they are sent
            RadioButton button = new RadioButton(activity);
            button.setText(each);
            button.setTag(each);
            button.setId(View.generateViewId());
            button.setMinHeight(Ui.dp(activity, 48));
            reasons.addView(button);
        }
        box.addView(reasons, Ui.wide(activity, 4));
        note = new EditText(activity);
        note.setHint(AcpWording.REPORT_NOTE_HINT);
        note.setContentDescription(AcpWording.REPORT_NOTE_HINT);
        note.setMinHeight(Ui.dp(activity, 48));
        note.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        note.setMaxLines(5);
        note.setFilters(new InputFilter[] {new InputFilter.LengthFilter(ReportForm.NOTE_LIMIT)});
        box.addView(note, Ui.wide(activity, 8));
        box.addView(Ui.text(activity, AcpWording.REPORT_EXPLAIN, 14, Ui.MUTED, false), Ui.wide(activity, 8));
        problem = Ui.text(activity, "", 14, Ui.BAD, false);
        problem.setVisibility(View.GONE);
        box.addView(problem, Ui.wide(activity, 6));
        ScrollView scroll = new ScrollView(activity);
        scroll.addView(box);

        final AlertDialog dialog = new AlertDialog.Builder(activity).setTitle(AcpWording.REPORT_TITLE).setView(scroll)
            .setPositiveButton(AcpWording.REPORT_SEND, null) // set below, so a tap does not close the sheet while the report is on its way
            .setNeutralButton(AcpWording.REPORT_OPEN, null) // shown only after a failed send
            .setNegativeButton(Wording.CANCEL, null).create();
        dialog.setOnShowListener(new DialogInterface.OnShowListener() {
            @Override public void onShow(DialogInterface shown) {
                final Button send = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
                final Button email = dialog.getButton(AlertDialog.BUTTON_NEUTRAL);
                send.setEnabled(false);
                email.setVisibility(View.GONE);
                reasons.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
                    @Override public void onCheckedChanged(RadioGroup group, int checkedId) {
                        View picked = group.findViewById(checkedId);
                        reason = picked == null ? null : (String) picked.getTag();
                        send.setEnabled(reason != null && !sending);
                    }
                });
                send.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { send(dialog, send, email); } });
                email.setOnClickListener(new View.OnClickListener() { // the sheet stays: the user may come back and press Send again
                    @Override public void onClick(View view) { openDraft(activity, sessionId, agent, reason, note.getText().toString()); }
                });
            }
        });
        dialog.show();
    }

    /**
     * Posts the report off the UI thread. The sheet stays open and can still be closed (Cancel, Back) while it is on its way: closing it does not
     * recall a POST that may already have reached Google, so the answer is still said as a toast. A failure keeps the sheet and what the user
     * chose and typed: Send works again, and "Write an email" offers the draft.
     */
    private void send(final AlertDialog dialog, final Button send, final Button email) {
        if (reason == null || sending) return;
        sending = true;
        send.setEnabled(false);
        send.setText(AcpWording.REPORT_SENDING);
        email.setVisibility(View.GONE); // not offered while this attempt is on its way: it comes back only if this one fails
        problem.setVisibility(View.GONE);
        final String body = ReportForm.body(reason, note.getText().toString(), agent, sessionId, appVersion());
        Thread worker = new Thread(new Runnable() {
            @Override public void run() {
                boolean ok;
                try {
                    ok = ReportForm.send(ReportForm.URL, body, ReportForm.CONNECT_TIMEOUT_MS, ReportForm.READ_TIMEOUT_MS);
                } catch (java.io.IOException | RuntimeException failed) {
                    ok = false;
                }
                final boolean sent = ok;
                main.post(new Runnable() {
                    @Override public void run() {
                        sending = false;
                        if (activity.isFinishing() || activity.isDestroyed()) return;
                        if (sent) {
                            if (dialog.isShowing()) dialog.dismiss();
                            Toast.makeText(activity, AcpWording.REPORT_SENT, Toast.LENGTH_LONG).show();
                        } else if (!dialog.isShowing()) {
                            Toast.makeText(activity, AcpWording.REPORT_FAILED_TITLE, Toast.LENGTH_LONG).show(); // the user closed the sheet while it was on its way
                        } else {
                            problem.setText(AcpWording.REPORT_FAILED_TITLE + ". " + AcpWording.REPORT_FAILED);
                            problem.setVisibility(View.VISIBLE);
                            send.setText(AcpWording.REPORT_SEND);
                            send.setEnabled(reason != null);
                            email.setVisibility(View.VISIBLE);
                        }
                    }
                });
            }
        }, "report-send");
        worker.setDaemon(true);
        worker.start();
    }

    /** The user's own email app with a draft to the developer: session id, agent, time and what the user chose and typed, never a message (nothing is sent from here). */
    static void openDraft(Activity activity, String sessionId, String agent, String reason, String note) {
        AcpWording.ReportDraft draft = AcpWording.reportDraft(sessionId, agent, System.currentTimeMillis(), reason, note);
        Intent mail = new Intent(draft.action, android.net.Uri.parse(draft.uri)) // "mailto:" data: only email apps answer
            .putExtra(Intent.EXTRA_EMAIL, new String[] {draft.to})
            .putExtra(Intent.EXTRA_SUBJECT, draft.subject)
            .putExtra(Intent.EXTRA_TEXT, draft.body);
        try {
            activity.startActivity(mail);
        } catch (ActivityNotFoundException none) {
            Toast.makeText(activity, AcpWording.REPORT_NO_EMAIL_APP, Toast.LENGTH_LONG).show();
        }
    }

    private String appVersion() {
        try {
            PackageInfo info = activity.getPackageManager().getPackageInfo(activity.getPackageName(), 0);
            return ReportForm.version(info.versionName, info.getLongVersionCode());
        } catch (Exception unknown) {
            return "unknown";
        }
    }
}
