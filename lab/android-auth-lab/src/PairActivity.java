package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.Intent;
import android.content.res.Configuration;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The Pair screen of the spare device (note 34 section 6.4, wireframe W3). Its own screen: the pairing code (the QR) lives only here, is made when the
 * screen opens and closed when it is left. It offers Get a new code, says when the code has expired, and has a "Don't have the app yet?" link (the store-link
 * code is a PLACEHOLDER until a store listing exists). It ends on "Paired with <phone>" and Done, which lands on the dashboard: the listener tells it when a
 * pairing completes ({@link PhoneListener.Paired}), a repeat pairing by a phone already on the list included (the paired count does not change then).
 *
 * In the first run (extra {@code first_run}) it is step 4 of 4; Back goes to step 3 ({@link BackStepActivity}). Words: {@link HostWording} and the first run's {@link Wording}.
 */
public final class PairActivity extends BackStepActivity {
    private static final long TICK_MILLIS = 1000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private LinearLayout content;
    private boolean firstRun, resumed, offerPending, appShown;
    private int offerGeneration, pairingsAtOffer;
    private long offerExpires, shownOffer = -1; // shownOffer: the generation of the offer whose code is on screen; -1 none
    private String uri, shortText, note = Wording.LISTENER_STARTING, pairedName; // pairedName != null: the end state; shortText: the typed code as shown
    private List<String> places; // where to type, under the code: this device's addresses with the short code's port
    private QrView qr;
    private TextView noteView, codeView, codeLabel, addressView; // under the QR: the short code, its label and where to find this device, kept in step with uri

    /**
     * The one place the code changes: the text under the QR follows, so Get a new code shows the new code, not the old. {@code null} clears it,
     * and from then on no completion counts as this screen's until a new offer is shown (review of #162: a late completion of the old code
     * during Get a new code must not end the screen).
     */
    private void setUri(String value) {
        uri = value;
        if (value == null) { shortText = null; places = null; shownOffer = -1; }
        showCode();
    }

    private void setOffer(PhoneGateway.OfferInfo offer) {
        uri = offer.uri;
        shortText = offer.shortCode;
        places = offer.places;
        shownOffer = offer.generation;
        showCode();
    }

    /**
     * Draws the short code and the address hint from {@link #shortText} and {@link #places}; blank when there is no code. The code is only the
     * view's text, never its content description too (review of #162: one form of a live credential for the screen tests to withhold).
     */
    private void showCode() {
        if (codeView == null) return;
        boolean has = shortText != null;
        codeLabel.setVisibility(has ? View.VISIBLE : View.GONE);
        codeView.setText(has ? shortText : "");
        addressView.setText(has && places != null ? Wording.addressHint(places) : "");
        addressView.setVisibility(has && places != null ? View.VISIBLE : View.GONE);
    }


    /** Back: in the first run to step 3, "Get the app" (#139 R5-04: Back never leaves the app from a step); on the end state to the dashboard; else the usual. */
    private void previous() {
        if (!firstRun) { finish(); return; }
        if (pairedName != null) { done(); return; }
        getSharedPreferences(Role.PREFS, MODE_PRIVATE).edit().putInt(Role.STEP, FirstRunActivity.STEP_APP).apply();
        startActivity(new Intent(this, FirstRunActivity.class));
        finish();
    }

    @Override protected void onBackStep() { previous(); }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Ui.secure(this); // the offer, its QR, its short code and the code typed here must not reach any capture
        firstRun = getIntent().getBooleanExtra("first_run", false);
        backStep(firstRun);
        ScrollView scroll = new ScrollView(this);
        content = Ui.column(this);
        int pad = Ui.dp(this, 20);
        content.setPadding(pad, pad, pad, pad);
        scroll.addView(content);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        render();
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        PhoneGateway.setPairedWatcher(new PhoneListener.Paired() {
            // A completion of an earlier offer, arriving after Get a new code, is not this code's: the new code stays (review of #162).
            @Override public void paired(final String phoneName, final long offer) {
                main.post(new Runnable() { @Override public void run() { if (offer == shownOffer) showPaired(phoneName); } });
            }
        });
        if (pairedName == null) openOffer();
        main.postDelayed(ticker, TICK_MILLIS);
    }

    @Override protected void onPause() {
        resumed = false;
        main.removeCallbacks(ticker);
        PhoneGateway.setPairedWatcher(null);
        super.onPause();
    }

    @Override protected void onStop() {
        closeOffer(); // a code on a screen nobody is looking at is a secret left lying about
        super.onStop();
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        super.onDestroy();
    }

    /** Turning the device keeps the code: it is drawn again from the text this screen holds, not closed and made again. */
    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config);
        render();
    }

    private boolean landscape() { return getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE; }

    // --- drawing ------------------------------------------------------------------------------------------------------------------------

    private void render() {
        content.removeAllViews();
        qr = null; noteView = null;
        if (firstRun) {
            content.addView(FirstRunArt.stepHeader(this, 4, pairedName != null ? null : new View.OnClickListener() { @Override public void onClick(View view) { previous(); } }));
        } else {
            content.addView(topBar(), Ui.wide(this, 0));
        }
        if (pairedName != null) { renderPaired(); return; }
        qr = new QrView(this);
        qr.setContentDescription(Wording.QR_DESCRIPTION);
        qr.setMaxSide(qrSide());
        LinearLayout words = Ui.column(this);
        TextView title = Ui.text(this, HostWording.PAIR_TITLE, 26, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        if (firstRun && landscape()) words.addView(title, Ui.wide(this, 12));
        words.addView(Ui.text(this, Wording.PAIR_ON_DEVICE, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, firstRun ? 8 : 12));
        noteView = Ui.text(this, note, Ui.SP_SECONDARY, Ui.MUTED, false);
        words.addView(noteView, Ui.wide(this, 8));
        words.addView(Ui.button(this, Ui.Kind.OUTLINE, Wording.GET_NEW_CODE, new View.OnClickListener() {
            @Override public void onClick(View view) { openOffer(); }
        }), Ui.wide(this, 12));
        View code = codeText();
        words.addView(appLink(), Ui.wide(this, 4));
        if (landscape()) {
            LinearLayout row = Ui.row(this);
            row.setGravity(Gravity.TOP);
            LinearLayout left = Ui.column(this);
            left.addView(qr, centred());
            // The QR takes the screen's height (R1-06), so the short code goes with the words on the right, where it is seen without scrolling.
            words.addView(code, firstRun ? 2 : 1, Ui.wide(this, 4));
            row.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            right.leftMargin = Ui.dp(this, 20);
            row.addView(words, right);
            content.addView(row, Ui.wide(this, 12));
        } else {
            if (firstRun) content.addView(title, Ui.wide(this, 12));
            content.addView(qr, centred());
            content.addView(code, Ui.wide(this, 6));
            content.addView(words, Ui.wide(this, 0));
        }
        if (uri != null && !qr.setText(uri)) uri = null;
    }

    private View topBar() {
        LinearLayout bar = Ui.row(this);
        Button back = Ui.button(this, Ui.Kind.TEXT_ONLY, HostWording.BACK_ARROW, new View.OnClickListener() {
            @Override public void onClick(View view) { finish(); }
        });
        back.setContentDescription(HostWording.BACK);
        bar.addView(back);
        TextView title = Ui.text(this, HostWording.PAIR_TITLE, 22, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        bar.addView(title);
        return bar;
    }

    /**
     * The short code under the QR (owner, 21 November 2026; docs/PHONE_CLIENT.md section 3.1): 8 symbols in two groups, selectable, with where to find this device if the phone cannot. The long link
     * is no longer shown; the QR carries it.
     */
    private View codeText() {
        LinearLayout box = Ui.column(this);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        codeLabel = Ui.text(this, Wording.TYPE_CODE_ON_PHONE, Ui.SP_SECONDARY, Ui.MUTED, false);
        codeLabel.setGravity(Gravity.CENTER);
        codeView = Ui.text(this, "", 34, Ui.TEXT, true);
        codeView.setTypeface(android.graphics.Typeface.MONOSPACE, android.graphics.Typeface.BOLD);
        codeView.setLetterSpacing(0.08f);
        codeView.setGravity(Gravity.CENTER);
        codeView.setTextIsSelectable(true);
        addressView = Ui.text(this, "", 12, Ui.MUTED, false);
        addressView.setGravity(Gravity.CENTER);
        box.addView(codeLabel, Ui.wide(this, 4));
        box.addView(codeView, Ui.wide(this, 2));
        box.addView(addressView, Ui.wide(this, 4));
        showCode();
        return box;
    }

    /** "Don't have the app yet?": the code that opens sminarium.com, which links to the store. */
    private View appLink() {
        LinearLayout box = Ui.column(this);
        final LinearLayout panel = Ui.column(this);
        QrView code = FirstRunActivity.appCode(this);
        code.setMaxSide(Ui.dp(this, 200));
        panel.addView(Ui.text(this, Wording.APP_WHY, Ui.SP_SECONDARY, Ui.TEXT, false), Ui.wide(this, 4));
        panel.addView(code, centred());
        panel.addView(Ui.text(this, Wording.APP_ADDRESS, Ui.SP_SECONDARY, Ui.MUTED, false), Ui.wide(this, 8));
        panel.setVisibility(appShown ? View.VISIBLE : View.GONE);
        final Button link = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.disclosure(HostWording.DONT_HAVE_APP, appShown), null);
        link.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                appShown = !appShown;
                panel.setVisibility(appShown ? View.VISIBLE : View.GONE);
                link.setText(Wording.disclosure(HostWording.DONT_HAVE_APP, appShown));
            }
        });
        box.addView(link);
        box.addView(panel);
        return box;
    }

    /** The end state: the code is replaced by the success message, never by an empty space. */
    private void renderPaired() {
        LinearLayout box = Ui.column(this);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        View check = Glyphs.badge(this, Glyphs.State.SIGNED_IN, 56);
        box.addView(check, centredSized(56));
        TextView said = Ui.text(this, HostWording.pairedWith(pairedName), 26, Ui.TEXT, true);
        said.setGravity(Gravity.CENTER);
        said.setAccessibilityHeading(true);
        box.addView(said, Ui.wide(this, 16));
        box.addView(Ui.button(this, Ui.Kind.PRIMARY, HostWording.PAIRED_DONE, new View.OnClickListener() {
            @Override public void onClick(View view) { done(); }
        }), Ui.wide(this, 24));
        content.addView(box, Ui.wide(this, 32));
    }

    private LinearLayout.LayoutParams centred() { return centredSized(0); }

    private LinearLayout.LayoutParams centredSized(int dp) {
        int size = dp == 0 ? ViewGroup.LayoutParams.WRAP_CONTENT : Ui.dp(this, dp);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(size, dp == 0 ? ViewGroup.LayoutParams.WRAP_CONTENT : size);
        params.gravity = Gravity.CENTER_HORIZONTAL;
        params.topMargin = Ui.dp(this, 12);
        return params;
    }

    /**
     * The largest side of a code: the whole of it must be on screen, so in landscape it is bound by the screen's height less what sits above
     * and below it: the page's padding, the row's and the code's margins, and the top bar or, in the first run, the taller step header (about
     * 150 dp). With 160 dp for both, the first run's code ran off the bottom of a 1080-pixel-high screen by about 100 pixels; until #162 the
     * landscape test only passed because finding the long code text below the QR had scrolled the page (23 November 2026).
     */
    private int qrSide() {
        int height = getResources().getDisplayMetrics().heightPixels;
        return landscape() ? Math.max(Ui.dp(this, 160), height - Ui.dp(this, firstRun ? 224 : 160)) : Ui.dp(this, 360);
    }

    private void done() {
        startActivity(new Intent(this, HostActivity.class).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP));
        finish();
    }

    // --- the offer ---------------------------------------------------------------------------------------------------------------------

    private void setNote(String text) {
        note = text;
        if (noteView != null) noteView.setText(text);
    }

    /** Starts the job server and the listener if they are not up, then opens an offer and shows its QR. Off the main thread. */
    private void openOffer() {
        if (offerPending || pairedName != null) return;
        offerPending = true;
        setUri(null);
        if (qr != null) qr.setText(null);
        final int gen = ++offerGeneration;
        setNote(Wording.LISTENER_STARTING);
        final Context app = getApplicationContext();
        worker.submit(new Runnable() { @Override public void run() {
            PhoneGateway.OfferInfo made = null;
            try {
                // ensureServer binds the job server after the startup sweep, and that starts the listener (PhoneGateway.ensureStarted).
                if (JobSessions.ensureServer(app) && PhoneGateway.awaitListener(10_000)) made = PhoneGateway.openOffer();
            } catch (Exception failed) {
                made = null;
            }
            final PhoneGateway.OfferInfo offer = made;
            main.post(new Runnable() { @Override public void run() {
                offerPending = false;
                if (!resumed || pairedName != null || isFinishing()) {
                    if (offer != null) PhoneGateway.closeOffer();
                    return; // the screen is paused, stopped or done: leave the offer closed
                }
                if (gen != offerGeneration) {
                    if (offer != null) PhoneGateway.closeOffer();
                    openOffer(); // another request came in while this one opened: start afresh
                    return;
                }
                if (offer == null || qr == null || !qr.setText(offer.uri)) {
                    offerExpires = 0;
                    setNote(Wording.CODE_FAILED);
                    return;
                }
                setOffer(offer);
                PairAdvert.start(app, offer.codePort);
                offerExpires = offer.expiresAtMillis;
                PairingStore store = PhoneGateway.store();
                pairingsAtOffer = store == null ? 0 : store.pairings();
                setNote("");
            } });
        } });
    }

    private void closeOffer() {
        offerGeneration++;
        offerExpires = 0;
        setUri(null);
        PairAdvert.stop();
        PhoneListener listener = PhoneGateway.listener();
        if (listener != null) listener.closeOffer();
        if (qr != null) qr.setText(null);
    }

    /** The listener said a pairing completed (or the store's count rose): the code is used up and gone, the screen says who paired. */
    private void showPaired(String phoneName) {
        if (pairedName != null || isFinishing()) return;
        pairedName = phoneName == null ? "" : phoneName;
        offerExpires = 0;
        setUri(null);
        PairAdvert.stop();
        render();
    }

    /** Once a second, in memory only: the code's life, and a pairing the callback may have missed. */
    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            if (pairedName == null) {
                PairingStore store = PhoneGateway.store();
                if (store != null && !offerPending && uri != null && store.pairings() > pairingsAtOffer) {
                    List<PairingStore.Phone> phones = store.phones();
                    String newest = "";
                    long at = -1;
                    for (PairingStore.Phone phone : phones) if (phone.pairedAtMillis >= at) { at = phone.pairedAtMillis; newest = phone.name; }
                    showPaired(newest);
                } else if (offerExpires > 0 && System.currentTimeMillis() >= offerExpires) {
                    offerExpires = 0;
                    setUri(null);
                    PairAdvert.stop();
                    if (qr != null) qr.setText(null);
                    setNote(Wording.CODE_EXPIRED);
                } else if (shortText != null && !offerPending && store != null && !store.shortCodeLive()) {
                    shortText = null; // five tries used: the typed code is dead, the QR is not
                    places = null;
                    PairAdvert.stop();
                    showCode();
                    setNote(Wording.CODE_USED_UP);
                }
            }
            main.postDelayed(this, TICK_MILLIS);
        }
    };
}
