package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Rect;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "Away from home" on the daily phone (D31; owner, 20 November 2026, #140 R6-48 to R6-54, #141 Q4): one screen that explains how it works, then the steps, numbered, with
 * whatever the app can read already ticked, so a phone that has Tailscale working starts at the first step that is not done. Four of the five steps are
 * "Tailscale on this phone" (read from Android: {@link TailscaleState}), "Tailscale on the spare device" (it told this phone its address: {@link AwayReady}), "keep it
 * running" and "keep it in Tailscale for good" (only the user can see these: "confirmed by you, not checked by the app"; the second is recommended, optional), and the
 * test, which makes two checks and says which side is broken ({@link AwayTest}). Optional everywhere: nothing here blocks home use. Back to home is the button at the bottom.
 *
 * One scrolling numbered checklist ({@link AwayGuideViews#list}; owner, 21 November 2026). All words are {@link AwayWording}; the state is {@link AwaySetup},
 * kept per spare device.
 */
public final class AwayActivity extends Activity {
    private static final String PREFS = "away_setup";
    /** The spare device's guide ({@link AwayHostGuide}) instead of the phone's: {@code where=tablet}, and the dashboard's lab scene if any. */
    static final String EXTRA_WHERE = "where", WHERE_TABLET = "tablet", EXTRA_SCENE = "scene";
    /** How often the Tailscale state of this phone is read while the screen is in front: the user may switch it on in the Tailscale app beside this one. */
    private static final long LOOK_MILLIS = 3_000;
    /** How often a real request goes to the device while the screen is in front: "Right now" is said from the last one (owner review, 27 November 2026). */
    private static final long PROBE_MILLIS = 10_000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LinearLayout body;
    private Link link;
    private boolean testing, preparing, visible, probing;
    /** What the last live request of this screen found: nothing yet, the device answered, or it did not. */
    private enum Reach { UNKNOWN, YES, NO }
    private Reach reach = Reach.UNKNOWN;
    private AwayGuideLayout layout;
    private AwayHostGuide tablet; // non-null on the spare device
    private final AwayReady ready = new AwayReady();
    private final Runnable askAgain = new Runnable() { @Override public void run() { prepareNow(); } };
    private final Runnable lookAgain = new Runnable() { @Override public void run() { look(); } };
    private final Runnable probeAgain = new Runnable() { @Override public void run() { probe(); } };
    private AwayTest.Outcome outcome;
    private ScrollView scrollView;
    private View resultView;
    private TailscaleState tailscale = TailscaleState.of(TailscaleState.Presence.NOT_INSTALLED);
    private String tailscaleKey = "";

    private static AwaySetup shared;

    /** The one away record of this process, over this app's private preferences: every screen reads and changes the same one. */
    static synchronized AwaySetup setup(Context context) {
        if (shared == null) {
            final SharedPreferences kept = context.getApplicationContext().getSharedPreferences(PREFS, MODE_PRIVATE);
            shared = new AwaySetup(new AwaySetup.Store() {
                @Override public String get(String name) { return kept.getString(name, null); }

                @Override public boolean commit(Map<String, String> values) {
                    SharedPreferences.Editor edit = kept.edit().clear();
                    for (Map.Entry<String, String> each : values.entrySet()) edit.putString(each.getKey(), each.getValue());
                    return edit.commit();
                }
            });
        }
        return shared;
    }

    /** Drops everything kept (a scripted test run starts clean). */
    static void forget(Context context) { setup(context).clear(); }

    static Intent intent(Context context) { return new Intent(context, AwayActivity.class); }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        layout = new AwayGuideLayout();
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        NarrowColumn column = new NarrowColumn(this, HomeViews.MAX_WIDTH_DP);
        int pad = Ui.dp(this, 20);
        column.setPadding(pad, pad, pad, pad);
        column.addView(Ui.text(this, AwayWording.TITLE, Ui.SP_TITLE, Ui.TEXT, true));
        body = Ui.column(this);
        column.addView(body, Ui.wide(this, 8));
        scroll.addView(column, new android.widget.FrameLayout.LayoutParams(android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        scrollView = scroll;
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        if (WHERE_TABLET.equals(getIntent().getStringExtra(EXTRA_WHERE))) {
            tablet = new AwayHostGuide(this, body, scroll, layout, getIntent().getStringExtra(EXTRA_SCENE));
            return;
        }
        try {
            link = Link.App.get(this);
        } catch (IOException keyProblem) {
            link = null;
        }
    }

    @Override protected void onResume() {
        super.onResume();
        if (tablet != null) { tablet.resume(); return; }
        visible = true;
        // An answer within the last 45 seconds is already "right now"; otherwise the line says it is checking until the first request ends.
        reach = link != null && HomeRows.reach(link.connection().state == PhoneLink.State.CONNECTED, link.connection().attempt, link.lastAnsweredMillis(), System.currentTimeMillis()) == HomeRows.Reach.LIVE ? Reach.YES : Reach.UNKNOWN;
        read();
        render();
        prepare(); // the user may be back from installing Tailscale; Wi-Fi is usually still on
        probe();
        main.postDelayed(lookAgain, LOOK_MILLIS);
    }

    @Override protected void onPause() {
        if (tablet != null) tablet.pause();
        visible = false;
        main.removeCallbacks(askAgain); // nothing is asked of the device for a screen nobody is looking at
        main.removeCallbacks(lookAgain);
        main.removeCallbacks(probeAgain);
        super.onPause();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    private String pin() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing == null ? null : pairing.devicePin;
    }

    private String deviceName() {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing == null ? null : pairing.deviceName;
    }

    /** Reads this phone's own Tailscale state; true if it changed since the last look. A quick local read, no network. */
    private boolean read() {
        if (link == null) return false;
        TailscaleState now = link.network().tailscale();
        String key = now.presence + "/" + now.address + "/" + now.tailnetDomain;
        boolean changed = !key.equals(tailscaleKey);
        tailscale = now;
        tailscaleKey = key;
        return changed;
    }

    private void look() {
        if (!visible) return;
        if (read() && !testing) render(); // another app (Tailscale) changed it while this screen waited
        main.postDelayed(lookAgain, LOOK_MILLIS);
    }

    /** Starts the readiness attempts from the short wait (the screen came into view). */
    private void prepare() {
        ready.restart();
        main.removeCallbacks(askAgain);
        prepareNow();
    }

    /**
     * One attempt in the background to get the device's Tailscale address on record while the user is still on Wi-Fi ({@link AwayReady#step}), then,
     * if the device has none yet, another after a growing wait for as long as the screen is in front. The test step tells the user to turn Wi-Fi
     * off only after this has succeeded (Greptile, PR #73, P1, and fix check 2): the phone's reconnect loop does not run on this screen and, with
     * Wi-Fi off, no stored route can bring the address.
     */
    private void prepareNow() {
        if (preparing || !visible || link == null || pin() == null) return;
        final Link used = link;
        preparing = true;
        worker.submit(new Runnable() { @Override public void run() {
            final AwayReady.State before = ready.state();
            final long delay = ready.step(deviceOf(used));
            final boolean changed = ready.state() != before;
            main.post(new Runnable() { @Override public void run() {
                preparing = false;
                if (changed && !testing) render();
                if (delay >= 0 && visible) main.postDelayed(askAgain, delay);
            } });
        } });
    }

    private AwayGuide.Facts facts() {
        String pin = pin();
        AwaySetup setup = setup(this);
        AwayGuide.Facts facts = new AwayGuide.Facts();
        facts.where = AwayGuide.Where.PHONE;
        facts.presence = tailscale.presence;
        facts.other = ready.state();
        facts.keepRunningDone = setup.battery(pin) == AwaySetup.Mark.CONFIRMED_BY_USER;
        facts.keyExpiryDone = setup.expiry(pin) == AwaySetup.Mark.CONFIRMED_BY_USER;
        facts.tested = setup.setUp(pin);
        facts.deviceSilent = deviceSilent();
        return facts;
    }

    /**
     * The address is on record, but a request just now found nothing there, and the cause may be the device's: this phone's own Tailscale is on and it has internet. A phone with no
     * internet or no Tailscale cannot say anything about the device (the outage sentence of home makes the same split, {@link AwayOutage}), so its step keeps what it had.
     */
    private boolean deviceSilent() {
        return reach == Reach.NO && link != null && tailscale.presence == TailscaleState.Presence.CONNECTED && tailscale.certain && AwaySetup.phoneHasInternet(link.network().networks()); // certain: Tailscale's own resolver or a *.ts.net domain, as AwayOutage requires (another VPN in the 100.x range is no proof)
    }

    /** How the last answer came, worked out when it came (review of #199: never from a later network): the live line's subtitle and the test result's. */
    private String liveRoute = "", testRoute = "";

    /** The route of an answer at {@code address} now, or empty. */
    private String routeNow(String address) {
        PhoneLink.Pairing pairing = link == null ? null : link.paired();
        return pairing == null ? "" : AwayWording.route(address, awayFromDeviceWifi(pairing));
    }

    /** This phone is not on the device's Wi-Fi (no Wi-Fi, or one that is not its network): a home address then answers through another Tailscale device. */
    private boolean awayFromDeviceWifi(PhoneLink.Pairing pairing) {
        return AwaySetup.place(link.network().networks(), pairing.addresses) == AwaySetup.Place.NOT_HOME;
    }

    /** What is true now between this phone and the device, from the last live request ({@link #probe}). */
    private String liveLine(String device) {
        switch (reach) {
            case YES: return AwayWording.liveYes(device, liveRoute);
            case NO: return AwayWording.liveNo(device, Wording.lastReached(link.lastAnsweredMillis(), System.currentTimeMillis()));
            default: return AwayWording.LIVE_CHECKING;
        }
    }

    /**
     * One real request to the device (GET /gw/v1/info) while this screen is in front, and again every {@link #PROBE_MILLIS}: the screen says what is true "right now" from it,
     * and drops the tick of the device's step when nothing answers, instead of showing the result of a test or an address kept from some day. Not while the test runs (it must not
     * look like an outage). It goes through the link's ordinary call, so the connection state and "last reached" follow it too.
     */
    private void probe() {
        if (!visible || link == null || pin() == null) return;
        if (probing || testing) { main.removeCallbacks(probeAgain); main.postDelayed(probeAgain, PROBE_MILLIS); return; } // not now (a test must not look like an outage): the next look comes later, the checks never stop
        probing = true;
        final Link used = link;
        worker.submit(new Runnable() { @Override public void run() {
            boolean answered;
            try { used.call("GET", "/gw/v1/info", null); answered = true; } catch (IOException unreachable) { answered = false; } // any answer at all is the device being there
            final boolean ok = answered;
            main.post(new Runnable() { @Override public void run() {
                probing = false;
                reach = ok ? Reach.YES : Reach.NO;
                if (ok) { PhoneLink.Pairing answered = link.paired(); liveRoute = routeNow(answered == null ? null : answered.lastGoodAddress); } // the probe's call moved "last good" to the address that answered it
                boolean refused = link.connection().state == PhoneLink.State.UNPAIRED; // a terminal refusal: the unpaired screen, and no more probes
                if (visible && !testing && (refused || !drawnLive.equals(liveLine(deviceName()) + deviceSilent()))) render(); // what is on screen (the live line with its "Last reached", the tablet's step) against what it would say now
                if (visible && !refused) main.postDelayed(probeAgain, PROBE_MILLIS);
            } });
        } });
    }

    /** The live line and the tablet's step as the last draw showed them: a probe redraws when the screen would say something else now. */
    private String drawnLive = "";

    private void render() {
        drawnLive = liveLine(deviceName()) + deviceSilent();
        body.removeAllViews();
        AwayReady.Screen shown = AwayReady.screen(pin() != null, link != null && link.connection().state == PhoneLink.State.UNPAIRED, ready.state());
        if (shown == AwayReady.Screen.NOT_PAIRED) {
            body.addView(Ui.text(this, Wording.AWAY_NOT_PAIRED, Ui.SP_BODY, Ui.BAD, false));
            body.addView(backHome(), Ui.wide(this, 16));
            return;
        }
        if (shown == AwayReady.Screen.UNPAIRED) { // refused by the device: the pairing record stays until the user unpairs, so the record alone says nothing
            body.addView(Ui.text(this, Wording.UNPAIRED, Ui.SP_BODY, Ui.BAD, false));
            body.addView(backHome(), Ui.wide(this, 16));
            return;
        }
        final List<AwayGuide.Step> steps = AwayGuide.steps(facts());
        List<AwayGuideViews.Panel> panels = new ArrayList<>();
        final String device = deviceName();
        for (int i = 0; i < steps.size(); i++) panels.add(panel(steps.get(i), i + 1, device));
        resultView = null;
        final boolean works = setup(this).setUp(pin());
        final long tested = setup(this).get().tested;
        layout.draw(this, body, scrollView, steps, panels, new AwayGuideLayout.Intro() {
            @Override public View build(boolean readyForTest, Runnable jump) {
                // The result of the test is a day (owner review, 27 November 2026); what is true now is its own line, from a real request.
                return AwayGuideViews.intro(AwayActivity.this, layout, true, device, works ? AwayWording.worked(tested) : AwayWording.NOT_TESTED, works ? Ui.GOOD : Ui.MUTED,
                    liveLine(device), reach == Reach.YES ? Ui.GOOD : reach == Reach.NO ? Ui.NEEDS_WORD : Ui.MUTED, readyForTest && !works, jump);
            }
        }, new Runnable() { @Override public void run() { render(); } });
        body.addView(backHome(), Ui.wide(this, 20));
    }

    private AwayGuideViews.Panel panel(AwayGuide.Step step, int number, String device) {
        String title, words = AwayWording.state(step, device, setup(this).get().tested);
        View content;
        switch (step.id) {
            case THIS_APP: title = AwayWording.STEP_THIS_PHONE; content = AwayContent.thisApp(this, true, device, tailscale, null); break;
            case OTHER_APP: title = AwayWording.stepOther(device); content = otherContent(device); break;
            case KEEP_RUNNING: title = AwayWording.stepKeepRunning(true, device); content = keepContent(device); break;
            case KEY_EXPIRY: title = AwayWording.stepKeyExpiry(true, device); content = AwayContent.keyExpiry(this, true, device, confirmButton(setup(this), pin(), AwaySetup.Row.EXPIRY)); break;
            default: title = AwayWording.STEP_TEST; content = testContent(device); break;
        }
        return new AwayGuideViews.Panel(step, number, title, words, content);
    }

    private View backHome() {
        return Ui.button(this, Ui.Kind.OUTLINE, AwayWording.BACK_HOME, new View.OnClickListener() {
            @Override public void onClick(View view) { finish(); }
        });
    }

    // --- the steps' contents -----------------------------------------------------------------------------------------------------------

    private View otherContent(String device) {
        switch (ready.state()) {
            case READY: return AwayGuideViews.lines(this, deviceSilent() ? AwayWording.otherSilent(device) : AwayWording.otherReady(device), Ui.SP_BODY, deviceSilent() ? Ui.NEEDS_WORD : Ui.TEXT);
            case WAITING_FOR_DEVICE: return AwayGuideViews.lines(this, AwayWording.otherWaiting(device), Ui.SP_BODY, Ui.TEXT);
            default: return AwayGuideViews.lines(this, AwayWording.otherAsking(device), Ui.SP_BODY, Ui.TEXT);
        }
    }

    private View keepContent(String device) {
        LinearLayout box = Ui.column(this);
        box.addView(AwayGuideViews.lines(this, AwayWording.keepWhy(true, device) + AwayWording.LINE + AwayWording.keepHow(true, device), Ui.SP_BODY, Ui.TEXT));
        box.addView(AwayGuideViews.text(this, AwayWording.KEEP_PHONE_NOTE, Ui.SP_SECONDARY, Ui.MUTED), Ui.wide(this, 8));
        box.addView(confirmButton(setup(this), pin(), AwaySetup.Row.BATTERY), Ui.wide(this, 10));
        return box;
    }

    /** "I've done this" while the step is to do; "Not done yet" (an undo) once it is confirmed. A save that fails says so under the button and changes nothing. */
    private View confirmButton(final AwaySetup setup, final String pin, final AwaySetup.Row row) {
        boolean confirmed = (row == AwaySetup.Row.BATTERY ? setup.battery(pin) : setup.expiry(pin)) == AwaySetup.Mark.CONFIRMED_BY_USER;
        LinearLayout box = Ui.column(this);
        final TextView savedView = AwayViews.saveNote(this);
        final AwayAnswers.Note saved = AwayViews.noteOf(savedView);
        box.addView(Ui.button(this, Ui.Kind.TONAL, confirmed ? AwayWording.UNDO_THIS : AwayWording.DONE_THIS, new View.OnClickListener() {
            @Override public void onClick(View view) {
                AwayAnswers.toggleRow(setup, pin, row, System.currentTimeMillis(), saved, new Runnable() { @Override public void run() { render(); } });
            }
        }));
        box.addView(savedView, Ui.wide(this, 4));
        return box;
    }

    private View testContent(String device) {
        LinearLayout box = Ui.column(this);
        box.addView(AwayGuideViews.lines(this, AwayWording.testTwo(device), Ui.SP_BODY, Ui.TEXT));
        // Wi-Fi is mentioned only once the device's Tailscale address is on record: with Wi-Fi off, nothing could bring it any more.
        AwayReady.State state = ready.state();
        box.addView(AwayGuideViews.lines(this, AwayWording.readiness(state, device), Ui.SP_BODY, state == AwayReady.State.READY ? Ui.GOOD : Ui.MUTED), Ui.wide(this, 12));
        box.addView(Ui.button(this, Ui.Kind.PRIMARY, AwayWording.TEST, new View.OnClickListener() {
            @Override public void onClick(View view) { runTest(); }
        }), Ui.wide(this, 12));
        box.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AwayWording.TEST_LATER, new View.OnClickListener() {
            @Override public void onClick(View view) { finish(); }
        }), Ui.wide(this, 4));
        LinearLayout result = Ui.column(this);
        if (testing) {
            result.addView(Ui.text(this, AwayWording.TESTING, Ui.SP_BODY, Ui.MUTED, false));
        } else if (outcome != null) {
            AwayTest.Side phone = AwayTest.phoneSide(outcome), there = AwayTest.deviceSide(outcome);
            if (phone != AwayTest.Side.NOT_CHECKED || there != AwayTest.Side.NOT_CHECKED) {
                result.addView(AwayGuideViews.lines(this, AwayWording.checkPhone(phone) + AwayWording.LINE + AwayWording.checkDevice(device, there), Ui.SP_BODY, Ui.TEXT), Ui.wide(this, 0));
            }
            String how = outcome == AwayTest.Outcome.PASSED ? testRoute : "";
            result.addView(AwayGuideViews.lines(this, AwayWording.outcome(outcome, device) + (how.isEmpty() ? "" : AwayWording.LINE + how), Ui.SP_BODY, outcome == AwayTest.Outcome.PASSED ? Ui.GOOD : Ui.BAD), Ui.wide(this, 8));
        }
        box.addView(result, Ui.wide(this, 10));
        resultView = result;
        return box;
    }

    // --- the test ---------------------------------------------------------------------------------------------------------------------

    /** The link as {@link AwayTest} sees it: the phone's exceptions become the test's, so a revocation is never read as a missing address. */
    static AwayTest.Device deviceOf(final Link used) {
        return new AwayTest.Device() {
            @Override public boolean hasTailscaleAddress() { return used.hasTailscaleAddress(); }

            @Override public void learnTailscaleAddress() throws IOException {
                try { used.learnTailscaleAddresses(); } catch (PhoneLink.NotPairedException refused) { throw new AwayTest.Unpaired(refused.getMessage()); }
            }

            @Override public String reachViaTailscale() throws IOException {
                try {
                    return used.reachViaTailscale();
                } catch (PhoneLink.NotPairedException refused) {
                    throw new AwayTest.Unpaired(refused.getMessage());
                } catch (PhoneLink.NoTailscaleAddressException none) {
                    throw new AwayTest.NoAddress(none.getMessage());
                }
            }

            @Override public List<String> tailscaleAddresses() {
                PhoneLink.Pairing pairing = used.paired();
                return pairing == null ? new ArrayList<String>() : TailscaleState.tailscaleAddresses(pairing.addresses);
            }
        };
    }

    /** The test step, in the background: the whole sequence of {@link AwayTest#run}. Passing is stored; every other end says which side to check and changes nothing. */
    private void runTest() {
        if (testing || link == null) return;
        final Link used = link;
        final String pin = pin();
        if (pin == null) return;
        testing = true;
        outcome = null;
        render();
        showResult();
        worker.submit(new Runnable() { @Override public void run() {
            final AwayTest.Outcome ended = AwayTest.run(deviceOf(used), used.network(), setup(AwayActivity.this), pin, System.currentTimeMillis());
            final String passedRoute = ended == AwayTest.Outcome.PASSED ? routeNow(setup(AwayActivity.this).get().address) : ""; // read here, right after the test's own network checks, not later on the main thread
            main.post(new Runnable() { @Override public void run() {
                testing = false;
                outcome = ended;
                if (ended == AwayTest.Outcome.PASSED) { reach = Reach.YES; testRoute = passedRoute; liveRoute = testRoute; } // the route of the answer that passed, read now, while the phone is still away // the test has just reached the device: "Right now" must not say the opposite
                read();
                render();
                showResult();
            } });
        } });
    }

    /** After a test starts or answers, scrolls so the whole result is on screen (every outcome, not only failures). */
    private void showResult() {
        final ScrollView scroller = scrollView;
        final View shown = resultView;
        if (scroller == null || shown == null) return;
        scroller.post(new Runnable() {
            @Override public void run() {
                // The ScrollView's own rule for "make this rectangle visible": it knows its padding (Ui.fitSystemBars puts the status-bar inset there).
                shown.requestRectangleOnScreen(new Rect(0, 0, shown.getWidth(), shown.getHeight() + Ui.dp(AwayActivity.this, 80)), false);
            }
        });
    }
}
