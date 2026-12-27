package com.vokativ.phoneagent.authlab;

/**
 * The state behind Back for a screen that has steps inside it: "Back is an in-app step now" or "Back leaves as the system does" (owner review,
 * 20 November 2026, #139 R5-04; moved to the platform's back API on 21 November 2026). Plain Java, so a workstation check covers it; {@link BackStepActivity}
 * is the Android side that registers the callback while {@link #active} is true. {@code onChange} runs only when the answer changes.
 */
final class StepBack {
    /** Told when Back starts or stops being an in-app step. */
    interface Change { void changed(boolean active); }

    private final Runnable step;
    private final Change onChange;
    private boolean active;

    /** @param step what Back does while it means "the previous step" */
    StepBack(Runnable step, Change onChange) { this.step = step; this.onChange = onChange; }

    /** Says whether Back is the previous step now. */
    void active(boolean wanted) {
        if (wanted == active) return;
        active = wanted;
        onChange.changed(wanted);
    }

    boolean active() { return active; }

    /** True when Back was an in-app step (done); false when the screen should leave as Android does. */
    boolean handle() {
        if (!active) return false;
        step.run();
        return true;
    }
}
