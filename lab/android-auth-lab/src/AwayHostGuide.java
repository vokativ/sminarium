package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;

import java.util.ArrayList;
import java.util.List;

/**
 * "Away from home" on the spare device (owner, 20 November 2026, #141 Q4; with Tailscale already working, "a much smoother path"). The same intro and numbered steps as the phone's {@link AwayActivity}, for this device: Tailscale on this
 * device (read from Android: {@link TailscaleState}; the name Tailscale gave it, {@link AwayHost#lookUpName}), keep it running (read: {@link AwayHost#unrestricted}), the key-expiry step
 * (recommended, optional; the app cannot read it), and finishing on the phone, which does the test. Every step explains before the button that hands over to the Tailscale app
 * (#141 R7-08). Words: {@link AwayWording}. It is drawn by {@link AwayActivity} (one screen, two devices: the extra {@code where=tablet}), which owns the page and
 * passes on its life: {@link #resume}, {@link #pause}.
 */
final class AwayHostGuide {
    private static final long LOOK_MILLIS = 3_000;

    private final Activity activity;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final LinearLayout body;
    private final ScrollView scrollView;
    private final AwayGuideLayout layout;
    private final String scene;
    private String shown = "", name;
    private boolean visible;
    private final Runnable lookAgain = new Runnable() { @Override public void run() { look(); } };

    /** The guide on the spare device; {@code scene} is the dashboard's lab scene (null: the real device). */
    static Intent intent(Context context, String scene) { return AwayActivity.intent(context).putExtra(AwayActivity.EXTRA_WHERE, AwayActivity.WHERE_TABLET).putExtra(AwayActivity.EXTRA_SCENE, scene); }

    AwayHostGuide(Activity activity, LinearLayout body, ScrollView scroll, AwayGuideLayout layout, String scene) {
        this.activity = activity; this.body = body; this.scrollView = scroll; this.layout = layout; this.scene = scene;
    }

    void resume() {
        visible = true;
        shown = "";
        render();
        main.postDelayed(lookAgain, LOOK_MILLIS);
    }

    void pause() {
        visible = false;
        main.removeCallbacks(lookAgain);
    }

    /** The user may switch Tailscale on, or set its battery, in the apps beside this one: read again now and then, redraw only if something changed. */
    private void look() {
        if (!visible) return;
        TailscaleState state = AwayHost.state(activity, scene);
        String key = state.presence + "/" + state.address + "/" + AwayHost.unrestricted(activity, scene);
        if (!key.equals(shown)) render();
        main.postDelayed(lookAgain, LOOK_MILLIS);
    }

    private void render() {
        body.removeAllViews();
        final TailscaleState state = AwayHost.state(activity, scene);
        final boolean unrestricted = AwayHost.unrestricted(activity, scene);
        shown = state.presence + "/" + state.address + "/" + unrestricted;
        if (name == null) AwayHost.lookUpName(state, scene, new AwayHost.Named() { @Override public void name(String fullName) { name = fullName; if (visible) render(); } });
        AwayGuide.Facts facts = new AwayGuide.Facts();
        facts.where = AwayGuide.Where.TABLET;
        facts.presence = state.presence;
        facts.keepRunningChecked = true;
        facts.keepRunningDone = unrestricted;
        List<AwayGuide.Step> steps = AwayGuide.steps(facts);
        List<AwayGuideViews.Panel> panels = new ArrayList<>();
        for (int i = 0; i < steps.size(); i++) panels.add(panel(steps.get(i), i + 1, state, unrestricted));
        layout.draw(activity, body, scrollView, steps, panels, new AwayGuideLayout.Intro() {
            @Override public View build(boolean readyForTest, Runnable jump) {
                return AwayGuideViews.intro(activity, layout, false, null, null, Ui.MUTED, null, Ui.MUTED, readyForTest, jump);
            }
        }, new Runnable() { @Override public void run() { render(); } });
        body.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.BACK, new View.OnClickListener() {
            @Override public void onClick(View view) { activity.finish(); }
        }), Ui.wide(activity, 20));
    }

    private AwayGuideViews.Panel panel(AwayGuide.Step step, int number, TailscaleState state, boolean unrestricted) {
        String title, words = AwayWording.state(step, null);
        View content;
        switch (step.id) {
            case THIS_APP: title = AwayWording.STEP_THIS_DEVICE; content = AwayContent.thisApp(activity, false, null, state, name); break;
            case KEEP_RUNNING: title = AwayWording.stepKeepRunning(false, null); content = keepContent(state, unrestricted); break;
            case KEY_EXPIRY: title = AwayWording.stepKeyExpiry(false, null); content = AwayContent.keyExpiry(activity, false, null, null); break;
            default: title = AwayWording.STEP_FINISH_ON_PHONE; content = finishContent(); break;
        }
        return new AwayGuideViews.Panel(step, number, title, words, content);
    }

    private View keepContent(TailscaleState state, boolean unrestricted) {
        LinearLayout box = Ui.column(activity);
        box.addView(AwayGuideViews.lines(activity, AwayWording.keepWhy(false, null), Ui.SP_BODY, Ui.TEXT));
        if (state.presence == TailscaleState.Presence.NOT_INSTALLED) {
            box.addView(AwayGuideViews.text(activity, AwayWording.KEEP_APP_MISSING, Ui.SP_BODY, Ui.MUTED), Ui.wide(activity, 8));
            return box;
        }
        if (unrestricted) {
            box.addView(AwayGuideViews.text(activity, AwayWording.KEEP_OK, Ui.SP_BODY, Ui.GOOD), Ui.wide(activity, 8));
            return box;
        }
        box.addView(AwayGuideViews.text(activity, AwayWording.KEEP_NOT_OK, Ui.SP_BODY, Ui.BAD), Ui.wide(activity, 8));
        box.addView(AwayGuideViews.text(activity, AwayWording.keepHow(false, null), Ui.SP_BODY, Ui.TEXT), Ui.wide(activity, 6));
        final android.widget.TextView note = Ui.text(activity, "", Ui.SP_SECONDARY, Ui.BAD, false);
        note.setVisibility(View.GONE);
        box.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.OPEN_TAILSCALE_SETTINGS, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayViews.showNote(note, AwayHost.openTailscaleSettings(activity)); }
        }), Ui.wide(activity, 12));
        box.addView(note, Ui.wide(activity, 4));
        return box;
    }

    private View finishContent() {
        LinearLayout box = Ui.column(activity);
        box.addView(AwayGuideViews.lines(activity, AwayWording.FINISH_ONE + AwayWording.LINE + AwayWording.FINISH_TWO + AwayWording.LINE + AwayWording.FINISH_THREE + AwayWording.LINE + AwayWording.FINISH_WIFI, Ui.SP_BODY, Ui.TEXT));
        return box;
    }
}
