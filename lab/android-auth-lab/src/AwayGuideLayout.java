package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * What a guide screen keeps between its redraws, and how it lays the intro and the steps out as one scrolling list ({@link AwayGuideViews#list}; owner,
 * 21 November 2026): which cards the user opened, the folds of the intro. Both {@link AwayActivity} and {@link AwayHostGuide} hold one.
 */
final class AwayGuideLayout {
    /** Builds the intro (what this is, the folds); {@code readyForTest} says whether to offer the shortcut, {@code jump} is what it does. */
    interface Intro {
        View build(boolean readyForTest, Runnable jump);
    }

    /** The folds of the intro: how it works, good to know. */
    final boolean[] howOpen = {false}, goodOpen = {false};
    /** The user's own openings and closings of cards; a card nobody touched is open only while it is the step to do next. */
    private final Set<AwayGuide.Id> opened = new HashSet<>(), closed = new HashSet<>();

    /** Draws the intro and the steps into {@code body}; {@code redraw} runs after anything that changes the layout. */
    void draw(final Activity activity, final LinearLayout body, final ScrollView scroll, final List<AwayGuide.Step> steps, final List<AwayGuideViews.Panel> panels,
              final Intro intro, final Runnable redraw) {
        final AwayGuide.Id current = steps.get(AwayGuide.current(steps)).id;
        final Set<AwayGuide.Id> open = new HashSet<>(opened); // the first step still to do is open by itself, unless the user closed it
        if (!closed.contains(current)) open.add(current);
        final View[] last = new View[1];
        body.addView(intro.build(AwayGuide.readyForTest(steps), new Runnable() { @Override public void run() {
            closed.remove(AwayGuide.Id.TEST);
            opened.add(AwayGuide.Id.TEST);
            redraw.run();
            scroll.post(new Runnable() { @Override public void run() { if (last[0] != null) scroll.smoothScrollTo(0, Math.max(0, last[0].getTop() + body.getTop() - Ui.dp(activity, 12))); } });
        } }));
        last[0] = AwayGuideViews.list(activity, body, panels, open, new AwayGuideViews.Toggle() { @Override public void toggle(AwayGuide.Id id) {
            if (open.contains(id)) { opened.remove(id); closed.add(id); } else { closed.remove(id); opened.add(id); }
            redraw.run();
        } });
    }
}
