package com.vokativ.phoneagent.authlab;

/**
 * The pace of the phone's polls (src/PollPace.java), run on the workstation: one second while the answers change, slower while they repeat,
 * back to one second on a change or a restart, a failed poll counts as no change. It also simulates a wait in which nothing changes and counts
 * the connections (every connection is one line in the device's log); docs/PHONE_CLIENT.md quotes these numbers.
 * Prints PASS or FAIL per check (tests/test_poll_pace.py reads them) and ALL PASS at the end.
 */
public final class PollPaceCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    /** The first poll is at second 0; each later one comes after the pace's delay. Counts the polls up to and including {@code seconds}. */
    static int polls(PollPace pace, int seconds, String answer) {
        long clock = 0;
        int count = 0;
        while (clock <= seconds * 1000L) {
            pace.polled(answer);
            count++;
            clock += pace.delayMillis();
        }
        return count;
    }

    public static void main(String[] args) {
        check("one second while the answers change", new Body() { @Override public void run() {
            PollPace pace = new PollPace();
            expect(pace.delayMillis() == 1000, "a new pace starts fast");
            for (int i = 0; i < 50; i++) {
                pace.polled("answer " + i);
                expect(pace.delayMillis() == 1000, "a changed answer keeps one second, poll " + i);
            }
        } });

        check("the same answer slows the pace: 1 s for the first five polls, 2 s for the next five, then 5 s", new Body() { @Override public void run() {
            PollPace pace = new PollPace();
            long[] delays = new long[14];
            for (int i = 0; i < delays.length; i++) {
                pace.polled("same");
                delays[i] = pace.delayMillis();
            }
            long[] expected = {1000, 1000, 1000, 1000, 1000, 2000, 2000, 2000, 2000, 2000, 5000, 5000, 5000, 5000};
            for (int i = 0; i < expected.length; i++) expect(delays[i] == expected[i], "delay after poll " + i + " was " + delays[i] + ", expected " + expected[i]);
        } });

        check("a changed answer, a restart or a screen coming back goes straight back to one second", new Body() { @Override public void run() {
            PollPace pace = new PollPace();
            for (int i = 0; i < 30; i++) pace.polled("same");
            expect(pace.delayMillis() == 5000, "slow after thirty identical answers");
            pace.polled("different");
            expect(pace.delayMillis() == 1000, "a different answer");
            for (int i = 0; i < 30; i++) pace.polled("different");
            expect(pace.delayMillis() == 5000, "slow again");
            pace.restart();
            expect(pace.delayMillis() == 1000, "restart");
            pace.polled("different");
            expect(pace.delayMillis() == 1000, "after a restart the first answer counts as a change even if it equals the one before");
        } });

        check("a failed poll counts as the same answer, so an unreachable device is not asked faster", new Body() { @Override public void run() {
            PollPace pace = new PollPace();
            pace.polled("answer");
            for (int i = 0; i < 12; i++) pace.polled(null);
            expect(pace.delayMillis() == 5000, "twelve failures slow the pace");
            pace.polled("answer");
            expect(pace.delayMillis() == 5000, "the same answer as before the failures is not a change: " + pace.delayMillis());
            pace.polled("new answer");
            expect(pace.delayMillis() == 1000, "a new answer is");
        } });

        check("a wait in which nothing changes: 20 connections in the first minute, 68 in five minutes and 728 in an hour, against 61, 301 and 3601 at one a second", new Body() { @Override public void run() {
            expect(polls(new PollPace(), 60, "same") == 20, "one minute: " + polls(new PollPace(), 60, "same"));
            expect(polls(new PollPace(), 300, "same") == 68, "five minutes: " + polls(new PollPace(), 300, "same"));
            expect(polls(new PollPace(), 3600, "same") == 728, "an hour: " + polls(new PollPace(), 3600, "same"));
            System.out.println("INFO unchanged wait: 60 s " + polls(new PollPace(), 60, "same") + " polls, 300 s " + polls(new PollPace(), 300, "same")
                + " polls, 3600 s " + polls(new PollPace(), 3600, "same") + " polls (one a second: 61, 301, 3601)");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
