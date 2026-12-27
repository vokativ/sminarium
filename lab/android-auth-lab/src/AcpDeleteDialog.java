package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.view.View;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * "Delete from {the home device}" for a session, with what it really removes said first (docs/ACP.md section 6.6): that device's copy always, and the
 * agent's own copy of the conversation only when the host says it can ask for that ({@code adapter.deletes_harness_copy}). Where it can, a tick box
 * (on) lets the user keep the agent's copy.
 */
final class AcpDeleteDialog {
    interface Chosen { void delete(boolean keepHarnessCopy); }

    private final Activity activity;
    private final String harness;
    private final String device; // the home device's name; null if not known (AcpWording says "your spare phone or tablet" then)
    private final Chosen chosen;
    private final LinearLayout box;
    private final TextView message;
    private final CheckBox alsoAgent;
    private boolean offered;

    private AcpDeleteDialog(Activity activity, String harness, Chosen chosen) {
        this.activity = activity; this.harness = harness; this.chosen = chosen; this.device = AcpApp.deviceName(activity);
        box = Ui.column(activity);
        int pad = Ui.dp(activity, 20);
        box.setPadding(pad, pad / 2, pad, 0);
        message = Ui.text(activity, AcpWording.deleteExplain(device), 15, Ui.TEXT, false);
        box.addView(message);
        alsoAgent = new CheckBox(activity);
    }

    static AcpDeleteDialog show(Activity activity, boolean deletesHarnessCopy, String harness, Chosen chosen) { // harness: the host's id of the agent
        final AcpDeleteDialog self = new AcpDeleteDialog(activity, harness, chosen);
        if (deletesHarnessCopy) self.allowHarnessCopy();
        new AlertDialog.Builder(activity).setTitle(AcpWording.deleteTitle(self.device)).setView(self.box)
            .setPositiveButton(AcpWording.deleteSession(self.device), new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) { self.chosen.delete(AcpLink.keepHarnessCopy(self.offered, self.alsoAgent.isChecked())); } // what was shown when the user tapped; nothing unseen is deleted
            })
            .setNegativeButton(Wording.CANCEL, null).show();
        return self;
    }

    /** The host said it can ask the agent to delete its own copy: the text and the tick box change in the open dialog. */
    void allowHarnessCopy() {
        if (offered) return;
        offered = true;
        message.setText(AcpWording.deleteExplainAll(harness, device));
        alsoAgent.setText(AcpWording.deleteAlso(harness, device));
        alsoAgent.setChecked(true);
        alsoAgent.setMinHeight(Ui.dp(activity, 48));
        box.addView(alsoAgent, Ui.wide(activity, 8));
    }
}
