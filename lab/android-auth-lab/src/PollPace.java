package com.vokativ.phoneagent.authlab;

/**
 * How long the phone waits before it asks the device again while a screen follows something that changes (a sign-in, a task). Plain Java,
 * so the workstation runs it (tests/PollPaceCheck.java).
 *
 * Every poll is one connection to the device, and the device writes one log line per connection. Android's guidance (developer.android.com,
 * "Minimize the effect of regular updates") is to ask less when nothing changes and never to poll for something nobody is looking at; the screens
 * already stop their polls in onPause (which Android calls when the screen goes off), so this class only covers the time the screen is in front.
 *
 * Fast while things change: one second for the first {@link #FAST_POLLS} answers that are the same as the one before, then two seconds for
 * {@link #MEDIUM_POLLS}, then {@link #SLOW_MILLIS}. Any answer that differs from the last one, and any restart (the user did something, or the
 * screen came back), goes back to one second. A failed poll (no answer) counts as "the same": the device is not there, so asking faster helps
 * nobody.
 */
final class PollPace {
    static final long FAST_MILLIS = 1000, MEDIUM_MILLIS = 2000, SLOW_MILLIS = 5000;
    static final int FAST_POLLS = 5, MEDIUM_POLLS = 5;

    private int same;
    private String last;

    /** The next poll comes after one second again: something just happened that the screen wants to follow quickly. */
    synchronized void restart() {
        same = 0;
        last = null;
    }

    /** Records one answer (null: no answer). An answer that differs from the one before restarts the fast pace; the same one slows it. */
    synchronized void polled(String answer) {
        if (answer != null && !answer.equals(last)) {
            same = 0;
            last = answer;
        } else {
            same++;
        }
    }

    /** How long to wait before the next poll. */
    synchronized long delayMillis() {
        if (same < FAST_POLLS) return FAST_MILLIS;
        if (same < FAST_POLLS + MEDIUM_POLLS) return MEDIUM_MILLIS;
        return SLOW_MILLIS;
    }
}
