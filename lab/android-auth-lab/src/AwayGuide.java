package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;

/**
 * The steps of "Away from home" and where each one stands, for both devices (owner, 20 November 2026, #141 Q4: the phone and the spare device each get a guide; with Tailscale already installed and working a shorter one). Plain Java, so the workstation runs the rules (tests/AwaySetupCheck.java);
 * {@link AwayGuideViews} draws them and {@link AwayWording} has the words.
 *
 * A step is either checked by the app, confirmed by the user ("not checked by the app": only where nothing can be read), or still to do. Whatever the
 * app can read it reads, so a user with Tailscale already working starts at the first step that is not done, with the rest already ticked.
 */
final class AwayGuide {
    private AwayGuide() { }

    /** Which device is showing the guide. */
    enum Where { PHONE, TABLET }

    /**
     * The five steps, as the phone lists them: Tailscale on this phone, Tailscale on the other device, keep it running there, the key-expiry step, the test.
     * On the tablet: THIS_APP, KEEP_RUNNING, KEY_EXPIRY and TEST (which is "finish on your phone"); OTHER_APP is not listed.
     */
    enum Id { THIS_APP, OTHER_APP, KEEP_RUNNING, KEY_EXPIRY, TEST }

    /** How a step stands. */
    enum State {
        /** The app saw it. */
        DONE_CHECKED,
        /** The user said so; the app cannot read it. */
        DONE_CONFIRMED,
        /** Needed, not done. */
        TO_DO,
        /** The app is asking the other device now. */
        ASKING,
        /** The app asked and has no answer yet (the other device is not on Tailscale, or not reachable now). */
        WAITING,
        /** The device's Tailscale address is on record but the device does not answer now (a live request of this screen found nothing): not ticked, whatever was true before. */
        SILENT,
        /** Recommended, not done, never blocks anything. */
        RECOMMENDED
    }

    /** One step. {@code required}: the guide's current step is the first required one that is not done. */
    static final class Step {
        final Id id;
        final State state;
        final boolean required;

        Step(Id id, State state, boolean required) { this.id = id; this.state = state; this.required = required; }

        boolean done() { return state == State.DONE_CHECKED || state == State.DONE_CONFIRMED; }
    }

    /** What the guide knows. {@code other}: how the phone's question to the spare device went ({@link AwayReady}); unused on the tablet. */
    static final class Facts {
        Where where = Where.PHONE;
        TailscaleState.Presence presence = TailscaleState.Presence.NOT_INSTALLED;
        AwayReady.State other = AwayReady.State.CHECKING;
        /** Keep Tailscale running (battery set to Unrestricted on the spare device): confirmed by the user on the phone, read by the app on the tablet. */
        boolean keepRunningDone, keepRunningChecked;
        boolean keyExpiryDone, tested;
        /** The device did not answer the live request of this screen (see {@link AwayActivity}); false while no request has ended, and on the spare device. */
        boolean deviceSilent;
    }

    static List<Step> steps(Facts f) {
        List<Step> out = new ArrayList<>();
        out.add(new Step(Id.THIS_APP, f.presence == TailscaleState.Presence.CONNECTED ? State.DONE_CHECKED : State.TO_DO, true));
        if (f.where == Where.PHONE) {
            State other = f.other == AwayReady.State.READY ? (f.deviceSilent ? State.SILENT : State.DONE_CHECKED) : f.other == AwayReady.State.WAITING_FOR_DEVICE ? State.WAITING : State.ASKING;
            out.add(new Step(Id.OTHER_APP, other, true));
        }
        out.add(new Step(Id.KEEP_RUNNING, f.keepRunningChecked ? (f.keepRunningDone ? State.DONE_CHECKED : State.TO_DO) : f.keepRunningDone ? State.DONE_CONFIRMED : State.RECOMMENDED, f.keepRunningChecked));
        out.add(new Step(Id.KEY_EXPIRY, f.keyExpiryDone ? State.DONE_CONFIRMED : State.RECOMMENDED, false));
        out.add(new Step(Id.TEST, f.where == Where.PHONE ? (f.tested ? State.DONE_CHECKED : State.TO_DO) : State.TO_DO, f.where == Where.PHONE));
        return out;
    }

    /** The index of the step to open first: the first required one that is not done; else the last (the test). */
    static int current(List<Step> steps) {
        for (int i = 0; i < steps.size(); i++) if (steps.get(i).required && !steps.get(i).done() && steps.get(i).id != Id.TEST) return i;
        return steps.size() - 1;
    }

    /** True if every step the app can check is done: the test is the next thing (phone) or the phone's turn (tablet). */
    static boolean readyForTest(List<Step> steps) {
        for (Step each : steps) if (each.required && each.id != Id.TEST && !each.done()) return false;
        return true;
    }
}
