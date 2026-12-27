package com.vokativ.phoneagent.authlab;

/**
 * The phone's Set-up area (src/HomeRows.java and the count words of src/Wording.java; issue #125 R4-18 and R4-03, owner, 13 November 2026), run on
 * the workstation: which pending offer is open (key expiry first, then the rows top to bottom, one at a time), how every other pending offer shows
 * (a dot and one line), which shields the Sign-ins row draws, and the words for the counts. Prints PASS or FAIL per check (tests/test_home_rows.py
 * reads them) and ALL PASS at the end.
 */
public final class HomeRowsCheck {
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

    static HomeRows.Show show(HomeRows.Row row, boolean key, boolean away, boolean prefs) { return HomeRows.show(row, key, away, prefs); }

    public static void main(String[] args) {
        check("key expiry is always the open one, whatever else is pending", new Body() { @Override public void run() {
            for (int bits = 0; bits < 4; bits++) {
                boolean away = (bits & 1) != 0, prefs = (bits & 2) != 0;
                expect(HomeRows.open(true, away, prefs) == HomeRows.Offer.KEY_EXPIRY, "away " + away + ", prefs " + prefs);
            }
        } });

        check("with no key expiry the rows are served top to bottom: preferences, then the away offer", new Body() { @Override public void run() {
            expect(HomeRows.open(false, true, true) == HomeRows.Offer.PREFERENCES, "both pending");
            expect(HomeRows.open(false, true, false) == HomeRows.Offer.AWAY, "away only");
            expect(HomeRows.open(false, false, true) == HomeRows.Offer.PREFERENCES, "preferences only");
            expect(HomeRows.open(false, false, false) == HomeRows.Offer.NONE, "nothing pending");
        } });

        check("only one row is open at a time, for every combination", new Body() { @Override public void run() {
            for (int bits = 0; bits < 8; bits++) {
                boolean key = (bits & 1) != 0, away = (bits & 2) != 0, prefs = (bits & 4) != 0;
                int open = 0;
                for (HomeRows.Row row : HomeRows.Row.values()) if (show(row, key, away, prefs) == HomeRows.Show.OPEN) open++;
                expect(open == ((key || away || prefs) ? 1 : 0), "key " + key + ", away " + away + ", prefs " + prefs + ": " + open + " open");
            }
        } });

        check("every other pending offer shows a dot and one line: nothing hides behind the open one", new Body() { @Override public void run() {
            // Key expiry open on the Away row; the preferences offer waits with a dot.
            expect(show(HomeRows.Row.AWAY, true, false, true) == HomeRows.Show.OPEN, "away row holds the open key expiry");
            expect(show(HomeRows.Row.PREFERENCES, true, false, true) == HomeRows.Show.DOT, "preferences waits");
            // The preferences offer open; the away offer waits.
            expect(show(HomeRows.Row.PREFERENCES, false, true, true) == HomeRows.Show.OPEN, "preferences open");
            expect(show(HomeRows.Row.AWAY, false, true, true) == HomeRows.Show.DOT, "away offer waits");
            // A row with nothing pending is plain, whatever is open elsewhere.
            expect(show(HomeRows.Row.SIGN_INS, true, true, true) == HomeRows.Show.PLAIN, "sign-ins never carries an offer");
            expect(show(HomeRows.Row.PREFERENCES, false, true, false) == HomeRows.Show.PLAIN, "preferences with no offer");
            expect(show(HomeRows.Row.AWAY, false, false, true) == HomeRows.Show.PLAIN, "away with no offer");
        } });

        check("the key-expiry reminder wins over the away offer on its own row", new Body() { @Override public void run() {
            expect(HomeRows.carried(HomeRows.Row.AWAY, true, true, false) == HomeRows.Offer.KEY_EXPIRY, "reminder first");
            expect(HomeRows.carried(HomeRows.Row.AWAY, false, true, false) == HomeRows.Offer.AWAY, "offer");
            expect(HomeRows.carried(HomeRows.Row.AWAY, false, false, false) == HomeRows.Offer.NONE, "none");
        } });

        check("the shields: the main agents always, Pi only when signed in or not confirmed", new Body() { @Override public void run() {
            expect(HomeRows.shield(false, false, false), "a main agent that is not signed in");
            expect(HomeRows.shield(false, true, false) && HomeRows.shield(false, false, true), "a main agent signed in or not confirmed");
            expect(!HomeRows.shield(true, false, false), "Pi not signed in");
            expect(HomeRows.shield(true, true, false), "Pi signed in");
            expect(HomeRows.shield(true, false, true), "Pi not confirmed");
        } });

        check("not confirmed only after a sign-in was started (R6-56): an agent never tried is not signed in, whatever the device does not know", new Body() { @Override public void run() {
            for (String harness : new String[] {"codex", "claude", "pi", "vibe"}) {
                expect(HomeRows.sign(harness, "unknown", false, false) == HomeRows.Sign.NOT_SIGNED_IN, harness + " never tried");
                expect(HomeRows.sign(harness, "unknown", true, false) == HomeRows.Sign.NOT_SIGNED_IN, harness + " checked by a status check, never signed in on this phone");
                expect(HomeRows.sign(harness, "unknown", false, true) == HomeRows.Sign.NOT_CONFIRMED, harness + " started, not confirmed");
                expect(HomeRows.sign(harness, "signed_in", false, false) == HomeRows.Sign.SIGNED_IN, harness + " signed in");
                expect(HomeRows.sign(harness, "signed_out", true, true) == HomeRows.Sign.NOT_SIGNED_IN, harness + " the device says signed out");
            }
            expect(HomeRows.sign("agy", "unknown", true, false) == HomeRows.Sign.NOT_CONFIRMED, "Antigravity after its sign-in went through: only a task confirms it");
            expect(HomeRows.sign("agy", "unknown", false, false) == HomeRows.Sign.NOT_SIGNED_IN, "Antigravity never tried");
            expect(HomeRows.sign("agy", "signed_in", true, true) == HomeRows.Sign.SIGNED_IN, "Antigravity confirmed by a task (#110)");
        } });

        check("a one-agent person: one agent signed in, nothing said about the others", new Body() { @Override public void run() {
            int signed = 0, unconfirmed = 0;
            String[] harnesses = {"codex", "claude", "agy", "vibe"};
            String[] states = {"signed_in", "unknown", "unknown", "unknown"};
            for (int i = 0; i < harnesses.length; i++) {
                HomeRows.Sign sign = HomeRows.sign(harnesses[i], states[i], false, false);
                if (sign == HomeRows.Sign.SIGNED_IN) signed++; else if (sign == HomeRows.Sign.NOT_CONFIRMED) unconfirmed++;
            }
            expect(Wording.signInCount(signed, unconfirmed).equals("1 signed in"), Wording.signInCount(signed, unconfirmed));
        } });

        check("the record of started sign-ins keeps agent ids per device and nothing else", new Body() { @Override public void run() {
            final java.util.Map<String, String> kept = new java.util.HashMap<>();
            SignInStarted started = new SignInStarted(new SignInStarted.Store() {
                @Override public String get(String key) { return kept.get(key); }

                @Override public void put(String key, String value) { kept.put(key, value); }
            });
            expect(!started.has("pinA", "codex"), "nothing at first");
            started.started("pinA", "codex");
            started.started("pinA", "pi");
            started.started("pinA", "codex");
            started.started("pinB", "vibe");
            expect(started.has("pinA", "codex") && started.has("pinA", "pi") && !started.has("pinA", "vibe"), "per device");
            expect(started.has("pinB", "vibe") && !started.has("pinB", "codex"), "another device is its own list");
            expect(kept.get("pinA").equals("codex,pi"), "no duplicates: " + kept.get("pinA"));
            started.started(null, "codex");
            started.started("pinA", "a,b");
            expect(kept.size() == 2 && kept.get("pinA").equals("codex,pi"), "a missing pin or a bad id writes nothing");
        } });

        check("every guide has a screenshot list for each of its steps, and the screenshots are the ones the app ships", new Body() { @Override public void run() {
            java.util.Set<String> known = new java.util.HashSet<>(java.util.Arrays.asList(SignInGuide.all()));
            String[][] flows = {{"device_code", "codex"}, {"paste_code", "claude"}, {"paste_code", "agy"}, {"paste_url", "pi"}, {"open_link", "vibe"}};
            for (String[] flow : flows) {
                SignInGuide.Step[] steps = SignInGuide.steps(flow[0], flow[1]);
                expect(steps.length == Wording.signInSteps(flow[0], flow[1]).length && steps.length >= 3, flow[1] + ": one step per sentence");
                for (SignInGuide.Step step : steps) {
                    expect(!step.text.isEmpty(), flow[1] + ": a step with no words");
                    for (String shot : step.shots) expect(known.contains(shot), flow[1] + ": unknown screenshot " + shot);
                }
            }
        } });

        check("the sign-in words: who makes each agent, and nothing about Oh My Pi or a partnership", new Body() { @Override public void run() {
            for (String harness : new String[] {"codex", "claude", "agy", "pi", "vibe"}) expect(Wording.maker(harness) != null, harness + " has a maker line");
            expect(Wording.maker("codex").contains("made by OpenAI"), "Codex is made by OpenAI");
            expect(Wording.maker("pi").contains("Earendil") && Wording.maker("pi").contains("Sign in with ChatGPT"), "Pi: Earendil, listed by OpenAI");
            for (String text : new String[] {Wording.maker("pi"), Wording.maker("codex")}) {
                expect(!text.toLowerCase(java.util.Locale.ENGLISH).contains("oh my pi") && !text.toLowerCase(java.util.Locale.ENGLISH).contains("partner"), "no Oh My Pi or partnership in: " + text);
            }
        } });

        check("the sign-in count words say no total and name not confirmed only when there is one", new Body() { @Override public void run() {
            expect(Wording.signInCount(2, 0).equals("2 signed in"), Wording.signInCount(2, 0));
            expect(Wording.signInCount(2, 1).equals("2 signed in, 1 not confirmed"), Wording.signInCount(2, 1));
            expect(Wording.signInCount(0, 1).equals("1 not confirmed"), Wording.signInCount(0, 1));
            expect(Wording.signInCount(1, 3).equals("1 signed in, 3 not confirmed"), Wording.signInCount(1, 3));
            expect(Wording.signInCount(0, 0).equals("None signed in"), Wording.signInCount(0, 0));
            for (int signed = 0; signed < 7; signed++) for (int unconfirmed = 0; unconfirmed < 7; unconfirmed++) {
                expect(!Wording.signInCount(signed, unconfirmed).contains(" of "), "no total in " + Wording.signInCount(signed, unconfirmed));
            }
        } });

        check("the preferences state and the device line", new Body() { @Override public void run() {
            expect(Wording.preferencesState(9, 9).equals("9 on") && Wording.preferencesState(3, 9).equals("3 on"), "n on");
            expect(Wording.preferencesState(0, 8).equals("All off") && Wording.preferencesState(0, 0).equals("Not set yet"), "all off / not set yet");
            expect(Wording.deviceLine("Ready", 82, true).equals("Ready \u00b7 battery 82 %, charging"), Wording.deviceLine("Ready", 82, true));
            expect(Wording.deviceLine("Working", 40, false).equals("Working \u00b7 battery 40 %, unplugged"), Wording.deviceLine("Working", 40, false));
            expect(Wording.deviceLine("Ready", null, false).equals("Ready") && Wording.deviceLine(null, 55, true).equals("Battery 55 %, charging") && Wording.deviceLine(null, null, false).isEmpty(), "missing parts");
        } });

        check("the device line says it did not answer only while nothing from the device was read", new Body() { @Override public void run() {
            expect(HomeRows.saysNotAnswered(false, false, false, false), "nothing read yet");
            expect(!HomeRows.saysNotAnswered(false, false, false, true), "the board answered (rows read from that device are on screen)");
            expect(!HomeRows.saysNotAnswered(false, false, true, false), "the account list answered");
            expect(!HomeRows.saysNotAnswered(false, true, false, false), "a health reply without a service state is still an answer");
            expect(!HomeRows.saysNotAnswered(true, true, true, true), "the service state was read");
        } });

        check("home says Ready only for a device that answered lately: a long-ago answer is Checking until the first answer or failure, and a device that cannot be reached is never Ready", new Body() { @Override public void run() {
            long now = 1_800_000_000_000L;
            expect(HomeRows.reach(true, 0, now - 5_000, now) == HomeRows.Reach.LIVE && HomeRows.reach(true, 0, now - (HomeRows.FRESH_MILLIS - 1), now) == HomeRows.Reach.LIVE, "an answer inside the window is the present state");
            expect(HomeRows.reach(true, 0, now - HomeRows.FRESH_MILLIS, now) == HomeRows.Reach.CHECKING && HomeRows.reach(true, 0, now - 3 * 3_600_000L, now) == HomeRows.Reach.CHECKING, "an older answer is not: the app that came back asks again and says Checking");
            expect(HomeRows.reach(true, 0, 0, now) == HomeRows.Reach.CHECKING, "a state of CONNECTED with no answer on record is not proof either");
            expect(HomeRows.reach(true, 0, now + 3_600_000L, now) == HomeRows.Reach.CHECKING, "an answer from the future (the clock was set back) proves nothing");
            expect(HomeRows.reach(false, 1, now, now) == HomeRows.Reach.UNREACHED && HomeRows.reach(false, 3, 0, now) == HomeRows.Reach.UNREACHED, "reconnecting after a failed attempt is UNREACHED, whenever the last answer was");
            expect(HomeRows.reach(false, 0, now - 7 * 86_400_000L, now) == HomeRows.Reach.CHECKING, "a pairing read from disk is RECONNECTING before anything was tried: Checking, not \"cannot be reached\"");
        } });

        check("the words for a device that cannot be reached say when it last answered, in the phone's own day", new Body() { @Override public void run() {
            java.util.Calendar noon = java.util.Calendar.getInstance();
            noon.set(2026, java.util.Calendar.NOVEMBER, 27, 12, 0, 0);
            noon.set(java.util.Calendar.MILLISECOND, 0);
            long now = noon.getTimeInMillis();
            expect(Wording.lastReached(now - 10_000, now).equals("Last reached just now"), Wording.lastReached(now - 10_000, now));
            expect(Wording.lastReached(now - 5 * 60_000L, now).equals("Last reached 5 min ago") && Wording.lastReached(now - 59 * 60_000L, now).equals("Last reached 59 min ago"), "minutes");
            expect(Wording.lastReached(now - 61 * 60_000L, now).equals("Last reached at 10:59"), "same day: " + Wording.lastReached(now - 61 * 60_000L, now));
            expect(Wording.lastReached(now - 3 * 86_400_000L, now).equals("Last reached 24 Nov, 12:00"), "another day: " + Wording.lastReached(now - 3 * 86_400_000L, now));
            expect(Wording.lastReached(0, now).isEmpty() && Wording.lastReached(now + 60_000, now).equals("Last reached just now"), "no answer on record says nothing (never \"not reached\": a record of an older build has none); a clock set back never says a negative time");
            expect(Wording.DEVICE_CHECKING.equals("Checking\u2026"), "the device line while checking");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        if (failures != 0) System.exit(1);
    }
}
