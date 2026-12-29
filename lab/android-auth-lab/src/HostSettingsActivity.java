package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Settings and about, of the spare device (note 34 section 5.2, wireframe W4): the app's version, each agent's packaged version in two columns, one sentence
 * on how they are updated (it depends on the build: Google Play, or not), the Linux-mode row (read only, drawn only while {@link LinuxMode#OFFERED} and where
 * {@link LinuxCapability} says the device supports Linux mode, never by brand), Licences, and "Change what this device is for", which asks before it resets anything. No sign-out and no
 * storage here yet (the owner, 13 November 2026: both come later). The versions are the packaged ones from the build, not read from a running agent.
 *
 * Lab: {@code --es linux supported|enrolled} (adb only) draws the Linux row as a supported device would, without the capability probe.
 */
public final class HostSettingsActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LinearLayout page;
    private LinearLayout linuxSlot;
    private boolean changingRole;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        ScrollView scroll = new ScrollView(this);
        page = Ui.column(this);
        int pad = Ui.dp(this, 20);
        page.setPadding(pad, pad, pad, pad);
        scroll.addView(page);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        build();
    }

    @Override protected void onRestart() {
        super.onRestart();
        if (ModuleStore.PLAY) build(); // back from adding an agent
    }

    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        build();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    private boolean landscape() { return getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE; }

    private void build() {
        page.removeAllViews();
        LinearLayout bar = Ui.row(this);
        Button back = Ui.button(this, Ui.Kind.TEXT_ONLY, HostWording.BACK_ARROW, new View.OnClickListener() {
            @Override public void onClick(View view) { finish(); }
        });
        back.setContentDescription(HostWording.BACK);
        bar.addView(back);
        TextView title = Ui.text(this, HostWording.SETTINGS_TITLE, 22, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        bar.addView(title);
        page.addView(bar);

        LinearLayout about = aboutCard(), rows = rowsCard(), tasks = tasksCard();
        if (landscape()) {
            // Two columns: the versions on the left, the rows on the right, so the screen is not one thin strip with empty space beside it (R7-11).
            LinearLayout columns = new LinearLayout(this);
            columns.setOrientation(LinearLayout.HORIZONTAL);
            columns.setBaselineAligned(false);
            LinearLayout left = Ui.column(this);
            left.addView(tasks);
            left.addView(about, Ui.wide(this, 12));
            columns.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            right.leftMargin = Ui.dp(this, 16);
            columns.addView(rows, right);
            page.addView(columns, Ui.wide(this, 12));
        } else {
            page.addView(tasks, Ui.wide(this, 12));
            page.addView(about, Ui.wide(this, 12));
            page.addView(rows, Ui.wide(this, 12));
        }
        if (LinuxMode.OFFERED) loadLinuxRow();
    }

    /** How many tasks may run at once: the suggestion for this device, the number in force with minus and plus, and the warning above the suggestion (D86). */
    private LinearLayout tasksCard() {
        LinearLayout card = Ui.card(this);
        final int suggested = TaskLimit.suggested(), chosen = TaskLimit.effective(this);
        TextView title = Ui.text(this, HostWording.TASKS_TITLE, Ui.SP_HEADING, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        card.addView(title);
        card.addView(Ui.text(this, HostWording.tasksSuggested(suggested), Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 6));
        LinearLayout line = Ui.row(this);
        Button less = Ui.button(this, Ui.Kind.OUTLINE, HostWording.TASKS_LESS, new View.OnClickListener() {
            @Override public void onClick(View view) { TaskLimit.choose(HostSettingsActivity.this, TaskLimit.effective(HostSettingsActivity.this) - 1); build(); }
        });
        less.setContentDescription(HostWording.TASKS_FEWER);
        Button more = Ui.button(this, Ui.Kind.OUTLINE, HostWording.TASKS_PLUS, new View.OnClickListener() {
            @Override public void onClick(View view) { TaskLimit.choose(HostSettingsActivity.this, TaskLimit.effective(HostSettingsActivity.this) + 1); build(); }
        });
        more.setContentDescription(HostWording.TASKS_MORE);
        line.addView(less);
        TextView number = Ui.text(this, HostWording.tasksChosen(chosen, chosen == suggested), Ui.SP_HEADING, Ui.TEXT, true);
        number.setPadding(Ui.dp(this, 16), 0, Ui.dp(this, 16), 0);
        line.addView(number);
        line.addView(more);
        card.addView(line, Ui.wide(this, 8));
        if (chosen > suggested) card.addView(Ui.text(this, HostWording.TASKS_TOO_MUCH, Ui.SP_BODY, Ui.NEEDS_WORD, true), Ui.wide(this, 8));
        card.addView(Ui.text(this, HostWording.TASKS_NOTE, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 8));
        return card;
    }

    /** The version, each agent's packaged version, and how they are updated: one card. */
    private LinearLayout aboutCard() {
        LinearLayout card = Ui.card(this);
        card.addView(Ui.text(this, HostWording.appVersion(appVersion()), Ui.SP_HEADING, Ui.TEXT, true));
        card.addView(divider(), Ui.wide(this, 10));
        TextView agents = Ui.text(this, HostWording.AGENTS_ON_DEVICE, Ui.SP_SECONDARY, Ui.MUTED, true);
        agents.setAccessibilityHeading(true);
        card.addView(agents, Ui.wide(this, 10));
        JSONObject harnesses = packaged();
        for (LoginFlows.Flow flow : LoginFlows.TABLE) {
            if (!ModuleStore.onDevice(this, flow.harness)) continue;
            JSONObject entry = harnesses == null ? null : harnesses.optJSONObject(flow.harness);
            LinearLayout row = Ui.row(this);
            row.addView(Ui.text(this, AcpWording.harnessName(flow.harness), Ui.SP_BODY, Ui.TEXT, false), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            row.addView(Ui.text(this, HostWording.agentVersion(entry == null ? null : entry.optString("version", "")), Ui.SP_BODY, Ui.MUTED, false));
            card.addView(row, Ui.wide(this, 6));
        }
        card.addView(Ui.text(this, fromPlay() ? HostWording.UPDATES_PLAY : HostWording.UPDATES_OTHER, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 10));
        return card;
    }

    /**
     * What can be opened or changed: Licences and "Change what this device is for", each its own tappable row with its own line under it and a faint line
     * between the rows (owner, 20 November 2026, #141 R7-12, R7-13: they ran together and he could not tell they were two separate links). The Linux
     * mode row goes first, only while {@link LinuxMode#OFFERED} (R7-09: not offered for now).
     */
    private LinearLayout rowsCard() {
        LinearLayout card = Ui.card(this);
        card.setPadding(card.getPaddingLeft(), Ui.dp(this, 4), card.getPaddingRight(), Ui.dp(this, 4));
        linuxSlot = Ui.column(this);
        card.addView(linuxSlot);
        if (ModuleStore.PLAY) {
            card.addView(row(PartsWording.SETTINGS_ROW, PartsWording.SETTINGS_NOTE, null, new View.OnClickListener() {
                @Override public void onClick(View view) { startActivity(new Intent(HostSettingsActivity.this, AgentsActivity.class)); }
            }));
            card.addView(divider());
        }
        card.addView(row(HostWording.LICENCES, HostWording.LICENCES_NOTE, null, new View.OnClickListener() {
            @Override public void onClick(View view) { startActivity(new Intent(HostSettingsActivity.this, LicencesActivity.class)); }
        }));
        card.addView(divider());
        card.addView(row(HostWording.PRIVACY, HostWording.PRIVACY_NOTE, null, new View.OnClickListener() {
            @Override public void onClick(View view) { AcpBrowser.privacy(HostSettingsActivity.this); }
        }));
        card.addView(divider());
        card.addView(row(HostWording.CHANGE_PURPOSE, HostWording.CHANGE_PURPOSE_NOTE, null, new View.OnClickListener() {
            @Override public void onClick(View view) { askChangePurpose(); }
        }));
        return card;
    }

    /** A faint line between rows ({@link Ui#DECORATIVE_BORDER}, the colour the app keeps for separators). */
    private View divider() {
        View line = new View(this);
        line.setBackgroundColor(Ui.DECORATIVE_BORDER);
        line.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, Ui.dp(this, 1))));
        line.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        return line;
    }

    /** One row: its name, an optional value (or an arrow when it opens something), and an optional line of explanation under the name. */
    private View row(String label, String note, String value, View.OnClickListener open) {
        LinearLayout row = Ui.column(this);
        row.setMinimumHeight(Ui.dp(this, Ui.TARGET));
        row.setPadding(0, Ui.dp(this, 10), 0, Ui.dp(this, 10));
        if (open != null) {
            row.setBackground(Ui.ripple(this));
            row.setClickable(true);
            row.setOnClickListener(open);
        }
        String spoken = value == null ? label : HostWording.described(label, value);
        row.setContentDescription(note == null ? spoken : HostWording.described(spoken, note));
        LinearLayout line = Ui.row(this);
        TextView name = Ui.text(this, label, Ui.SP_BODY, Ui.TEXT, true);
        name.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        line.addView(name, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        String right = value == null ? (open == null ? "" : HostWording.CHEVRON) : open == null ? value : HostWording.withChevron(value);
        if (!right.isEmpty()) {
            TextView state = Ui.text(this, right, Ui.SP_BODY, Ui.MUTED, false);
            state.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            line.addView(state);
        }
        row.addView(line);
        if (note != null) {
            TextView words = Ui.text(this, note, Ui.SP_SECONDARY, Ui.MUTED, false);
            words.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            row.addView(words, Ui.wide(this, 2));
        }
        return row;
    }

    /** The Linux-mode row, read only, only where the device supports it (the capability probe runs off the main thread). */
    private void loadLinuxRow() {
        final Context app = getApplicationContext();
        final String lab = getIntent().getStringExtra("linux"); // LAB ONLY: "supported" or "enrolled" draws the row without the probe
        worker.submit(new Runnable() { @Override public void run() {
            final boolean show;
            final boolean enrolled;
            if (lab != null) {
                show = true;
                enrolled = "enrolled".equals(lab);
            } else {
                show = HostStatus.showLinuxRow(LinuxMode.capability(app).state());
                enrolled = show && PhoneGateway.enrollment(app).enrolled();
            }
            main.post(new Runnable() { @Override public void run() {
                if (!show || isDestroyed()) return;
                linuxSlot.addView(row(HostWording.LINUX_MODE, null, enrolled ? HostWording.LINUX_ENROLLED : HostWording.LINUX_NOT_ENROLLED, null));
                linuxSlot.addView(divider());
            } });
        } });
    }

    private void askChangePurpose() {
        new AlertDialog.Builder(this)
            .setMessage(HostWording.CHANGE_PURPOSE_ASK)
            .setPositiveButton(HostWording.CHANGE, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface dialog, int which) {
                    if (changingRole) return;
                    changingRole = true;
                    final Context app = getApplicationContext();
                    new Thread(new Runnable() {
                        @Override public void run() {
                            final boolean stopped = JobSessions.stop(app);
                            if (stopped) Role.forget(app);
                            main.post(new Runnable() {
                                @Override public void run() {
                                    changingRole = false;
                                    if (!stopped) {
                                        if (!isFinishing() && !isDestroyed()) {
                                            new AlertDialog.Builder(HostSettingsActivity.this)
                                                .setMessage(Wording.ALWAYS_ON_FAILED)
                                                .setPositiveButton(android.R.string.ok, null)
                                                .show();
                                        }
                                        return;
                                    }
                                    if (!isFinishing() && !isDestroyed()) {
                                        startActivity(new Intent(app, FirstRunActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
                                        finish();
                                    }
                                }
                            });
                        }
                    }, "host-stop").start();
                }
            })
            .setNegativeButton(Wording.CANCEL, null)
            .show();
    }

    // --- what the build says ---------------------------------------------------------------------------------------------------------------

    private String appVersion() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException | RuntimeException unknown) {
            return null;
        }
    }

    /** The packaged harness versions (build-provenance.json, a build asset); null when it cannot be read. */
    private JSONObject packaged() {
        try (InputStream in = getAssets().open("build-provenance.json")) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int n;
            while ((n = in.read(buffer)) > 0) out.write(buffer, 0, n);
            return new JSONObject(out.toString(StandardCharsets.UTF_8.name())).getJSONObject("harnesses");
        } catch (Exception unreadable) {
            return null;
        }
    }

    /** True when Google Play installed this app: the sentence on updates is true only for that build (a sideload has no Play to update it). */
    private boolean fromPlay() {
        try {
            String installer = Build.VERSION.SDK_INT >= 30
                ? getPackageManager().getInstallSourceInfo(getPackageName()).getInstallingPackageName()
                : getPackageManager().getInstallerPackageName(getPackageName());
            return "com.android.vending".equals(installer);
        } catch (PackageManager.NameNotFoundException | RuntimeException unknown) {
            return false;
        }
    }
}
