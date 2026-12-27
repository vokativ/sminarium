package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * The phone's Settings screen (R4-18, owner, 13 November 2026), opened by the text button at the top right of home: Licences as the first and
 * most visible item (they left home; a legal read of this placement is still open, docs/flow-research/34), About with the version, "Change what
 * this phone is for" (with a confirmation) and Refresh. Not exported. Refresh ends this screen with RESULT_OK: home asks its device again.
 * Every word is in {@link Wording}.
 */
public final class PhoneSettingsActivity extends Activity {
    static final String EXTRA_DEVICE = "device";

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        String device = getIntent().getStringExtra(EXTRA_DEVICE);
        ScrollView scroll = new ScrollView(this);
        NarrowColumn page = new NarrowColumn(this, HomeViews.MAX_WIDTH_DP);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad / 2, pad, pad);
        LinearLayout top = Ui.row(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        top.addView(AcpViews.iconButton(this, Glyphs.Icon.BACK, AcpWording.BACK, new View.OnClickListener() { @Override public void onClick(View view) { finish(); } }));
        TextView title = Ui.text(this, Wording.SETTINGS_TITLE, Ui.SP_TITLE, Ui.TEXT, true);
        AcpViews.heading(title);
        top.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        page.addView(top);

        // Licences: the first item and the most visible one.
        LinearLayout licences = Ui.card(this);
        licences.addView(Ui.text(this, Wording.LICENCES_TITLE, Ui.SP_HEADING, Ui.TEXT, true));
        licences.addView(Ui.text(this, Wording.LICENCES_NOTE, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 4));
        licences.addView(Ui.button(this, Ui.Kind.TONAL, Wording.LICENCES_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(PhoneSettingsActivity.this, LicencesActivity.class)); }
        }), Ui.wide(this, 8));
        licences.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.PRIVACY_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpBrowser.privacy(PhoneSettingsActivity.this); }
        }), Ui.wide(this, 4));
        page.addView(licences, Ui.wide(this, 16));

        // Bringing in an earlier conversation: always here (owner, 13 November 2026); the board shows its own entry only while the device has some to bring in.
        LinearLayout earlier = Ui.card(this);
        earlier.addView(Ui.text(this, AcpWording.IMPORT_CAPTION, Ui.SP_BODY, Ui.TEXT, false));
        earlier.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.IMPORT_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(PhoneSettingsActivity.this, AcpImportActivity.class)); }
        }), Ui.wide(this, 8));
        page.addView(earlier, Ui.wide(this, 12));

        LinearLayout about = Ui.card(this);
        TextView aboutTitle = Ui.text(this, Wording.ABOUT_TITLE, Ui.SP_HEADING, Ui.TEXT, true);
        AcpViews.heading(aboutTitle);
        about.addView(aboutTitle);
        about.addView(Ui.text(this, Wording.aboutVersion(version()), Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 4));
        page.addView(about, Ui.wide(this, 12));

        LinearLayout refresh = Ui.card(this);
        TextView refreshNote = Ui.text(this, "", Ui.SP_BODY, Ui.TEXT, false);
        refreshNote.setText(Ui.marked(Wording.refreshNote(device))); // R6-46: it says where the button leads
        refresh.addView(refreshNote);
        refresh.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.REFRESH_SETTING, new View.OnClickListener() {
            @Override public void onClick(View view) { setResult(RESULT_OK); finish(); }
        }), Ui.wide(this, 8));
        page.addView(refresh, Ui.wide(this, 12));

        LinearLayout role = Ui.card(this);
        role.addView(Ui.text(this, Wording.CHANGE_ROLE_NOTE, Ui.SP_BODY, Ui.TEXT, false));
        role.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.CHANGE_ROLE, new View.OnClickListener() {
            @Override public void onClick(View view) { confirmChangeRole(); }
        }), Ui.wide(this, 8));
        page.addView(role, Ui.wide(this, 12));

        scroll.addView(page, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
    }

    private String version() {
        try {
            String name = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            return name == null ? "" : name;
        } catch (PackageManager.NameNotFoundException unknown) {
            return "";
        }
    }

    /**
     * Changing the role only asks the first question again, so it is confirmed, not done on a tap (the spare device's screen has no such question yet).
     * R6-47 (owner, 20 November 2026): the risk in bold
     * first, then what stays.
     */
    private void confirmChangeRole() {
        LinearLayout text = Ui.column(this);
        int pad = Ui.dp(this, 24);
        text.setPadding(pad, Ui.dp(this, 20), pad, 0);
        text.addView(Ui.text(this, Wording.CHANGE_ROLE_TITLE, Ui.SP_HEADING + 2, Ui.TEXT, true));
        TextView risk = Ui.text(this, "", Ui.SP_BODY + 1, Ui.TEXT, false);
        risk.setText(Ui.marked(Wording.CHANGE_ROLE_RISK));
        text.addView(risk, Ui.wide(this, 12));
        TextView safe = Ui.text(this, "", Ui.SP_BODY, Ui.MUTED, false);
        safe.setText(Ui.marked(Wording.CHANGE_ROLE_SAFE));
        text.addView(safe, Ui.wide(this, 12));
        new AlertDialog.Builder(this)
            .setView(text)
            .setPositiveButton(Wording.CHANGE_ROLE_YES, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) {
                    Role.forget(PhoneSettingsActivity.this);
                    setResult(RESULT_FIRST_USER); // home ends too: Back from the question does not return to a home this phone was told it no longer is
                    startActivity(new Intent(PhoneSettingsActivity.this, FirstRunActivity.class).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_NEW_TASK));
                    finish();
                }
            })
            .setNegativeButton(Wording.CHANGE_ROLE_NO, null)
            .show();
    }
}
