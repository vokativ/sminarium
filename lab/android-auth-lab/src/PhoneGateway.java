package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.os.Build;
import android.provider.Settings;
import android.util.Log;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.List;
import java.util.function.BooleanSupplier;

/**
 * The app's owner of the phone listener (docs/PHONE_CLIENT.md section 2.1): builds it from the Keystore identity, the paired
 * list in the no-backup directory and the job server's port and token, and starts it. Started by JobSessions once the job
 * server is bound, so it runs whenever the job server does (Always on, or the lab's action=jobserver).
 *
 * If every port of the list is taken the listener is not running: this retries every 30 seconds, like the job server's start
 * loop, and the failure is readable through {@link #failure()} for the service status. It never takes the job server down.
 *
 * Keys and the paired list are outside backup (getNoBackupFilesDir, and the manifest turns backup off). If the listener's key
 * is missing while a paired list exists (a restore, or the key was lost), the list is wiped: every phone must pair again, and
 * none is silently trusted with a new key.
 */
final class PhoneGateway {
    /** Serializes listener bind against stop() so a retired starter can never bind after shutdown (lock order: BIND_LOCK -> PhoneGateway.class). */
    private static final Object BIND_LOCK = new Object();
    private static PhoneListener listener;
    private static PairingStore store;
    private static Thread startThread;
    private static long generation;
    private static boolean wantRunning;
    private static Context pendingApp;
    private static int pendingJobPort;
    private static File pendingJobRoot;
    private static volatile boolean starting;
    private static volatile String failure;
    private static volatile PhoneListener.Paired pairedWatcher;

    private PhoneGateway() {}

    /** The one screen that wants to know when a pairing completes (the Pair screen); null stops it. Called on a listener thread. */
    static void setPairedWatcher(PhoneListener.Paired watcher) { pairedWatcher = watcher; }

    /** The listener, or null if it is not running. */
    static synchronized PhoneListener listener() { return listener; }

    /** Waits up to {@code millis} for the listener to be running (it starts on its own thread after the job server binds); true if it is. */
    static boolean awaitListener(long millis) throws InterruptedException {
        long deadline = System.currentTimeMillis() + millis;
        while (listener() == null && System.currentTimeMillis() < deadline) Thread.sleep(50);
        return listener() != null;
    }

    /** The pairing store once the gateway has been started, else null. */
    static synchronized PairingStore store() { return store; }

    private static PairingStore sharedStore;

    /**
     * The one pairing store of this process, made on first use, whether the listener runs yet or not. The dashboard lists and unpairs through it before the listener
     * is published, and the listener's startup takes the same object, so a revocation made in between is never lost to a second copy (review of #131, P1).
     */
    static synchronized PairingStore pairingStore(Context app) throws IOException {
        if (sharedStore == null) sharedStore = new PairingStore(new File(app.getNoBackupFilesDir(), "pairing"));
        return sharedStore;
    }

    /** Why the listener is not running, or null. */
    static String failure() { return failure; }

    /** Starts the listener if it is not running; returns at once. A retry thread keeps trying while it cannot bind. */
    static synchronized void ensureStarted(final Context context, final int jobPort, final File jobRoot) {
        final Context app = context.getApplicationContext();
        wantRunning = true;
        pendingApp = app;
        pendingJobPort = jobPort;
        pendingJobRoot = jobRoot;
        if (listener != null || starting) return;
        final long myGen = ++generation;
        starting = true;
        Thread thread = new Thread(new Runnable() { @Override public void run() { startLoop(myGen, app, jobPort, jobRoot); } }, "phone-gateway");
        thread.setDaemon(true);
        startThread = thread;
        thread.start();
    }

    /** Stops the listener immediately and cancels any retry thread. Pairings stay on disk (HostWording.CHANGE_PURPOSE_ASK). */
    static void stop() {
        PhoneListener running;
        Thread starter;
        synchronized (BIND_LOCK) {
            synchronized (PhoneGateway.class) {
                generation++;
                wantRunning = false;
                pendingApp = null;
                pendingJobRoot = null;
                running = listener;
                starter = startThread;
                listener = null;
                store = null;
                failure = null;
            }
            if (running != null) running.stop();
        }
        if (starter != null) starter.interrupt();
    }

    private static volatile Context appContext;

    private static void startLoop(long myGen, Context app, int jobPort, File jobRoot) {
        appContext = app;
        try {
            while (true) {
                synchronized (PhoneGateway.class) {
                    if (myGen != generation || !wantRunning) return;
                }
                try {
                    boolean keyExisted = AndroidIdentity.exists(AndroidIdentity.LISTENER_ALIAS);
                    File pairingDir = new File(app.getNoBackupFilesDir(), "pairing");
                    PairingStore created;
                    synchronized (PhoneGateway.class) { // one step: no dashboard read can reload the old list between its removal and the new store
                        if (myGen != generation || !wantRunning) return;
                        if (!keyExisted && new File(pairingDir, "devices.json").exists()) {
                            // A paired list without its key: a restore or a lost key. Nobody is trusted with a key that is not theirs.
                            // Review F6: if the old list cannot be removed it would still authorize phones for a key that is not theirs, so
                            // the start fails (closed) and the retry loop reports it.
                            File stale = new File(pairingDir, "devices.json");
                            sharedStore = null; // a copy the dashboard loaded from the old list must not outlive it
                            if (!stale.delete() && stale.exists()) throw new IOException("cannot remove the old pairing list");
                        }
                        created = pairingStore(app); // the same object the dashboard unpairs through before the listener runs
                    }
                    Identity identity = AndroidIdentity.forAlias(AndroidIdentity.LISTENER_ALIAS);
                    PhoneListener made = new PhoneListener(identity, created, upstream(jobPort, new File(jobRoot, "token")));
                    made.setLog(new PhoneListener.Log() { @Override public void line(String text) { Log.i("PhoneAgent", text); } }); // one line per phone connection
                    made.setOnPaired(new PhoneListener.Paired() {
                        @Override public void paired(String phoneName, long offer) {
                            PhoneListener.Paired watcher = pairedWatcher;
                            if (watcher != null) watcher.paired(phoneName, offer);
                        }
                    });
                    made.setVmUpstream(vmUpstream(enrollment(app)));
                    final LinuxCapability capability = LinuxMode.capability(app);
                    made.setLinuxSupported(new BooleanSupplier() {
                        @Override public boolean getAsBoolean() { return capability.state() == LinuxCapability.State.SUPPORTED; }
                    });
                    synchronized (BIND_LOCK) {
                        synchronized (PhoneGateway.class) {
                            if (myGen != generation || !wantRunning) return;
                        }
                        made.start();
                        synchronized (PhoneGateway.class) {
                            listener = made;
                            store = created;
                            failure = null;
                        }
                    }
                    capability.state(); // read the device's facts now, on this thread, so the first phone to ask is not the one that waits
                    return;
                } catch (IOException error) {
                    synchronized (PhoneGateway.class) {
                        if (myGen == generation && wantRunning) failure = String.valueOf(error.getMessage());
                    }
                } catch (RuntimeException error) {
                    synchronized (PhoneGateway.class) {
                        if (myGen == generation && wantRunning) failure = String.valueOf(error);
                    }
                }
                synchronized (PhoneGateway.class) {
                    if (myGen != generation || !wantRunning) return;
                }
                Thread.sleep(30_000);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } finally {
            synchronized (PhoneGateway.class) {
                starting = false;
                if (startThread == Thread.currentThread()) startThread = null;
                if (wantRunning && listener == null && pendingApp != null && pendingJobRoot != null) {
                    final long nextGen = ++generation;
                    final Context nextApp = pendingApp;
                    final int nextPort = pendingJobPort;
                    final File nextRoot = pendingJobRoot;
                    starting = true;
                    Thread next = new Thread(new Runnable() { @Override public void run() { startLoop(nextGen, nextApp, nextPort, nextRoot); } }, "phone-gateway");
                    next.setDaemon(true);
                    startThread = next;
                    next.start();
                }
            }
        }
    }

    /** What the listener needs: the job server's port, its token read afresh each time, the device's name and addresses. */
    private static PhoneListener.Upstream upstream(final int jobPort, final File tokenFile) {
        return new PhoneListener.Upstream() {
            @Override public int port() { return jobPort; }

            @Override public String token() {
                try {
                    if (tokenFile.length() > 4096) return null;
                    String token = new String(Files.readAllBytes(tokenFile.toPath()), StandardCharsets.UTF_8).trim();
                    return token.isEmpty() ? null : token;
                } catch (IOException unreadable) {
                    return null;
                }
            }

            @Override public String deviceName() { return homeDeviceName(appContext); }

            @Override public List<String> addresses() { return Addresses.local(); }

            @Override public String tailscale() {
                TailscaleState own = AndroidNetwork.tailscale(appContext); // "on" only on Tailscale's own resolver or *.ts.net domain (another VPN in the range is not Tailscale); a VPN that might be Tailscale (DNS turned off) is not said at all
                if (own.presence == TailscaleState.Presence.CONNECTED) return own.certain ? "on" : null;
                return own.presence == TailscaleState.Presence.NOT_INSTALLED ? "not_installed" : "off";
            }
        };
    }

    /**
     * What the home device is called, the one answer for the pairing offer, the info reply and the device's own first-run screens:
     * Android's own device name, else the model, else blank (Wording.spare() then says "your spare phone or tablet"). {@code context} may be null.
     */
    static String homeDeviceName(Context context) {
        String named = null;
        if (context != null) {
            try { named = Settings.Global.getString(context.getContentResolver(), Settings.Global.DEVICE_NAME); } catch (RuntimeException unreadable) { named = null; }
        }
        if (named != null && !named.trim().isEmpty()) return named.trim();
        return Build.MODEL == null ? "" : Build.MODEL.trim();
    }

    /** The Linux-mode token store of this app: files/linuxmode/agentd-token, agentd on its published port. */
    static AgentdEnrollment enrollment(Context context) {
        return new AgentdEnrollment(new File(context.getFilesDir(), "linuxmode"), AgentdEnrollment.PORT);
    }

    /** The listener's second backend: agentd's port and the enrolled token, read from the file on each request. */
    private static PhoneListener.VmUpstream vmUpstream(final AgentdEnrollment enrollment) {
        return new PhoneListener.VmUpstream() {
            @Override public int port() { return AgentdEnrollment.PORT; }

            @Override public String token() { return enrollment.token(); }
        };
    }

    /**
     * The lab's action=enroll (docs/ACP.md section 12; the real screen is milestone 3): {@code enroll} with a code, {@code status} or
     * {@code forget}. The answer is one JSON line for the view, logcat and files/linuxmode/enroll-status.json. It holds the outcome
     * and, after a success, the token's id (a name for {@code agentd-enroll --revoke}); never the code or the token.
     */
    static String enrollCommand(Context context, String what, String code, String deviceName) {
        org.json.JSONObject out = new org.json.JSONObject();
        AgentdEnrollment enrollment = enrollment(context);
        try {
            if ("forget".equals(what)) {
                enrollment.forget();
                out.put("forgotten", true);
            } else if ("enroll".equals(what)) {
                try {
                    out.put("id", enrollment.enroll(code, deviceName == null || deviceName.isEmpty() ? (Build.MODEL == null ? "Android app" : Build.MODEL) : deviceName));
                    out.put("result", "enrolled");
                } catch (AgentdEnrollment.EnrollmentException failed) {
                    out.put("result", "failed").put("reason", failed.reason.name().toLowerCase(java.util.Locale.ROOT)).put("error", failed.getMessage());
                }
            }
            out.put("enrolled", enrollment.enrolled());
            File dir = new File(context.getFilesDir(), "linuxmode");
            if (dir.isDirectory() || dir.mkdirs()) {
                Files.write(new File(dir, "enroll-status.json").toPath(), (out + "\n").getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception error) {
            try { out.put("error", String.valueOf(error)); } catch (org.json.JSONException ignored) { }
        }
        return out.toString();
    }

    /**
     * A pairing offer for the Pair screen: the URI for the QR (a secret for five minutes), when it stops working, the QR's port, the short code as
     * shown ({@code 482 913}), the short code's own port (the one advertised) and the places to type if the phone cannot find the device by
     * itself: every address of this device with that port, Wi-Fi first, then Tailscale (review of #162: a phone away from home needs the
     * Tailscale one).
     */
    static final class OfferInfo {
        final String uri, shortCode;
        final List<String> places;
        final long expiresAtMillis, generation; // generation: which offer (PairingStore.Offer.generation), to match a completion to it
        final int pairingPort, codePort;

        OfferInfo(String uri, long expiresAtMillis, long generation, int pairingPort, String shortCode, int codePort, List<String> places) {
            this.uri = uri; this.expiresAtMillis = expiresAtMillis; this.generation = generation; this.pairingPort = pairingPort; this.shortCode = shortCode;
            this.codePort = codePort; this.places = places;
        }
    }

    /** Opens an offer on the running listener (the device screen's QR); IOException if the listener is not running. Replaces any open offer. */
    static OfferInfo openOffer() throws IOException {
        PhoneListener running = listener();
        if (running == null) throw new IOException("the listener is not running");
        PhoneListener.Pairing pairing = running.openOffer();
        List<String> addresses = Addresses.local();
        PhoneLink.Offer offer = new PhoneLink.Offer(addresses.isEmpty() ? java.util.Arrays.asList("127.0.0.1") : addresses,
            running.port(), pairing.port, AndroidIdentity.forAlias(AndroidIdentity.LISTENER_ALIAS).pin(), pairing.offer.code, upstream(0, new File("/")).deviceName());
        List<String> places = new java.util.ArrayList<>();
        for (Addresses.Kind kind : new Addresses.Kind[] {Addresses.Kind.LAN, Addresses.Kind.TAILSCALE, Addresses.Kind.OTHER}) {
            for (String address : addresses) if (Addresses.kind(address) == kind) places.add(address + ":" + pairing.codePort);
        }
        if (places.isEmpty()) places.add("127.0.0.1:" + pairing.codePort);
        return new OfferInfo(offer.uri(), pairing.offer.expiresAtMillis, pairing.offer.generation, pairing.port, ShortCode.display(pairing.offer.shortCode), pairing.codePort, places);
    }

    /** Closes the current pairing offer and socket if open. */
    static synchronized void closeOffer() {
        PhoneListener running = listener();
        if (running != null) running.closeOffer();
    }

    /**
     * The lab's action=phonelink (status, offer, list, unpair, reset): returns a JSON answer for the view and logcat. It never
     * holds the QR text or a code: {@code offer} writes the URI (a secret for five minutes) to files/phonelink/offer.txt and the short code as shown with its
     * port to files/phonelink/code.txt, which only this app and adb run-as can read, and answers with where it put the URI.
     */
    static String command(Context context, String what, String argument) {
        org.json.JSONObject out = new org.json.JSONObject();
        try {
            PhoneListener running = listener();
            out.put("listener_port", running == null ? 0 : running.port());
            out.put("failure", failure() == null ? org.json.JSONObject.NULL : failure());
            out.put("vm_enrolled", enrollment(context).enrolled()); // whether a token for agentd is on file (docs/ACP.md section 12); never the token
            if ("offer".equals(what) || "list".equals(what) || "unpair".equals(what) || "reset".equals(what)) {
                if (running == null) { out.put("error", "the listener is not running"); return out.toString(); }
            }
            if ("offer".equals(what)) {
                OfferInfo opened = openOffer();
                File dir = new File(context.getFilesDir(), "phonelink");
                if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Cannot create " + dir);
                Files.write(new File(dir, "offer.txt").toPath(), opened.uri.getBytes(StandardCharsets.UTF_8));
                Files.write(new File(dir, "code.txt").toPath(), (opened.shortCode + " " + opened.codePort).getBytes(StandardCharsets.UTF_8)); // the short code as shown and its port, for the emulator test that types it
                out.put("offer_file", "files/phonelink/offer.txt");
                out.put("expires_at", opened.expiresAtMillis);
                out.put("pairing_port", opened.pairingPort);
            } else if ("unpair".equals(what)) {
                out.put("unpaired", running.unpair(argument == null ? "" : argument));
            } else if ("reset".equals(what)) {
                running.resetPairing();
                out.put("reset", true);
            }
            if (store() != null) {
                org.json.JSONArray phones = new org.json.JSONArray();
                for (PairingStore.Phone phone : store().phones()) {
                    org.json.JSONObject entry = new org.json.JSONObject();
                    entry.put("id", phone.id); entry.put("name", phone.name); entry.put("paired_at", phone.pairedAtMillis);
                    entry.put("last_contact", phone.lastContactMillis);
                    phones.put(entry);
                }
                out.put("phones", phones);
            }
            // Only a prefix: the command's answer goes to logcat, and the whole pin is the device's stable identity (review F8).
            out.put("device_pin", AndroidIdentity.exists(AndroidIdentity.LISTENER_ALIAS) ? AndroidIdentity.forAlias(AndroidIdentity.LISTENER_ALIAS).pin().substring(0, 8) + "..." : org.json.JSONObject.NULL);
        } catch (Exception error) {
            try { out.put("error", String.valueOf(error)); } catch (org.json.JSONException ignored) { }
        }
        return out.toString();
    }
}
