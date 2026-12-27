package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The two cards of the away-from-home flow that more than one screen shows (D31): the offer after the first task succeeded, and the
 * key-expiry reminder on the daily phone. Plus the two ways out of the app, to a web page and to the Tailscale app. The words are in
 * {@link AwayWording} and {@link Wording}; the state is {@link AwaySetup}.
 */
final class AwayViews {
    private AwayViews() { }

    /** The line under a button where "this phone could not save your answer" goes. It starts hidden. */
    static TextView saveNote(Activity activity) {
        TextView note = Ui.text(activity, "", 14, Ui.BAD, false);
        note.setVisibility(View.GONE);
        return note;
    }

    /** A {@link AwayAnswers.Note} over a text view. */
    static AwayAnswers.Note noteOf(final TextView view) {
        return new AwayAnswers.Note() {
            @Override public void show(String sentence) {
                view.setText(sentence);
                view.setVisibility(View.VISIBLE);
            }

            @Override public void clear() { view.setVisibility(View.GONE); }
        };
    }

    /** The offer: "Use it when you're out?" with Show me and Only at home. {@code changed} runs after an answer that hides it, and only if it was saved. */
    static View card(final Activity activity, final String pin, String device, final Runnable changed) {
        LinearLayout box = Ui.card(activity);
        box.addView(Ui.text(activity, Wording.AWAY_CARD_TITLE, 18, Ui.TEXT, true));
        box.addView(offer(activity, pin, device, changed), Ui.wide(activity, 4));
        return box;
    }

    /** The offer without its title or frame: the open state of home's Away row, which says the title in its own line. */
    static View offer(final Activity activity, final String pin, String device, final Runnable changed) {
        LinearLayout box = Ui.column(activity);
        final TextView savedView = saveNote(activity);
        final AwayAnswers.Note saved = noteOf(savedView);
        box.addView(AwayGuideViews.lines(activity, AwayWording.offer(device), Ui.SP_SECONDARY, Ui.TEXT));
        box.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, Wording.AWAY_SHOW, new View.OnClickListener() {
            @Override public void onClick(View view) {
                AwayAnswers.showMe(AwayActivity.setup(activity), pin, saved, new Runnable() {
                    @Override public void run() { activity.startActivity(AwayActivity.intent(activity)); }
                }, changed);
            }
        }), Ui.wide(activity, 8));
        box.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, Wording.AWAY_ONLY_HOME, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayAnswers.onlyAtHome(AwayActivity.setup(activity), pin, saved, changed); }
        }), Ui.wide(activity, 4));
        box.addView(savedView, Ui.wide(activity, 4));
        return box;
    }

    /** The key-expiry reminder: what to do, a button to the Machines page, and the three answers. An answer that could not be saved says so and changes nothing. */
    static View reminder(final Activity activity, final String pin, String device, int days, final Runnable changed) {
        LinearLayout box = Ui.card(activity);
        box.addView(Ui.text(activity, Wording.AWAY_REMINDER_TITLE, 18, Ui.TEXT, true));
        box.addView(reminderBody(activity, pin, device, days, changed), Ui.wide(activity, 4));
        return box;
    }

    /** The reminder without its title or frame: the open state of home's Away row (amber), with all four actions, the shorter-expiry sentence and the save-failure line. */
    static View reminderBody(final Activity activity, final String pin, String device, int days, final Runnable changed) {
        LinearLayout box = Ui.column(activity);
        box.addView(AwayGuideViews.lines(activity, AwayWording.reminder(device, days), Ui.SP_SECONDARY, Ui.TEXT));
        final TextView note = Ui.text(activity, "", 14, Ui.BAD, false);
        note.setVisibility(View.GONE);
        final TextView savedView = saveNote(activity);
        final AwayAnswers.Note saved = noteOf(savedView);
        box.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.OPEN_MACHINES, new View.OnClickListener() {
            @Override public void onClick(View view) { showNote(note, openUrl(activity, AwaySetup.MACHINES_URL)); }
        }), Ui.wide(activity, 8));
        box.addView(note, Ui.wide(activity, 4));
        box.addView(Ui.button(activity, Ui.Kind.TONAL, Wording.AWAY_REMINDER_EXPIRY_OFF, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayAnswers.expiryOff(AwayActivity.setup(activity), pin, System.currentTimeMillis(), saved, changed); }
        }), Ui.wide(activity, 4));
        box.addView(Ui.button(activity, Ui.Kind.TONAL, Wording.AWAY_REMINDER_SIGNED_IN, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayAnswers.signedInAgain(AwayActivity.setup(activity), pin, System.currentTimeMillis(), saved, changed); }
        }), Ui.wide(activity, 4));
        box.addView(Ui.button(activity, Ui.Kind.TEXT_ONLY, Wording.AWAY_REMINDER_LATER, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayAnswers.remindLater(AwayActivity.setup(activity), pin, System.currentTimeMillis(), saved, changed); }
        }), Ui.wide(activity, 4));
        box.addView(savedView, Ui.wide(activity, 4));
        return box;
    }

    static void showNote(TextView note, boolean opened) {
        note.setText(Wording.BROWSER_MISSING);
        note.setVisibility(opened ? View.GONE : View.VISIBLE);
    }

    /** Opens a web page in the user's browser. False if the phone has no app for it. */
    static boolean openUrl(Activity activity, String address) {
        try {
            activity.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(address)));
            return true;
        } catch (ActivityNotFoundException none) {
            return false;
        }
    }

    /**
     * Opens the Tailscale app on this phone, or its page on Google Play if it is not installed (or cannot be seen: the manifest's
     * {@code queries} names its package). False if neither could be opened.
     */
    static boolean openTailscale(Activity activity) {
        Intent launch = activity.getPackageManager().getLaunchIntentForPackage(AwaySetup.TAILSCALE_PACKAGE);
        if (launch != null) {
            try {
                activity.startActivity(launch);
                return true;
            } catch (ActivityNotFoundException gone) {
                // fall through to the store page
            }
        }
        return getTailscale(activity);
    }

    /** Opens Tailscale's page on Google Play. */
    static boolean getTailscale(Activity activity) { return openUrl(activity, AwaySetup.TAILSCALE_PLAY_URL); }
}
