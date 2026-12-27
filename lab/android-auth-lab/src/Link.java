package com.vokativ.phoneagent.authlab;

import android.content.Context;

import java.io.File;
import java.io.IOException;
import java.io.OutputStream;

/**
 * What the phone's screens need from the connection to the agent device (docs/PHONE_CLIENT.md section 7.1: "P3 codes against an
 * interface Link ... with a fake in its tests"). {@link App} wraps the real {@link PhoneLink}; {@link ScriptedLink} is the fake that the
 * emulator test (phone_client_test.py) switches on with an intent extra. The screens make no HTTP call and parse no TLS of their own.
 */
interface Link {
    /** The stored pairing, or null while this phone is not paired. */
    PhoneLink.Pairing paired();

    /** Pairs with the device in the offer URI (the text of a QR) and stores the pairing. IOException with a plain reason on any failure. */
    PhoneLink.Pairing pair(String offerUri, String phoneName) throws IOException;

    /**
     * Pairs with the device that shows the typed short code ({@link PhoneLink#pairWithCode}); {@code targets} are the places to look; {@code cancel}
     * stops it until its finish is sent (the scan screen uses it when it is left). IOException with a plain reason on any failure.
     */
    PhoneLink.Pairing pairWithCode(String typedCode, java.util.List<PhoneLink.Target> targets, String phoneName, PhoneLink.Cancel cancel) throws IOException;

    /** Forgets the pairing on this phone only (the "Pair" button of the UNPAIRED state). */
    void forget() throws IOException;

    /** One JSON request through the listener; see {@link PhoneLink#call}. */
    PhoneLink.Reply call(String method, String path, byte[] body) throws IOException;

    /** The same, with an Idempotency-Key header (docs/JOB_API.md): a retry of POST /v1/jobs sends the same key and the same body. */
    PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException;

    /**
     * A GET whose 200 body (a job's /files tar stream) is written to {@code sink} as it arrives, never held whole; returns the HTTP status.
     * The sink gets bytes only for a 200. IOException (a {@link PhoneLink.DownloadException} if the sink or the size limit failed it).
     */
    int download(String path, OutputStream sink) throws IOException;

    PhoneLink.Connection connection();

    /** When the device last answered this pairing, epoch millis (0: never); see {@link PhoneLink#lastAnsweredMillis}. */
    long lastAnsweredMillis();

    /** A pairing restored from disk and not yet answered is asked once whether the device still knows this phone ({@link PhoneLink#revalidate}); blocks: not on the main thread. */
    PhoneLink.Revalidation revalidate();

    /** The one observer of connection changes (called on a background thread), or null. Replaces the previous one. */
    void setObserver(PhoneLink.Listener observer);

    /** A round of connecting now: the "Try now" button. */
    void reconnectNow();

    /** Starts and stops the reconnect loop; it runs only while a screen that needs the device is visible (section 3A.1). */
    void start();

    void stop();

    /** True if opening a sign-in link should really leave the app (false for the scripted fake, so a test stays on screen). */
    boolean opensBrowser();

    /** True if the device's address list holds a Tailscale address (100.64.0.0/10): the away test needs one. */
    boolean hasTailscaleAddress();

    /** True when the device's last answer said its own Tailscale was off or not installed (see {@link PhoneLink#hostTailscaleOff}); false for an older device that does not say. */
    boolean hostTailscaleOff();

    /**
     * Asks the device for its addresses over any route that works now and records its Tailscale ones, changing nothing else (see
     * {@link PhoneLink#learnTailscaleAddresses}). NotPairedException if the device refused this phone; IOException if none answered.
     */
    void learnTailscaleAddresses() throws IOException;

    /** The at-home test: one fresh authenticated request to the device's Tailscale address only; returns the address. See {@link PhoneLink#reachViaTailscale}. */
    String reachViaTailscale() throws IOException;

    /** The phone's network as far as the app can see it (Wi-Fi, mobile data, its own addresses): the away test and the failure wording read it. */
    AwaySetup.Network network();

    /** The app's one link: the real one, or a scripted one for the test run. */
    final class App {
        private static Link link;

        private App() { }

        /** The real link on the first call (the Keystore key "pba-phone" is made then), or the scripted one while {@link #script} is in force. */
        static synchronized Link get(Context context) throws IOException {
            if (link == null) {
                File directory = new File(context.getApplicationContext().getNoBackupFilesDir(), "phonelink");
                PhoneLink phone = new PhoneLink(AndroidIdentity.forAlias(AndroidIdentity.PHONE_ALIAS), directory);
                final Context app = context.getApplicationContext();
                phone.setRevocationHook(new Runnable() { @Override public void run() { AcpOutputsProvider.purgeBackend(app, null); } }); // a refused pairing: no copy of the agent's files stays (also found revoked on disk after a restart)
                link = new Real(phone, new AndroidNetwork(app));
            }
            return link;
        }

        /** Puts a scripted link in place of the real one (lab test only: intent extra link=scripted). */
        static synchronized void script(Link scripted) { link = scripted; }

        /** Drops a scripted link, if one is in place; the real link is made on the next {@link #get}. A real link stays as it is. */
        static synchronized void useReal() { if (link instanceof ScriptedLink) link = null; }

        /**
         * Lab only (PhoneActivity's {@code away} extra on a real link, an emulator run of phone_client_test.py): the real link keeps its real connection attempts but judges "where is
         * this phone" by a scripted network ({@link ScriptedLink#networkOf}); null puts Android's own back. Nothing else calls it.
         */
        static synchronized void labNetwork(AwaySetup.Network scripted) { if (link instanceof Real) ((Real) link).lab = scripted; }
    }

    /** The real link over {@link PhoneLink}, with one observer slot because PhoneLink cannot remove a listener. */
    final class Real implements Link {
        private final PhoneLink phone;
        private final AwaySetup.Network network;
        private volatile AwaySetup.Network lab; // a scripted network of a lab run, else null
        private volatile PhoneLink.Listener observer;

        Real(PhoneLink phone, AwaySetup.Network network) {
            this.phone = phone;
            this.network = network;
            phone.addListener(new PhoneLink.Listener() {
                @Override public void onConnection(PhoneLink.Connection connection) {
                    PhoneLink.Listener current = observer;
                    if (current != null) current.onConnection(connection);
                }
            });
        }

        @Override public PhoneLink.Pairing paired() { return phone.paired(); }

        @Override public PhoneLink.Pairing pair(String offerUri, String phoneName) throws IOException {
            return phone.pair(PhoneLink.Offer.parse(offerUri), phoneName);
        }

        @Override public PhoneLink.Pairing pairWithCode(String typedCode, java.util.List<PhoneLink.Target> targets, String phoneName, PhoneLink.Cancel cancel) throws IOException {
            return phone.pairWithCode(typedCode, targets, phoneName, cancel);
        }

        @Override public void forget() throws IOException { phone.forget(); }

        @Override public PhoneLink.Reply call(String method, String path, byte[] body) throws IOException {
            return phone.call(method, path, body, null);
        }

        @Override public PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
            return phone.call(method, path, body, idempotencyKey);
        }

        @Override public int download(String path, OutputStream sink) throws IOException { return phone.download(path, sink); }

        @Override public PhoneLink.Connection connection() { return phone.connection(); }

        @Override public long lastAnsweredMillis() { return phone.lastAnsweredMillis(); }

        @Override public PhoneLink.Revalidation revalidate() { return phone.revalidate(); }

        @Override public void setObserver(PhoneLink.Listener value) { observer = value; }

        @Override public void reconnectNow() { phone.reconnectNow(); }

        @Override public void start() { phone.startLoop(); }

        @Override public void stop() { phone.stopLoop(); }

        @Override public boolean opensBrowser() { return true; }

        @Override public boolean hasTailscaleAddress() { return !phone.tailscaleAddresses().isEmpty(); }

        @Override public boolean hostTailscaleOff() { return phone.hostTailscaleOff(); }

        @Override public void learnTailscaleAddresses() throws IOException { phone.learnTailscaleAddresses(); }

        @Override public String reachViaTailscale() throws IOException { return phone.reachViaTailscale(); }

        @Override public AwaySetup.Network network() { AwaySetup.Network scripted = lab; return scripted != null ? scripted : network; }
    }
}
