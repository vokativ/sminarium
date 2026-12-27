package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The contents of the guide's steps that both devices show, in the owner's order (20 November 2026): what will happen first, in order, and only then the button that
 * hands over to the Tailscale app or the Machines page (#141 R7-08). Words: {@link AwayWording}. Which step is shown how:
 * {@link AwayGuide}.
 */
final class AwayContent {
    private AwayContent() { }

    private static final int PICTURE_DP = 240, SIGN_IN_DP = 200;

    private static void line(Activity activity, LinearLayout box, String marked, int top) { box.addView(AwayGuideViews.text(activity, marked, Ui.SP_BODY, Ui.TEXT), Ui.wide(activity, top)); }

    /**
     * "Tailscale on this device": the three states of {@link TailscaleState}. Not installed: the four things that will happen (with the sign-in page's picture) and Get
     * Tailscale. Installed, not on: what to do and Open Tailscale. On: that it is, the address and name Tailscale gave this device when known, and Open Tailscale.
     * {@code name} is the tailnet name of this device (the spare device's card shows it) or null.
     */
    static View thisApp(final Activity activity, boolean phone, String device, TailscaleState state, String name) {
        LinearLayout box = Ui.column(activity);
        final TextView note = Ui.text(activity, "", Ui.SP_SECONDARY, Ui.BAD, false);
        note.setVisibility(View.GONE);
        switch (state.presence) {
            case NOT_INSTALLED:
                box.addView(AwayGuideViews.lines(activity, AwayWording.getSteps(phone, device), Ui.SP_BODY, Ui.TEXT));
                box.addView(AwayPictures.picture(activity, AwayPictures.SIGN_IN, AwayWording.SIGN_IN_PICTURE, SIGN_IN_DP), Ui.wide(activity, 10));
                box.addView(Ui.button(activity, Ui.Kind.PRIMARY, AwayWording.GET_TAILSCALE, new View.OnClickListener() {
                    @Override public void onClick(View view) { AwayViews.showNote(note, AwayViews.getTailscale(activity)); }
                }), Ui.wide(activity, 12));
                break;
            case INSTALLED_NOT_CONNECTED:
                box.addView(AwayGuideViews.lines(activity, AwayWording.offSteps(phone), Ui.SP_BODY, Ui.TEXT));
                box.addView(Ui.button(activity, Ui.Kind.PRIMARY, AwayWording.OPEN_TAILSCALE, new View.OnClickListener() {
                    @Override public void onClick(View view) { AwayViews.showNote(note, AwayViews.openTailscale(activity)); }
                }), Ui.wide(activity, 12));
                break;
            default:
                line(activity, box, phone ? AwayWording.ON_THIS_PHONE : AwayWording.ON_THIS_DEVICE, 0);
                if (name != null) line(activity, box, AwayWording.ownName(name), 6);
                else if (state.tailnetDomain != null) line(activity, box, AwayWording.onNetwork(state.tailnetDomain), 6);
                if (state.address != null) line(activity, box, AwayWording.ownAddress(state.address), 6);
                line(activity, box, AwayWording.sameSignIn(phone, device), 6);
                box.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.OPEN_TAILSCALE, new View.OnClickListener() {
                    @Override public void onClick(View view) { AwayViews.showNote(note, AwayViews.openTailscale(activity)); }
                }), Ui.wide(activity, 12));
                break;
        }
        box.addView(note, Ui.wide(activity, 4));
        return box;
    }

    /**
     * The key-expiry step: what expiry is and what happens without this step, then the four things to do with the two pictures where the eye needs them (the three-dots menu,
     * the tags), then Open the Machines page. {@code more} (the phone's "I've done this" button) goes under the page button; null on the spare device, which cannot know.
     */
    static View keyExpiry(final Activity activity, boolean phone, String device, View more) {
        LinearLayout box = Ui.column(activity);
        box.addView(AwayGuideViews.lines(activity, AwayWording.expiryWhy(phone, device), Ui.SP_BODY, Ui.TEXT));
        line(activity, box, AwayWording.EXPIRY_ONE, 12);
        line(activity, box, AwayWording.expiryTwo(phone, device), 6);
        line(activity, box, AwayWording.EXPIRY_THREE, 6);
        box.addView(AwayPictures.picture(activity, AwayPictures.MENU, AwayWording.MENU_PICTURE, PICTURE_DP), Ui.wide(activity, 8));
        line(activity, box, AwayWording.EXPIRY_FOUR, 12);
        box.addView(AwayPictures.picture(activity, AwayPictures.TAGS, AwayWording.MACHINES_PICTURE, PICTURE_DP), Ui.wide(activity, 8));
        line(activity, box, AwayWording.EXPIRY_TAGS, 8);
        if (phone) line(activity, box, AwayWording.EXPIRY_SKIP, 6);
        final TextView note = Ui.text(activity, "", Ui.SP_SECONDARY, Ui.BAD, false);
        note.setVisibility(View.GONE);
        box.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.OPEN_MACHINES, new View.OnClickListener() {
            @Override public void onClick(View view) { AwayViews.showNote(note, AwayViews.openUrl(activity, AwaySetup.MACHINES_URL)); }
        }), Ui.wide(activity, 12));
        box.addView(note, Ui.wide(activity, 4));
        if (more != null) box.addView(more, Ui.wide(activity, 6));
        else line(activity, box, AwayWording.EXPIRY_NO_CHECK, 8);
        return box;
    }
}
