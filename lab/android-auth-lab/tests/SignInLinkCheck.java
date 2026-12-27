package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * What the sign-in screen keeps across a restart of itself (src/SignInLink.java), on the workstation: the one-time sign-in link is never
 * written to the saved state, whatever the screen was doing, and a restart gives back whether the page was opened but no address.
 * Prints PASS or FAIL per check (tests/test_sign_in_link.py reads them) and ALL PASS at the end.
 */
public final class SignInLinkCheck {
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

    /** A saved state that remembers every value written, so a leak shows under any key. */
    static final class Saved implements SignInLink.Sink, SignInLink.Source {
        final Map<String, Object> values = new HashMap<>();
        @Override public void putBoolean(String key, boolean value) { values.put(key, value); }
        @Override public void putString(String key, String value) { values.put(key, value); }
        @Override public boolean getBoolean(String key, boolean fallback) { Object value = values.get(key); return value instanceof Boolean ? (Boolean) value : fallback; }
        List<String> everything() {
            List<String> all = new ArrayList<>();
            for (Map.Entry<String, Object> entry : values.entrySet()) all.add(entry.getKey() + "=" + entry.getValue());
            return all;
        }
    }

    static final String TOKEN = "https://vibe.example.invalid/cli/sign-in?complete_token=FAKE-ONE-TIME-TOKEN";

    static void expectNoLink(Saved saved, String where) {
        for (String entry : saved.everything()) expect(!entry.contains("FAKE-ONE-TIME-TOKEN") && !entry.contains("vibe.example"), where + ": the saved state holds the link: " + entry);
    }

    public static void main(String[] args) {
        check("a restart while the sign-in waits keeps no link, only that the page was opened", new Body() { @Override public void run() {
            SignInLink held = new SignInLink();
            held.hold(TOKEN);
            held.markOpened();
            Saved saved = new Saved();
            held.save(saved);
            expectNoLink(saved, "waiting");
            SignInLink restored = new SignInLink();
            restored.restore(saved);
            expect(restored.address() == null, "the restarted screen holds no address until the device answers again");
            expect(restored.opened(), "but it knows the page was opened, so it does not open it a second time");
        } });

        check("the link is not saved before the page is opened either", new Body() { @Override public void run() {
            SignInLink held = new SignInLink();
            held.hold(TOKEN);
            Saved saved = new Saved();
            held.save(saved);
            expectNoLink(saved, "not opened");
            SignInLink restored = new SignInLink();
            restored.restore(saved);
            expect(!restored.opened() && restored.address() == null, "nothing was opened, nothing is held");
        } });

        check("a restore drops an address the screen was holding", new Body() { @Override public void run() {
            SignInLink held = new SignInLink();
            held.hold(TOKEN);
            held.restore(new Saved());
            expect(held.address() == null, "the address does not outlive a restore");
            expect(!held.opened(), "and nothing is marked opened that was not saved");
        } });

        check("the address is let go when the sign-in ends or the screen leaves it, and a new sign-in starts clean", new Body() { @Override public void run() {
            SignInLink held = new SignInLink();
            held.hold(TOKEN);
            held.markOpened();
            held.forgetAddress();
            expect(held.address() == null, "the address is gone at the end");
            expect(held.opened(), "whether the page was opened stays until the next start");
            Saved saved = new Saved();
            held.save(saved);
            expectNoLink(saved, "ended");
            held.hold(TOKEN);
            held.reset();
            expect(held.address() == null && !held.opened(), "a new sign-in starts with no address and nothing opened");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : "FAILED " + failures);
        if (failures != 0) System.exit(1);
    }
}
