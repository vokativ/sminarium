package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Random;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocket;

/**
 * The daily phone's side of the link (docs/PHONE_CLIENT.md sections 3 and 3A): pairs with a device from the QR, keeps a
 * pairing record, and calls the device's listener. Plain Java with an injected {@link Identity}, so the workstation tests run
 * it; the app wires Android's network callback to {@link #reconnectNow}.
 *
 * Every call is a fresh TLS connection, so there is no session to expire. A round tries the device's stored addresses (the
 * last good one first, then the others, each starting 250 ms after the one before without waiting for it), and for each
 * address the last good port and then the four listed ones. A handshake counts only if the device's key matches the pin; the
 * key is the identity and the port only a place to look. After a success the address list is replaced with the device's own
 * view (GET /gw/v1/info). A 403 from the device is final (UNPAIRED); anything else keeps the loop going with a backoff of
 * 1, 2, 4, 8, 15 then 30 seconds, about 20 % jitter, never giving up while the loop runs.
 */
final class PhoneLink {
    static final int STAGGER_MILLIS = 250, CONNECT_MILLIS = 3000, FOLLOW_MILLIS = 1000, READ_MILLIS = 30_000, MAX_REPLY = 1 << 20, MAX_REQUEST = 8 << 20;
    /** An import or a fork may stay quiet this long (the device's listener allows them PhoneListener.LOAD_SECONDS); every other call {@link #READ_MILLIS}. */
    static final int LOAD_READ_MILLIS = 180_000;
    private static final java.util.regex.Pattern LOAD_PATH = java.util.regex.Pattern.compile("(/vm)?/v1/acp/sessions/(import|[0-9a-f]{16}/fork)(\\?.*)?|/v1/accounts/[a-z0-9-]{1,32}/logout");

    /** The read limit of a request: {@link #LOAD_READ_MILLIS} for POST .../sessions/import and POST .../sessions/&lt;id&gt;/fork, else {@link #READ_MILLIS}. */
    static int readMillis(String method, String path) {
        return "POST".equals(method) && LOAD_PATH.matcher(path).matches() ? LOAD_READ_MILLIS : READ_MILLIS;
    }

    /** The most a download ({@link #download}) may hold: a job's files come from a directory an agent controls. */
    static final long MAX_DOWNLOAD = 512L << 20;
    static final long[] BACKOFF_SECONDS = {1, 2, 4, 8, 15, 30};

    enum State { NOT_PAIRED, CONNECTED, RECONNECTING, UNPAIRED }

    /** The state with when it began and how many attempts failed in a row. */
    static final class Connection {
        final State state;
        final long sinceMillis;
        final int attempt;

        Connection(State state, long sinceMillis, int attempt) { this.state = state; this.sinceMillis = sinceMillis; this.attempt = attempt; }
    }

    interface Listener { void onConnection(Connection connection); }

    /** A reply from the device: the status line's code and the body (at most 1 MiB). */
    static final class Reply {
        final int status;
        final byte[] body;

        Reply(int status, byte[] body) { this.status = status; this.body = body; }

        String text() { return new String(body, StandardCharsets.UTF_8); }
    }

    /** The device answered 403: this phone is not paired (any more), or the file's key is gone. Terminal. */
    static final class NotPairedException extends IOException {
        private static final long serialVersionUID = 1L;
        NotPairedException(String message) { super(message); }
    }

    /** Nothing came back from one address and port within {@link #CONNECT_MILLIS}: no connection and no refusal, as from a device that is off the network. */
    static final class SilentException extends IOException {
        private static final long serialVersionUID = 1L;
        SilentException(String address, int port) { super("no answer from " + address + ":" + port); }
    }

    /** No address of the device took a connection that passed the key check: every one was silent, refused it or showed another key. */
    static final class UnreachableException extends IOException {
        private static final long serialVersionUID = 1L;
        UnreachableException() { super("could not reach the device"); }
    }

    /** The request went out on a connection whose key matched and then no whole reply came back: it may have arrived and been acted on. */
    static final class AnswerLostException extends IOException {
        private static final long serialVersionUID = 1L;
        AnswerLostException(IOException cause) { super(cause.getMessage(), cause); }
    }

    /**
     * A download failed on the phone's own side (the place it was to be written refused a byte) or the files were over {@link #MAX_DOWNLOAD}.
     * The device did nothing wrong, so the connection state is left as it was.
     */
    static final class DownloadException extends IOException {
        private static final long serialVersionUID = 1L;
        final boolean tooLarge;
        /** The sink declined the body after reading its declared length ({@link Lengthed}): nothing was written, the connection is closed. */
        final boolean declined;
        DownloadException(String message, Throwable cause, boolean tooLarge) { this(message, cause, tooLarge, false); }
        DownloadException(String message, Throwable cause, boolean tooLarge, boolean declined) { super(message, cause); this.tooLarge = tooLarge; this.declined = declined; }
    }

    /**
     * A download sink that wants the body's declared size before its first byte: {@code declared} gets the reply's Content-Length (-1 when it declares none) once the status is 200,
     * and returns false to decline the body. The download then ends with a {@link DownloadException} whose {@code declined} is true, the connection is closed and nothing was written.
     */
    interface Lengthed { boolean declared(long length); }

    /**
     * A download sink the user can cancel: {@code attach} gets the connection while the exchange runs (null when it ends) so a cancel can close it, which unblocks a read that is waiting
     * for a stalled device; {@code aborted} says the user did. An exchange that ends because of it is a {@link DownloadException} with {@code declined} true, not an outage.
     */
    interface Abortable {
        void attach(java.io.Closeable connection);
        boolean aborted();
    }

    /** Where the pairing record is kept and the clock, replaceable in tests. */
    interface Clock {
        long now();
        void sleep(long millis) throws InterruptedException;
    }

    static final Clock SYSTEM = new Clock() {
        @Override public long now() { return System.currentTimeMillis(); }
        @Override public void sleep(long millis) throws InterruptedException { Thread.sleep(millis); }
    };

    /** The stored pairing: the device, its pin and the addresses to try. */
    static final class Pairing {
        final String deviceName, devicePin;
        final List<String> addresses;
        final int lastPort;
        final String lastGoodAddress;
        /** The device refused this phone for good (a 403): kept on disk, so a restart does not take it for a pairing that still works. */
        final boolean revoked;
        /** Which pairing this is: every pairing made or loaded gets a new number, and an outcome (a refusal, a success, a learned address) belongs to the pairing that issued the request. */
        final long generation;
        /**
         * Read from the record of an earlier process and not yet answered by the device since: the record may be one whose refusal could not be written (neither the mark nor the deletion
         * went through), so such a pairing is not live (livePin) until a request of it succeeds (succeeded).
         */
        final boolean restored;

        Pairing(String deviceName, String devicePin, List<String> addresses, int lastPort, String lastGoodAddress) { this(deviceName, devicePin, addresses, lastPort, lastGoodAddress, false, 0); }

        Pairing(String deviceName, String devicePin, List<String> addresses, int lastPort, String lastGoodAddress, boolean revoked, long generation) {
            this(deviceName, devicePin, addresses, lastPort, lastGoodAddress, revoked, generation, false);
        }

        Pairing(String deviceName, String devicePin, List<String> addresses, int lastPort, String lastGoodAddress, boolean revoked, long generation, boolean restored) {
            this.deviceName = deviceName; this.devicePin = devicePin; this.addresses = addresses;
            this.lastPort = lastPort; this.lastGoodAddress = lastGoodAddress; this.revoked = revoked; this.generation = generation; this.restored = restored;
        }

        Pairing asRevoked() { return new Pairing(deviceName, devicePin, addresses, lastPort, lastGoodAddress, true, generation, restored); }

        /** The same pairing after the device answered one of its requests: no longer restored (live). */
        Pairing asAnswered() { return new Pairing(deviceName, devicePin, addresses, lastPort, lastGoodAddress, revoked, generation, false); }

        /** The same pairing with other addresses, port or name (its generation, its revoked mark and its restored mark stay). */
        Pairing with(String name, List<String> addressList, int port, String goodAddress) { return new Pairing(name, devicePin, addressList, port, goodAddress, revoked, generation, restored); }
    }

    private final Identity identity;
    /**
     * Held for the part of a pairing that can commit (critical round of #162 and its fix check): the QR's one request and its store, a typed
     * code's finish and its store. The app has one link, so of two pairings (a second scan screen after a rotation, or Back and in again) the
     * later commit waits for the earlier one and is the one kept; a late answer can never overwrite a newer pairing. A typed code's earlier
     * steps hold no lock and stop on {@link Cancel}, so a screen the user left never holds up a later pairing. Not the link's own monitor:
     * calls and the reconnect loop are not held up.
     */
    private final Object pairingLock = new Object();
    private final File recordFile;
    private final Clock clock;
    private final Random random;
    private final int[] ports;
    private final List<Listener> listeners = new ArrayList<>();
    private Pairing pairing;
    private long generations; // guarded by this: the last pairing number given
    private volatile Runnable onRevoked;
    private Connection connection;
    private int loopGeneration, runningGeneration; // guarded by this: the last generation made, and the one that may run (0: none)
    private Thread loop;
    private int wakeRequestedFor; // guarded by this: the loop generation a reconnectNow is addressed to (0: none)
    private long answeredAt; // guarded by this: when the device last answered this pairing, epoch millis, 0 = never; kept in the record so a restart still knows it

    PhoneLink(Identity identity, File directory, Clock clock, Random random, int[] ports) throws IOException {
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Cannot create " + directory);
        this.identity = identity;
        this.recordFile = new File(directory, "pairing.json");
        this.clock = clock;
        this.random = random;
        this.ports = ports.clone();
        this.pairing = load();
        this.connection = new Connection(pairing == null ? State.NOT_PAIRED : pairing.revoked ? State.UNPAIRED : State.RECONNECTING, clock.now(), 0);
    }

    PhoneLink(Identity identity, File directory, Clock clock, Random random) throws IOException { this(identity, directory, clock, random, Wire.PORTS); }

    PhoneLink(Identity identity, File directory) throws IOException { this(identity, directory, SYSTEM, new Random()); }

    // --- pairing -----------------------------------------------------------------------------------------------

    /**
     * What a QR holds (PHONE_CLIENT.md section 3): {@code pba://pair/1?h=<addresses>&p=<port>&q=<pairing port>&s=<pin>&k=<code>&n=<name>}.
     */
    static final class Offer {
        final List<String> addresses;
        final int port, pairingPort;
        final String pin, code, name;

        Offer(List<String> addresses, int port, int pairingPort, String pin, String code, String name) {
            this.addresses = addresses; this.port = port; this.pairingPort = pairingPort; this.pin = pin; this.code = code; this.name = name;
        }

        /** The URI the device shows as a QR and as text. Under 200 characters for ordinary use. */
        String uri() {
            StringBuilder hosts = new StringBuilder();
            for (String address : addresses) { if (hosts.length() > 0) hosts.append(','); hosts.append(address); }
            return "pba://pair/1?h=" + hosts + "&p=" + port + "&q=" + pairingPort + "&s=" + pin + "&k=" + code + "&n=" + encode(name);
        }

        /** Parses a QR's text; IOException with a plain reason if it is not one of ours. */
        static Offer parse(String uri) throws IOException {
            if (uri == null || !uri.startsWith("pba://pair/1?") || uri.length() > 1024) throw new IOException("this is not a pairing code for this app");
            Map<String, String> values = new LinkedHashMap<>();
            for (String pair : uri.substring("pba://pair/1?".length()).split("&")) {
                int eq = pair.indexOf('=');
                if (eq <= 0) throw new IOException("the pairing code is damaged");
                values.put(pair.substring(0, eq), decode(pair.substring(eq + 1)));
            }
            String hosts = values.get("h"), pin = values.get("s"), code = values.get("k"), name = values.get("n");
            if (hosts == null || hosts.isEmpty() || !Tls.validPin(pin) || code == null || !code.matches("[A-Za-z0-9_-]{16,64}"))
                throw new IOException("the pairing code is damaged");
            List<String> addresses = new ArrayList<>();
            for (String host : hosts.split(",")) {
                if (!Addresses.wellFormed(host)) throw new IOException("the pairing code is damaged");
                addresses.add(host);
            }
            if (addresses.isEmpty()) throw new IOException("the pairing code is damaged"); // "h=," splits to nothing
            int port, pairingPort;
            try { port = Integer.parseInt(values.get("p")); pairingPort = Integer.parseInt(values.get("q")); }
            catch (RuntimeException bad) { throw new IOException("the pairing code is damaged"); }
            if (port < 1 || port > 65535 || pairingPort < 1 || pairingPort > 65535) throw new IOException("the pairing code is damaged");
            return new Offer(addresses, port, pairingPort, pin, code, name == null ? "" : name);
        }
    }

    /**
     * Pairs with the device in the offer: connects to its pairing port on every address (staggered, the first handshake whose
     * key matches the pin wins), sends the code and this phone's name, and stores the record. The phone's key is made first
     * if it does not exist. IOException with a plain reason on any failure; nothing is stored then.
     */
    Pairing pair(Offer offer, String phoneName) throws IOException {
        synchronized (pairingLock) {
            // Network I/O runs outside the link's monitor so a slow pairing reply never blocks the UI thread (review P1).
            Reply reply = attempt(offer.addresses, new int[] {offer.pairingPort}, offer.pin,
                "POST", Wire.PAIR_PATH, ("{\"code\":" + quote(offer.code) + ",\"name\":" + quote(phoneName) + "}").getBytes(StandardCharsets.UTF_8), null, null).reply;
            if (reply.status == 401) throw new IOException("the code was wrong or has expired: get a new one on your spare phone or tablet");
            return store(reply, offer.addresses, offer.port, offer.name, offer.pin);
        }
    }

    /** Where a short-code pairing may find the device: an address and the pairing port. Hints only, never trusted (section 3.1). */
    static final class Target {
        final String address;
        final int port;

        Target(String address, int port) { this.address = address; this.port = port; }

        private static final java.util.regex.Pattern TYPED = java.util.regex.Pattern.compile("([0-9.]+):([0-9]{1,5})");

        /** What a person typed as the device's address, {@code 192.168.1.20:41234}: the place, or null if it is not an IPv4 address and a port in 1 to 65535. */
        static Target parse(String typed) {
            java.util.regex.Matcher parts = TYPED.matcher(typed == null ? "" : typed.trim());
            if (!parts.matches() || !Addresses.wellFormed(parts.group(1))) return null;
            int port = Integer.parseInt(parts.group(2));
            return port < 1 || port > 65535 ? null : new Target(parts.group(1), port);
        }
    }

    /** The most places one typed code is tried at: each run with a device that is not the right one still gives it one guess (section 3.1). */
    static final int MAX_TARGETS = 4;

    /**
     * One typed pairing's token (critical fix checks of #162): the scan screen cancels it when it is left. Until the finish is sent, a
     * cancel closes the step's open socket at once and nothing more is sent. The finish takes the token at the moment of sending
     * ({@link #startFinish}), atomically with any cancel: either the cancel came first and nothing is sent, or the send came first and the
     * run goes to its end (store, or reconcile a lost answer), because the device may have acted on it. Never both.
     */
    static final class Cancel {
        private static final int OPEN = 0, CANCELLED = 1, FINISHING = 2;
        private int state = OPEN;
        private boolean requested; // the screen was left, whenever that was: no later step and no other place is tried (review of #162)
        private Socket open;
        /** Tests only: run on the pairing thread after the finish socket is open and just before the send-time gate. */
        volatile Runnable beforeFinishGate;
        /** Tests only: run on the pairing thread just after the send-time gate was taken, before the finish is written. */
        volatile Runnable afterFinishGate;

        synchronized void cancel() {
            requested = true;
            if (state == FINISHING) return; // the finish is out: this run ends by itself, and nothing starts after it
            state = CANCELLED;
            closeQuietly(open);
        }

        /** True once the screen was left, even during a finish: the run that is under way ends, and no other place is tried after it. */
        synchronized boolean cancelled() { return requested; }

        /** Registers the socket of the step under way; closes it and throws if the pairing was already cancelled. */
        synchronized void watch(Socket socket) throws IOException {
            if (requested) { closeQuietly(socket); throw new CancelledException(); }
            open = socket;
        }

        synchronized void done() { open = null; }

        /** The send-time gate: true, and from now on a cancel leaves this run alone; or false if it was cancelled, and nothing may be sent. */
        synchronized boolean startFinish() {
            if (requested) return false;
            state = FINISHING;
            open = null;
            return true;
        }

        /** A place's run ended without a pairing and the next place is tried: its steps can be cancelled again (review of #162). */
        synchronized void nextPlace() {
            if (state == FINISHING) state = OPEN;
            open = null;
        }
    }

    /** The pairing was cancelled before its finish was sent: nothing was stored, here or on the device. */
    static final class CancelledException extends IOException {
        private static final long serialVersionUID = 1L;
        CancelledException() { super("the pairing was cancelled"); }
    }

    /** As {@link #pairWithCode(String, List, String, Cancel)}, with no way to cancel it. */
    Pairing pairWithCode(String typedCode, List<Target> targets, String phoneName) throws IOException {
        return pairWithCode(typedCode, targets, phoneName, new Cancel());
    }

    /**
     * Pairs with the device that shows {@code typedCode}, found at one of {@code targets} (the first {@link #MAX_TARGETS}, one run each):
     * SPAKE2 over TLS that does not yet know the device's key, the device's confirmation checked against the pins this phone saw, and only
     * then the phone's confirmation and name, on a new connection pinned to the key the first one saw. Stored only after the device's
     * {@code 200}. IOException with a plain reason on any failure; nothing is stored then, and no name or confirmation has gone to a place
     * whose confirmation failed. The steps before the finish hold no lock and stop when {@code cancel} is used; only the finish and the
     * store, the part that can commit, take the pairing lock, so an abandoned or stalled run never holds up a later pairing.
     */
    Pairing pairWithCode(String typedCode, List<Target> targets, String phoneName, Cancel cancel) throws IOException {
        String code = ShortCode.normalise(typedCode);
        java.math.BigInteger w = Spake2.passwordScalar(code);
        String myPin = identity.pin();
        IOException last = null;
        int tried = 0;
        for (Target target : targets) {
            if (tried++ >= MAX_TARGETS) break;
            if (cancel.cancelled()) throw new CancelledException();
            try {
                return pairWithCode(w, myPin, target, phoneName, cancel);
            } catch (IOException notHere) { // not this one: a closed port, another service, a device that does not know this code, or one
                if (cancel.cancelled()) throw new CancelledException(); // whose code is used up; none of them has proved anything yet,
                cancel.nextPlace();                                     // so the next place is still tried, and Back can stop it again
                last = notHere;
            }
        }
        throw last != null ? last : new IOException("this phone did not find your spare phone or tablet");
    }

    private Pairing pairWithCode(java.math.BigInteger w, String myPin, Target target, String phoneName, Cancel cancel) throws IOException {
        Spake2.Party phone = new Spake2.Party(true, w, ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new java.security.SecureRandom());
        SSLSocket socket;
        try {
            socket = open(Tls.clientTrustingAnyServer(identity), target.address, target.port);
        } catch (IOException notThere) {
            throw new IOException("nothing answered at " + target.address + ":" + target.port);
        }
        cancel.watch(socket);
        String devicePin;
        Reply begun;
        try {
            devicePin = Tls.peerPin(socket.getSession());
            if (!Tls.validPin(devicePin)) throw new IOException("your spare phone or tablet showed no key");
            begun = exchangeLogged(socket, Wire.BEGIN_PATH, ("{\"x\":" + quote(Spake2.toHex(phone.message())) + "}").getBytes(StandardCharsets.UTF_8));
        } finally {
            cancel.done();
            closeQuietly(socket);
        }
        if (begun.status == 429) throw new IOException("this code has had all its tries: get a new one on your spare phone or tablet");
        if (begun.status == 401) throw new IOException("your spare phone or tablet is not showing a code any more: get a new one there");
        if (begun.status != 200) throw new IOException("your spare phone or tablet refused to pair (" + begun.status + ")");
        Spake2.Keys keys;
        String session;
        byte[] theirConfirm;
        try {
            Object parsed = Json.parse(begun.text());
            Map<?, ?> answer = (Map<?, ?>) parsed;
            session = (String) answer.get("session");
            byte[] y = Spake2.fromHex((String) answer.get("y"));
            theirConfirm = Spake2.fromHex((String) answer.get("confirm"));
            if (session == null || !session.matches("[0-9a-f]{32}") || theirConfirm.length != 32) throw new IllegalArgumentException("shape");
            keys = phone.finish(y, ShortCode.aad(devicePin, myPin));
        } catch (java.security.GeneralSecurityException | RuntimeException bad) {
            throw new IOException("this is not a phone or tablet that knows the code"); // a damaged answer, or a point that is not one
        }
        if (!Spake2.same(keys.confirmB, theirConfirm)) throw new IOException("the code did not match your spare phone or tablet");
        // The device has shown it holds the code and that its key is the one this phone saw: now, and only now, the phone's name and confirmation.
        byte[] body = ("{\"session\":" + quote(session) + ",\"confirm\":" + quote(Spake2.toHex(keys.confirmA)) + ",\"name\":" + quote(phoneName) + "}").getBytes(StandardCharsets.UTF_8);
        synchronized (pairingLock) { // the part that can commit: one at a time, so a late answer never overwrites a newer pairing
            if (cancel.cancelled()) throw new CancelledException(); // the screen was left before the finish: nothing is sent
            SSLSocket finish;
            try {
                finish = open(Tls.client(identity, devicePin), target.address, target.port); // pinned to the key the first connection saw
            } catch (IOException notThere) {
                throw new IOException("nothing answered at " + target.address + ":" + target.port);
            }
            Reply reply;
            try {
                cancel.watch(finish); // a cancel from here on closes this socket before a byte is written
                Runnable hook = cancel.beforeFinishGate;
                if (hook != null) hook.run();
                if (!cancel.startFinish()) throw new CancelledException(); // the token, taken at send time: cancelled first, nothing is sent
                Runnable after = cancel.afterFinishGate;
                if (after != null) after.run();
                reply = exchangeLogged(finish, Wire.FINISH_PATH, body);
            } catch (AnswerLostException lost) { // sent, no answer: the device may have stored this phone (a failure before sending is not recovered)
                return recover(target.address, devicePin, lost);
            } finally {
                cancel.done();
                closeQuietly(finish);
            }
            if (reply.status == 401) throw new IOException("your spare phone or tablet did not accept the code: get a new one there");
            return store(reply, java.util.Collections.singletonList(target.address), 0, "", devicePin);
        }
    }

    /**
     * The finish was sent and its answer did not come back (review of #162): the device may have stored this phone and ended the offer. The
     * device is asked on its main port, with its key pinned and this phone's key, whether it knows this phone now (GET /gw/v1/info answers
     * only paired phones). If it does, the pairing is stored here too, so neither side is left half paired. That is right whether or not this
     * run committed: a 200 means the device holds this phone's key as paired, which is exactly what a stored pairing needs; if this run did not
     * commit (the phone was on the list from before), the device's offer simply runs out. If it does not, the first failure stands.
     */
    private Pairing recover(String address, String devicePin, IOException lost) throws IOException {
        Attempt info;
        try {
            info = attempt(java.util.Collections.singletonList(address), portOrder(0), devicePin, "GET", "/gw/v1/info", null, null, null);
        } catch (IOException notPaired) {
            throw new IOException("the answer of your spare phone or tablet was lost: get a new code there and try again", lost);
        }
        return store(info.reply, java.util.Collections.singletonList(address), info.port, "", devicePin);
    }

    /** The end of a pairing on either path: the device's {@code 200} answer in, the record out (stored and in force). */
    private Pairing store(Reply reply, List<String> startAddresses, int startPort, String startName, String devicePin) throws IOException {
        if (reply.status == 409) throw new IOException("your spare phone or tablet already has the most phones it can pair");
        if (reply.status != 200) throw new IOException("your spare phone or tablet refused to pair (" + reply.status + ")");
        Object parsed;
        try { parsed = Json.parse(reply.text()); } catch (IllegalArgumentException bad) { throw new IOException("the answer of your spare phone or tablet was not understood"); }
        List<String> addresses = new ArrayList<>(startAddresses);
        int port = startPort;
        String name = startName;
        if (parsed instanceof Map) {
            Map<?, ?> answer = (Map<?, ?>) parsed;
            if (answer.get("device_name") instanceof String) name = (String) answer.get("device_name");
            if (answer.get("port") instanceof Number) port = ((Number) answer.get("port")).intValue();
            List<String> told = addressesOf(answer.get("addresses"));
            if (!told.isEmpty()) addresses = told;
        }
        if (port < 1 || port > 65535) throw new IOException("the answer of your spare phone or tablet was not understood");
        synchronized (this) {
            Pairing before = pairing;
            long answeredBefore = answeredAt;
            pairing = new Pairing(name, devicePin, Addresses.order(addresses), port, null, false, ++generations);
            answeredAt = clock.now(); // the device has just answered it
            try {
                save();
            } catch (IOException cannotSave) {
                // Memory and disk must agree (Greptile review): the old pairing stays in force. The device has already used up the code and
                // lists this phone, so the user must pair again with a new code; the entry it holds can be unpaired from its list.
                pairing = before;
                answeredAt = answeredBefore;
                throw new IOException("paired, but this phone could not save the pairing, so it is not kept. Pair again with a new code: " + cannotSave.getMessage(), cannotSave);
            }
            setConnection(State.CONNECTED, 0);
            return pairing;
        }
    }

    /**
     * The one place a definite refusal is learned (a 403 of any call, the /gw/v1/info poll, a download, the address learning, or the phone's own key gone), applied only to the pairing
     * {@code issuer} that made the request: an answer that comes back after the pairing was forgotten or made again changes nothing. In this order: the pairing is marked revoked in
     * memory, a refusal by the device is written to the record (marked; when that write fails the record is deleted; when that fails too, a restart loads the old record as a restored
     * pairing, which is not live, so the copies stay refused, until the device answers it again), the connection is UNPAIRED (the provider refuses copies from now on), and only then the
     * revocation hook runs (the app deletes the copies of the agent's files). The hook runs while this monitor is still held: a pairing made again cannot come between the state change and
     * the cleanup, so the cleanup can only ever remove the copies of the pairing it revoked. A lost phone key is not written:
     * the next call finds the key missing again, and a Keystore that merely cannot be read right now is retried.
     */
    boolean revoked(Pairing issuer, boolean refusedByDevice) {
        synchronized (this) {
            if (!isCurrent(issuer)) return false;
            if (refusedByDevice && !pairing.revoked) {
                pairing = pairing.asRevoked(); // memory first: the provider refuses from now on
                try {
                    save();
                } catch (IOException cannotSave) { // a record that cannot be marked is removed: no restart can load a pairing the device refused
                    try { Files.deleteIfExists(recordFile.toPath()); } catch (IOException cannotDelete) { /* the mark in memory holds for this process */ }
                }
            }
            setConnection(State.UNPAIRED, 0);
            Runnable hook = onRevoked;
            if (hook != null) hook.run(); // the record is settled and no other pairing can exist yet: now the copies go
        }
        return true;
    }

    /** The answer of a request belongs to a pairing that is no longer in force (forgotten, or made again): a plain failure, not a refusal of the pairing that is. */
    static final class StaleAnswerException extends IOException {
        private static final long serialVersionUID = 1L;
        StaleAnswerException() { super("the answer was for a pairing that has been replaced"); }
    }

    /** True while {@code issuer} is the pairing in force (not forgotten, not replaced by another pairing, even with the same device). */
    private boolean isCurrent(Pairing issuer) { return issuer != null && pairing != null && pairing.generation == issuer.generation; }

    /** A request of {@code issuer} was answered: the address that worked is remembered and the connection is CONNECTED, if {@code issuer} is still the pairing in force and not revoked. */
    void succeeded(Pairing issuer, Attempt result) {
        synchronized (this) {
            if (!isCurrent(issuer) || pairing.revoked) return; // an answer in flight does not undo a refusal, nor touch a pairing made after it
            pairing = pairing.with(pairing.deviceName, pairing.addresses, result.port, result.address).asAnswered();
            answeredAt = clock.now();
            try { save(); } catch (IOException ignored) { } // a hint for the next call; not worth failing the request
            setConnection(State.CONNECTED, 0);
        }
    }

    /** Runs {@code hook} at every revocation, and now when the stored pairing is already revoked (found so on disk after a restart). */
    void setRevocationHook(Runnable hook) {
        synchronized (this) { // under the monitor like revoked(): the pairing found revoked is still the one in force when the hook runs
            onRevoked = hook;
            if (pairing != null && pairing.revoked && hook != null) hook.run();
        }
    }

    /**
     * The device pin of a pairing that is in force: null when there is none, it was revoked (marked on disk, so also after a restart), the connection is UNPAIRED, or it was read from disk
     * by this process and the device has not answered it yet (its refusal may have been lost with a failed write).
     */
    static String livePin(Pairing pairing, Connection connection) {
        if (pairing == null || pairing.revoked || pairing.restored || (connection != null && connection.state == State.UNPAIRED)) return null;
        return pairing.devicePin;
    }

    synchronized Pairing paired() { return pairing; }

    /**
     * When the device last answered this pairing (any request, epoch millis), also across a restart of the app; 0 when it never has or the pairing was forgotten. The screens say it next
     * to a device that cannot be reached now ("Last reached 11:29"), and a "Ready" they drew from an answer older than {@link HomeRows#FRESH_MILLIS} is not shown as the present state.
     */
    synchronized long lastAnsweredMillis() { return pairing == null ? 0 : answeredAt; }

    /**
     * Whether {@code issuer}, the pairing in force when a download's request was made, is still the pairing in force and live now, read AFTER the successful reply: the download is then
     * that pairing's (a reply from the device is what makes a restored pairing live, {@link #succeeded}). False when the pairing was forgotten, made again (another generation, even with
     * the same device) or refused while the bytes came: the copy is rejected, not committed.
     */
    static boolean stillIssuedBy(Pairing issuer, Pairing now, Connection connection) {
        return issuer != null && now != null && issuer.generation == now.generation && livePin(now, connection) != null;
    }

    /** How the copies of the agent's files stand with the pairing: LIVE (serve), GONE (none, or refused by the device: nothing is kept), UNANSWERED (restored from disk, not yet asked: deny, purge nothing). */
    enum Standing { LIVE, UNANSWERED, GONE }

    static Standing standing(Pairing pairing, Connection connection) {
        if (livePin(pairing, connection) != null) return Standing.LIVE;
        return unanswered(pairing, connection) ? Standing.UNANSWERED : Standing.GONE;
    }

    /** True while {@code pairing} was read from disk by this process, is not revoked and the device has not answered it (nor refused it) since: neither live nor known to be refused. */
    static boolean unanswered(Pairing pairing, Connection connection) {
        return pairing != null && !pairing.revoked && pairing.restored && (connection == null || connection.state != State.UNPAIRED);
    }

    /** What {@link #revalidate} found: the device answered the pairing (LIVE), it was refused or there is none (REFUSED, the copies are gone), or the device could not be asked (UNANSWERED). */
    enum Revalidation { LIVE, REFUSED, UNANSWERED }

    /**
     * A pairing restored from disk and not yet answered is asked once, with its own key and the device's pinned one: GET /gw/v1/info. A 200 makes it live ({@link #succeeded}); a 403 is the
     * device's refusal and goes through {@link #revoked} like any other (the pairing is marked, the copies go). A device that cannot be reached settles nothing: UNANSWERED, and the caller
     * keeps everything it holds. Blocks for the length of one call: never on the main thread. A pairing already live (or already refused) is not asked.
     */
    Revalidation revalidate() {
        if (unanswered(paired(), connection())) {
            try { call("GET", "/gw/v1/info", null, null); } catch (IOException silent) { /* a refusal was applied by call(); silence settles nothing */ }
        }
        Pairing after = paired();
        Connection state = connection();
        if (livePin(after, state) != null) return Revalidation.LIVE;
        return unanswered(after, state) ? Revalidation.UNANSWERED : Revalidation.REFUSED;
    }



    /** Forgets the pairing on this phone only (the device keeps the phone until it is unpaired there or it unpairs itself). */
    synchronized void forget() throws IOException {
        pairing = null;
        answeredAt = 0;
        Files.deleteIfExists(recordFile.toPath());
        setConnection(State.NOT_PAIRED, 0);
    }

    /** Asks the device to remove this phone, then forgets the pairing here. If the device cannot be reached the pairing is kept. */
    synchronized void unpairSelf() throws IOException {
        Reply reply = call("POST", "/gw/v1/unpair", "{}".getBytes(StandardCharsets.UTF_8), null);
        if (reply.status != 200) throw new IOException("the device did not unpair this phone (" + reply.status + ")");
        forget();
    }

    // --- calls -------------------------------------------------------------------------------------------------

    /**
     * One request, JSON in and out: tries the stored addresses and the ports once (section 3A.2) and throws IOException if none
     * answers. NotPairedException for a 403 from the device and when this phone has no pairing or its key is gone. The request
     * body is at most 8 MiB and the reply at most 1 MiB. {@code idempotencyKey}, if given, is sent as Idempotency-Key.
     */
    Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
        return call(method, path, body, idempotencyKey, null);
    }

    /**
     * A GET whose 200 reply body goes to {@code sink} as it arrives (never held in memory, at most {@link #MAX_DOWNLOAD} bytes): the
     * job's /files tar stream. Returns the HTTP status. Only a 200 is streamed; any other reply is read whole and dropped, with
     * nothing written to the sink. Same addresses, same TLS and pin check as {@link #call}. A stream that ends short of its
     * Content-Length is an IOException; a stream with no Content-Length cannot be checked here, so the caller checks the content.
     */
    int download(String path, OutputStream sink) throws IOException {
        return call("GET", path, null, null, sink).status;
    }

    private Reply call(String method, String path, byte[] body, String idempotencyKey, OutputStream sink) throws IOException {
        Pairing current;
        synchronized (this) { current = pairing; }
        if (current == null) throw new NotPairedException("this phone is not paired with a device");
        if (current.revoked) throw new NotPairedException("the device unpaired this phone, so it must be paired again");
        if (body != null && body.length > MAX_REQUEST) throw new IOException("the request is too large");
        List<String> order = new ArrayList<>();
        if (current.lastGoodAddress != null && current.addresses.contains(current.lastGoodAddress)) order.add(current.lastGoodAddress);
        for (String address : current.addresses) if (!order.contains(address)) order.add(address);
        final long startedAt = clock.now();
        Attempt result;
        try {
            result = attempt(order, portOrder(current.lastPort), current.devicePin, method, path, body, idempotencyKey, sink);
        } catch (Identity.MissingKeyException lost) {
            // This phone's own key is gone (a restore, a cleared Keystore): no retry can work, the phone must pair again. A Keystore that
            // merely cannot be read right now is a plain IOException below and is retried (Greptile review).
            if (!revoked(current, false)) throw new StaleAnswerException();
            throw new NotPairedException("this phone's key is gone, so it must be paired again: " + lost.getMessage());
        } catch (NotPairedException refused) {
            if (!revoked(current, true)) throw new StaleAnswerException(); // a late 403 of a replaced pairing: nothing is purged, no loop stops
            throw refused;
        } catch (DownloadException local) {
            throw local; // the phone's side failed, not the device
        } catch (IOException failed) {
            // An outage that no address answered is dated from the start of this attempt, not from its end: with silent addresses the attempt itself takes seconds, and the screens' "away" wait
            // (AwaySetup.AWAY_WAIT_MILLIS) is counted from the moment the device stopped answering as far as this phone can tell (owner review, 27 November 2026).
            synchronized (this) { if (isCurrent(current)) setConnection(State.RECONNECTING, connection.attempt + 1, failed instanceof UnreachableException ? Math.max(startedAt, answeredAt) : clock.now()); } // another call may have been answered while this one failed: never date the outage before that
            throw failed;
        }
        succeeded(current, result);
        return result.reply;
    }

    /**
     * After a success: replace the address list with the device's own view, so a new lease or Tailscale is learned. Two things stay: the device's
     * Tailscale address when the device lists none (its Tailscale is off now: that address does not change, and dropping it would leave this phone with
     * nothing to try away from home even after the user switches Tailscale on again; 25 November 2026), and what the device says about its own
     * Tailscale ({@code "tailscale"}: on, off or not_installed), kept in memory for the outage sentence ({@link #hostTailscaleOff}).
     */
    void learnAddresses() throws IOException {
        Pairing issuer = paired();
        Reply reply = call("GET", "/gw/v1/info", null, null);
        if (reply.status != 200) return;
        Object parsed;
        try { parsed = Json.parse(reply.text()); } catch (IllegalArgumentException bad) { return; }
        if (!(parsed instanceof Map)) return;
        Map<?, ?> info = (Map<?, ?>) parsed;
        List<String> told = addressesOf(info.get("addresses"));
        Object named = info.get("device_name");
        String freshName = named instanceof String ? ((String) named).trim() : "";
        Object saidTailscale = info.get("tailscale");
        synchronized (this) {
            if (!isCurrent(issuer) || pairing.revoked) return; // forgotten, made again or refused while asking: the answer is not this pairing's
            hostTailscale = "on".equals(saidTailscale) || "off".equals(saidTailscale) || "not_installed".equals(saidTailscale) ? (String) saidTailscale : null; // a reply with no supported word makes it unknown again
            hostTailscaleGeneration = pairing.generation;
            boolean newName = !freshName.isEmpty() && !freshName.equals(pairing.deviceName); // the device's own name wins: an old pairing learns it without pairing again
            if (told.isEmpty() && !newName) return;
            pairing = pairing.with(newName ? freshName : pairing.deviceName, told.isEmpty() ? pairing.addresses : Addresses.order(withKnownTailscale(told, pairing.addresses, hostTailscaleOff())), pairing.lastPort, pairing.lastGoodAddress);
            save();
        }
    }

    /**
     * {@code told} plus the stored Tailscale addresses when the list holds no Tailscale address of its own, or when the device says its Tailscale is off or not
     * installed ({@code hostOff}): then a 100.x address in {@code told} may be a carrier's or a LAN's, not Tailscale's, so it stays a candidate and the stored route, which
     * the device's VPN will carry again, stays beside it (PR #182 review). Otherwise the device's list replaces the stored one.
     */
    static List<String> withKnownTailscale(List<String> told, List<String> stored, boolean hostOff) {
        if (!hostOff) for (String address : told) if (Addresses.kind(address) == Addresses.Kind.TAILSCALE) return told;
        List<String> kept = new ArrayList<>(told);
        for (String address : stored) if (Addresses.kind(address) == Addresses.Kind.TAILSCALE && !kept.contains(address)) kept.add(address);
        return kept;
    }

    /** What the device last said about its own Tailscale ("on", "off", "not_installed"), for the pairing of {@link #hostTailscaleGeneration} (a forgotten and made-again pairing has another one); null when unknown. Memory only. */
    private String hostTailscale;
    private long hostTailscaleGeneration;

    /** True when the current pairing's device last said its Tailscale was off or not installed. Never for an older device that does not say, or after a pairing change. */
    synchronized boolean hostTailscaleOff() {
        if (pairing == null || pairing.generation != hostTailscaleGeneration) return false;
        return "off".equals(hostTailscale) || "not_installed".equals(hostTailscale);
    }

    /** The device has no Tailscale address on record: Tailscale is not on in it, or this phone has not learned the address yet. */
    static final class NoTailscaleAddressException extends IOException {
        private static final long serialVersionUID = 1L;
        NoTailscaleAddressException(String message) { super(message); }
    }

    /** The stored addresses of the device that are Tailscale's (100.64.0.0/10), in stored order. Empty with no pairing. */
    synchronized List<String> tailscaleAddresses() {
        List<String> found = new ArrayList<>();
        if (pairing == null) return found;
        for (String address : pairing.addresses) if (Addresses.kind(address) == Addresses.Kind.TAILSCALE) found.add(address);
        return found;
    }

    /**
     * Asks the device for its addresses (GET /gw/v1/info, over every stored address and port) and adds its Tailscale ones to the stored list, for
     * the at-home test. Unlike {@link #learnAddresses} it is not a connection event: it leaves the connection state, the attempt count and the
     * last good address as they were whether it succeeds or fails, and adds only Tailscale addresses (it never drops or reorders the Wi-Fi
     * ones). A 403 or a lost phone key is a real revocation and ends in UNPAIRED with NotPairedException, as in {@link #call}; any other failure
     * is a plain IOException with nothing changed.
     */
    void learnTailscaleAddresses() throws IOException {
        Pairing current;
        synchronized (this) { current = pairing; }
        if (current == null) throw new NotPairedException("this phone is not paired with a device");
        if (current.revoked) throw new NotPairedException("the device unpaired this phone, so it must be paired again");
        List<String> order = new ArrayList<>();
        if (current.lastGoodAddress != null && current.addresses.contains(current.lastGoodAddress)) order.add(current.lastGoodAddress);
        for (String address : current.addresses) if (!order.contains(address)) order.add(address);
        Attempt result;
        try {
            result = attempt(order, portOrder(current.lastPort), current.devicePin, "GET", "/gw/v1/info", null, null, null);
        } catch (Identity.MissingKeyException lost) {
            if (!revoked(current, false)) throw new StaleAnswerException();
            throw new NotPairedException("this phone's key is gone, so it must be paired again: " + lost.getMessage());
        } catch (NotPairedException refused) {
            if (!revoked(current, true)) throw new StaleAnswerException(); // a late 403 of a replaced pairing: nothing is purged, no loop stops
            throw refused;
        }
        if (result.reply.status != 200) throw new IOException("the device answered " + result.reply.status);
        Object parsed;
        try { parsed = Json.parse(result.reply.text()); } catch (IllegalArgumentException bad) { throw new IOException("the device's answer was not understood"); }
        if (!(parsed instanceof Map)) throw new IOException("the device's answer was not understood");
        List<String> told = new ArrayList<>();
        for (String address : addressesOf(((Map<?, ?>) parsed).get("addresses"))) if (Addresses.kind(address) == Addresses.Kind.TAILSCALE) told.add(address);
        synchronized (this) {
            if (!isCurrent(current) || pairing.revoked) return; // forgotten, refused or made again while asking
            List<String> merged = new ArrayList<>(pairing.addresses);
            boolean added = false;
            for (String address : told) if (!merged.contains(address)) { merged.add(address); added = true; }
            if (!added) return;
            Pairing before = pairing;
            pairing = before.with(before.deviceName, Addresses.order(merged), before.lastPort, before.lastGoodAddress);
            try {
                save();
            } catch (IOException cannotSave) {
                pairing = before;
                throw cannotSave;
            }
        }
    }

    /**
     * The at-home test of the away setup (docs/flow-research/19 section 3, row 5): one fresh authenticated request (GET /gw/v1/info, a new
     * TLS connection whose key must match the pin) to the device's stored addresses, its Tailscale ones first: the test runs only with Wi-Fi off and mobile
     * data on (AwayTest's gate), so an answer from any address is an answer from away, whether it came over the device's own Tailscale or over a subnet route of
     * another Tailscale device to its home address (owner, 28 November 2026).
     * Returns the address that answered; the connection state, the last good address and the stored addresses are left as they were, so a test with Wi-Fi
     * off does not look like an outage. NoTailscaleAddressException only when no address at all is stored; NotPairedException for a 403
     * or a lost phone key (UNPAIRED, as {@link #call}); IOException if none answered.
     */
    String reachViaTailscale() throws IOException {
        List<String> order = new ArrayList<>(tailscaleAddresses()); // its own Tailscale address first; a tablet that never had Tailscale on has none (review of #199)
        synchronized (this) { if (pairing != null) for (String address : pairing.addresses) if (!order.contains(address)) order.add(address); }
        return reachAt(order); // no address at all: the plain refusal
    }

    /** {@link #reachViaTailscale} for a given list (its tests reach the stub device over 127.0.0.1, which is not a Tailscale address). */
    String reachAt(List<String> addresses) throws IOException {
        Pairing current;
        synchronized (this) { current = pairing; }
        if (current == null) throw new NotPairedException("this phone is not paired with a device");
        if (current.revoked) throw new NotPairedException("the device unpaired this phone, so it must be paired again");
        if (addresses.isEmpty()) throw new NoTailscaleAddressException("the device has no Tailscale address on record");
        Attempt result;
        try {
            result = attempt(addresses, portOrder(current.lastPort), current.devicePin, "GET", "/gw/v1/info", null, null, null);
        } catch (Identity.MissingKeyException lost) {
            if (!revoked(current, false)) throw new StaleAnswerException();
            throw new NotPairedException("this phone's key is gone, so it must be paired again: " + lost.getMessage());
        } catch (NotPairedException refused) {
            if (!revoked(current, true)) throw new StaleAnswerException(); // a late 403 of a replaced pairing: nothing is purged, no loop stops
            throw refused;
        }
        if (result.reply.status != 200) throw new IOException("the device answered " + result.reply.status);
        synchronized (this) { // the away test reached the device: that is an answer for "Last reached", whatever it leaves alone (state, last good address)
            if (isCurrent(current) && !pairing.revoked) {
                answeredAt = clock.now();
                try { save(); } catch (IOException ignored) { /* a hint for the screens, not worth failing the test */ }
            }
        }
        return result.address;
    }

    private int[] portOrder(int last) {
        int[] order = new int[ports.length + (last > 0 ? 1 : 0)];
        int at = 0;
        if (last > 0) order[at++] = last;
        for (int port : ports) if (port != last) order[at++] = port;
        return java.util.Arrays.copyOf(order, at);
    }

    static final class Attempt {
        final Reply reply;
        final String address;
        final int port;

        Attempt(Reply reply, String address, int port) { this.reply = reply; this.address = address; this.port = port; }
    }

    /**
     * Finds the device, then sends the request once. Phase one races only connections: every address is tried in order, each
     * starting {@code STAGGER_MILLIS} after the previous one without waiting for it, and for each address the ports in order. A
     * worker connects and completes the TLS handshake, which fails unless the device's key is the pinned one, and offers the
     * open socket; it sends nothing. The first one offered is chosen under one lock and every other, now or later, is closed
     * unused. Phase two writes the request and reads the reply on the chosen socket only, so one operation is never sent twice by
     * the racing (PHONE_CLIENT.md section 3A.2; review finding F1). If phase two fails the call fails: the request may have
     * arrived, and trying another address would send it again (the idempotency key is for retries the caller decides on).
     */
    private Attempt attempt(final List<String> addresses, final int[] ports, final String pin, final String method, final String path,
                            final byte[] body, final String idempotencyKey, final OutputStream sink) throws IOException {
        if (!Debug.on()) return attemptOnce(addresses, ports, pin, method, path, body, idempotencyKey, sink);
        long started = System.nanoTime();
        try {
            Attempt done = attemptOnce(addresses, ports, pin, method, path, body, idempotencyKey, sink);
            Debug.request(method, path, body == null ? 0 : body.length, done.reply.status, null, started, done.reply.body.length);
            return done;
        } catch (IOException failed) {
            Debug.request(method, path, body == null ? 0 : body.length, 0, failed, started, 0);
            throw failed;
        }
    }

    private Attempt attemptOnce(final List<String> addresses, final int[] ports, final String pin, final String method, final String path,
                                final byte[] body, final String idempotencyKey, final OutputStream sink) throws IOException {
        final SSLContext context = Tls.client(identity, pin);
        final Object done = new Object();
        final Chosen[] chosen = {null};
        final boolean[] closed = {false};
        final int[] finished = {0};
        if (addresses.isEmpty() || ports.length == 0) throw new IOException("there is no address to try");
        final int total = addresses.size();
        ThreadPoolExecutor pool = new ThreadPoolExecutor(total, total, 1, TimeUnit.SECONDS, new ArrayBlockingQueue<Runnable>(total), new java.util.concurrent.ThreadFactory() {
            @Override public Thread newThread(Runnable task) { Thread t = new Thread(task, "phone-link-try"); t.setDaemon(true); return t; }
        });
        try {
            for (int i = 0; i < total; i++) {
                final String address = addresses.get(i);
                final long delay = (long) i * STAGGER_MILLIS;
                pool.execute(new Runnable() { @Override public void run() {
                    try {
                        if (delay > 0) clock.sleep(delay);
                        synchronized (done) { if (chosen[0] != null || closed[0]) return; }
                        long connectMillis = CONNECT_MILLIS;
                        for (int port : ports) {
                            SSLSocket socket = null;
                            try {
                                socket = open(context, address, port, connectMillis);
                                boolean won = false;
                                synchronized (done) {
                                    if (chosen[0] == null && !closed[0]) { chosen[0] = new Chosen(socket, address, port); won = true; done.notifyAll(); }
                                }
                                if (won) return; // the winner's socket is used by phase two, not closed here
                                closeQuietly(socket); // a loser: closed without a byte sent
                                return;
                            } catch (SilentException silent) { // one port took no connection and sent no refusal (a tablet whose Tailscale is off): the other ports are tried, but each gets only FOLLOW_MILLIS, so a silent address costs one CONNECT_MILLIS and a little more, while a device that moved to another port is still found
                                closeQuietly(socket);
                                connectMillis = FOLLOW_MILLIS;
                            } catch (IOException notHere) { // a closed port, another service, another key: try the next place
                                closeQuietly(socket);
                            }
                        }
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                    } finally {
                        synchronized (done) { finished[0]++; done.notifyAll(); }
                    }
                } });
            }
            Chosen pick = null;
            synchronized (done) {
                long deadline = clock.now() + (long) (total - 1) * STAGGER_MILLIS + (long) ports.length * (CONNECT_MILLIS + 1000) + 1000;
                while (chosen[0] == null && finished[0] < total) {
                    long left = deadline - clock.now();
                    if (left <= 0) break;
                    done.wait(Math.min(left, 500));
                }
                pick = chosen[0];
                closed[0] = true; // a worker that connects after this point closes its socket
            }
            if (pick == null) throw new UnreachableException();
            try {
                Reply reply = exchange(pick.socket, method, path, body, idempotencyKey, sink);
                if (reply.status == 403) throw new NotPairedException("this phone is not paired with the device");
                return new Attempt(reply, pick.address, pick.port);
            } finally {
                closeQuietly(pick.socket);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted");
        } finally {
            pool.shutdownNow();
        }
    }

    /**
     * The owner's live review (docs/OWNER_REVIEW.md section 2): one logcat line per request under the tag PbaDebug, so the capture can set
     * what the phone asked beside what the device answered. Off unless the system property debug.pba.debuglog is 1 (scripts/review-capture
     * sets it for the run and clears it after); on the workstation the Java property pba.debuglog or the environment variable PBA_DEBUGLOG=1 does the same (the line then goes to standard error). A line holds the method, the
     * route with every 16-hex id cut to four characters and no query, the status (0: no answer), the time, the body and reply lengths and the
     * error class and text: never a body, a code, a token or a query. JobServer carries the same helper for the device's side.
     */
    private static final class Debug {
        private static volatile long checkedAt = Long.MIN_VALUE;
        private static volatile boolean enabled;
        private static final java.util.regex.Pattern ID = java.util.regex.Pattern.compile("[0-9a-f]{16}");

        static boolean on() {
            long now = System.nanoTime();
            if (checkedAt != Long.MIN_VALUE && now - checkedAt < 1_000_000_000L) return enabled;
            boolean value = "1".equals(System.getProperty("pba.debuglog")) || "1".equals(System.getenv("PBA_DEBUGLOG"));
            if (!value) {
                try { // android.os.SystemProperties is not public API: reflection, and false wherever it is missing (the workstation, a refusal)
                    Object text = Class.forName("android.os.SystemProperties").getMethod("get", String.class, String.class).invoke(null, "debug.pba.debuglog", "");
                    value = "1".equals(text);
                } catch (ReflectiveOperationException | RuntimeException | LinkageError unavailable) {
                    value = false;
                }
            }
            enabled = value;
            checkedAt = now;
            return value;
        }

        static void line(String text) {
            try {
                Class.forName("android.util.Log").getMethod("i", String.class, String.class).invoke(null, "PbaDebug", text);
            } catch (ReflectiveOperationException | RuntimeException | LinkageError none) {
                System.err.println("PbaDebug " + String.format(java.util.Locale.ROOT, "%.3f", System.currentTimeMillis() / 1000.0) + " " + text); // stamped: standard error has no clock of its own
            }
        }

        static String route(String path) {
            String bare = (path.indexOf('?') < 0 ? path : path.substring(0, path.indexOf('?'))).replaceAll("[^\\x21-\\x7e]", "?");
            java.util.regex.Matcher match = ID.matcher(bare);
            StringBuffer out = new StringBuffer();
            while (match.find()) match.appendReplacement(out, match.group().substring(0, 4) + "..");
            match.appendTail(out);
            return out.length() > 80 ? out.substring(0, 80) : out.toString();
        }

        static void request(String method, String path, int bodyLength, int status, IOException failure, long startedNanos, int replyLength) {
            long millis = (System.nanoTime() - startedNanos) / 1_000_000L;
            String text = "link " + method + " " + route(path) + (path.indexOf('?') < 0 ? "" : "?") + " -> " + (status == 0 ? "no answer" : String.valueOf(status))
                + " " + millis + "ms in=" + bodyLength + "B out=" + replyLength + "B";
            if (failure != null) {
                String message = String.valueOf(failure.getMessage()).replaceAll("[\\r\\n]+", " ");
                text += " error=" + failure.getClass().getSimpleName() + ": " + (message.length() > 100 ? message.substring(0, 100) : message);
            }
            line(text);
        }
    }

    /** The socket phase one chose, with where it connected. */
    private static final class Chosen {
        final SSLSocket socket;
        final String address;
        final int port;

        Chosen(SSLSocket socket, String address, int port) { this.socket = socket; this.address = address; this.port = port; }
    }

    /** Phase one for one place: a connection whose TLS handshake passed the pin check, with nothing sent on it. */
    private SSLSocket open(SSLContext context, String address, int port) throws IOException { return open(context, address, port, CONNECT_MILLIS); }

    private SSLSocket open(SSLContext context, String address, int port, long connectMillis) throws IOException {
        Socket plain = new Socket();
        try {
            try {
                plain.connect(new InetSocketAddress(address, port), (int) connectMillis);
            } catch (java.net.SocketTimeoutException timedOut) {
                throw new SilentException(address, port);
            }
            plain.setSoTimeout(CONNECT_MILLIS); // a peer that takes the TCP connection but never answers TLS is a stranger: skip it fast
            plain.setKeepAlive(true);
            SSLSocket socket = (SSLSocket) context.getSocketFactory().createSocket(plain, address, port, true);
            socket.setEnabledProtocols(new String[] {Tls.PROTOCOL});
            socket.startHandshake(); // fails unless the device's key is the pinned one
            return socket;
        } catch (IOException | RuntimeException failed) {
            try { plain.close(); } catch (IOException ignored) { }
            throw failed instanceof IOException ? (IOException) failed : new IOException(failed);
        }
    }

    /**
     * A short-code request (begin or finish) on a socket of its own, with the same one-line record as every request that goes through
     * {@link #attempt} when the owner's capture is on (Debug): route, status, time, lengths, never the body (review of #162).
     */
    private static Reply exchangeLogged(SSLSocket socket, String path, byte[] body) throws IOException {
        if (!Debug.on()) return exchange(socket, "POST", path, body, null, null);
        long started = System.nanoTime();
        try {
            Reply reply = exchange(socket, "POST", path, body, null, null);
            Debug.request("POST", path, body.length, reply.status, null, started, reply.body.length);
            return reply;
        } catch (IOException failed) {
            Debug.request("POST", path, body.length, 0, failed, started, 0);
            throw failed;
        }
    }

    /** Phase two: the request is written once and the reply read, on the chosen socket. */
    private static Reply exchange(SSLSocket socket, String method, String path, byte[] body, String idempotencyKey, OutputStream sink) throws IOException {
        Abortable abortable = sink instanceof Abortable ? (Abortable) sink : null;
        if (abortable != null) abortable.attach(socket); // closes it at once when the user already cancelled
        try {
            return exchangeOn(socket, method, path, body, idempotencyKey, sink, abortable);
        } finally {
            if (abortable != null) abortable.attach(null);
        }
    }

    private static Reply exchangeOn(SSLSocket socket, String method, String path, byte[] body, String idempotencyKey, OutputStream sink, Abortable abortable) throws IOException {
        socket.setSoTimeout(readMillis(method, path)); // the handshake used the short one; a job server may take a while to answer
        byte[] payload = body == null ? new byte[0] : body;
        StringBuilder head = new StringBuilder();
        head.append(method).append(' ').append(path).append(" HTTP/1.0\r\n");
        if (payload.length > 0) head.append("Content-Type: application/json\r\n");
        if (idempotencyKey != null) head.append("Idempotency-Key: ").append(idempotencyKey).append("\r\n");
        head.append("Content-Length: ").append(payload.length).append("\r\nConnection: close\r\n\r\n");
        try {
            socket.getOutputStream().write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            socket.getOutputStream().write(payload);
            socket.getOutputStream().flush();
        } catch (IOException notSent) {
            if (abortable != null && abortable.aborted()) throw new DownloadException("cancelled", notSent, false, true);
            throw notSent;
        }
        try {
            return readReply(socket.getInputStream(), sink);
        } catch (IOException noWholeAnswer) { // the whole request is out: it may have been acted on (a failure while writing it is not this)
            if (abortable != null && abortable.aborted() && !(noWholeAnswer instanceof DownloadException)) throw new DownloadException("cancelled", noWholeAnswer, false, true);
            throw noWholeAnswer instanceof DownloadException ? noWholeAnswer : new AnswerLostException(noWholeAnswer);
        }
    }

    private static void closeQuietly(Socket socket) {
        if (socket != null) try { socket.close(); } catch (IOException ignored) { }
    }

    static Reply readReply(InputStream in, OutputStream sink) throws IOException { // package-private for PhoneLinkClientCheck
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        int matched = 0, b;
        while (matched < 4 && (b = in.read()) >= 0) {
            if (head.size() > 16384) throw new IOException("the reply is malformed");
            head.write(b);
            matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0;
        }
        if (matched < 4) throw new IOException("the connection ended before an answer");
        String text = new String(head.toByteArray(), StandardCharsets.ISO_8859_1);
        if (!text.startsWith("HTTP/1.") || text.length() < 12) throw new IOException("the reply is malformed");
        int status;
        try { status = Integer.parseInt(text.substring(9, 12)); } catch (NumberFormatException bad) { throw new IOException("the reply is malformed"); }
        java.util.regex.Matcher declared = java.util.regex.Pattern.compile("(?im)^content-length:[ \\t]*([0-9]{1,10})[ \\t]*$").matcher(text);
        boolean hasLength = declared.find();
        long length = hasLength ? Long.parseLong(declared.group(1)) : -1;
        byte[] buffer = new byte[8192];
        int n;
        if (sink != null && status == 200) {
            if (sink instanceof Lengthed && !((Lengthed) sink).declared(length)) throw new DownloadException("the body was declined after its size was read", null, false, true);
            long total = 0;
            while ((!hasLength || total < length) && (n = in.read(buffer, 0, hasLength ? (int) Math.min(buffer.length, length - total) : buffer.length)) > 0) {
                total += n;
                if (total > MAX_DOWNLOAD) throw new DownloadException("the files are too large", null, true);
                try { sink.write(buffer, 0, n); } catch (IOException refused) { throw new DownloadException("the files could not be stored", refused, false); }
            }
            if (hasLength && total < length) throw new IOException("the reply was cut short");
            return new Reply(status, new byte[0]);
        }
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        // A declared length ends the read there, not at the end of the stream: a host that closes with a TLS 1.3 user_canceled alert
        // before close_notify (the JDK does) makes Android 10's TLS stack fail the read after the whole body arrived (22 November 2026).
        while ((!hasLength || body.size() < length) && (n = in.read(buffer, 0, hasLength ? (int) Math.min(buffer.length, length - body.size()) : buffer.length)) > 0) {
            if (body.size() + n > MAX_REPLY) throw new IOException("the reply is too large");
            body.write(buffer, 0, n);
        }
        if (hasLength && body.size() < length) throw new IOException("the reply was cut short");
        return new Reply(status, body.toByteArray());
    }

    // --- the connection state and its loop ---------------------------------------------------------------------

    synchronized Connection connection() { return connection; }

    synchronized void addListener(Listener listener) { listeners.add(listener); }

    private void setConnection(State state, int attempt) { setConnection(state, attempt, clock.now()); }

    /** {@code startedMillis}: when a new state is taken, the time it counts from (the state it already has keeps the time it began). */
    private void setConnection(State state, int attempt, long startedMillis) {
        if (connection != null && connection.state == state && connection.attempt == attempt) return;
        if (Debug.on()) Debug.line("link state " + state + " attempt=" + attempt);
        long since = connection != null && connection.state == state ? connection.sinceMillis : startedMillis;
        connection = new Connection(state, since, attempt);
        for (Listener listener : new ArrayList<>(listeners)) {
            try { listener.onConnection(connection); } catch (RuntimeException ignored) { }
        }
    }

    /** Starts a round now instead of waiting for the backoff: a network change, or the "Try now" button. */
    void reconnectNow() {
        synchronized (this) {
            if (runningGeneration != 0) { wakeRequestedFor = runningGeneration; notifyAll(); } // nothing to wake when no loop runs
        }
    }

    /** The backoff before the next attempt after {@code failures} failures in a row, with jitter of up to 20 %. */
    long backoffMillis(int failures) {
        long base = BACKOFF_SECONDS[Math.min(Math.max(failures - 1, 0), BACKOFF_SECONDS.length - 1)] * 1000L;
        double jitter = 1.0 + (random.nextDouble() * 0.4 - 0.2);
        return Math.round(base * jitter);
    }

    /**
     * Starts the reconnect loop: while paired, a light GET /gw/v1/info every 30 seconds as the heartbeat and, after a failure,
     * retries with the backoff, never giving up. It stops for good on a 403 (UNPAIRED) or on {@link #stopLoop}.
     */
    synchronized void startLoop() {
        if (loop != null && loop.isAlive() && loopGeneration == runningGeneration) return; // one loop at a time
        final int generation = ++loopGeneration;
        runningGeneration = generation;
        loop = new Thread(new Runnable() { @Override public void run() { runLoop(generation); } }, "phone-link-loop");
        loop.setDaemon(true);
        loop.start();
    }

    /**
     * Stops the loop for good. Each loop belongs to one generation; this retires it, so a startLoop straight afterwards makes a new
     * generation that the old thread can never join (the shared flag of the first version let a stop followed by a start leave two
     * loops running: Greptile review).
     */
    void stopLoop() {
        Thread thread;
        synchronized (this) {
            runningGeneration = 0;
            wakeRequestedFor = 0; // a request for the loop being stopped must not wake the next one
            thread = loop;
            loop = null;
            notifyAll(); // the retired loop leaves its wait now
        }
        if (thread != null && thread != Thread.currentThread()) thread.interrupt();
    }

    /** True while {@code generation} is the loop that is meant to run. Caller holds this. */
    private boolean currentLocked(int generation) { return generation != 0 && generation == runningGeneration; }

    private synchronized boolean current(int generation) { return currentLocked(generation); }

    private void runLoop(int generation) {
        int failures = 0;
        while (current(generation)) {
            long delay;
            try {
                synchronized (this) { if (pairing == null) { delay = 30_000; failures = 0; } else delay = -1; }
                if (delay < 0) {
                    try {
                        learnAddresses();
                        failures = 0;
                        delay = 30_000;
                    } catch (NotPairedException refused) {
                        synchronized (this) { if (runningGeneration == generation) runningGeneration = 0; } // ends this loop only
                        return; // UNPAIRED is final: the loop must not hammer the device
                    } catch (IOException unreachable) {
                        failures++;
                        delay = backoffMillis(failures);
                    }
                }
                // One monitor for the loop's state, its wake request and the link's own methods (review N11: a second monitor taken
                // in the opposite order by a connection listener that calls reconnectNow or stopLoop could deadlock). A loop that has
                // been retired neither waits nor touches a request meant for the current one (review N13).
                synchronized (this) {
                    long until = clock.now() + delay;
                    while (currentLocked(generation) && wakeRequestedFor != generation) {
                        long left = until - clock.now();
                        if (left <= 0) break;
                        wait(left);
                    }
                    if (wakeRequestedFor == generation) wakeRequestedFor = 0; // consumed by the loop it was for, and by no other
                }
            } catch (InterruptedException interrupted) {
                if (!current(generation)) return;
            }
        }
    }

    // --- the record --------------------------------------------------------------------------------------------

    private Pairing load() throws IOException {
        if (!recordFile.isFile()) return null;
        Object parsed;
        try {
            parsed = Json.parse(new String(Files.readAllBytes(recordFile.toPath()), StandardCharsets.UTF_8));
        } catch (IllegalArgumentException corrupt) {
            return null;
        }
        if (!(parsed instanceof Map)) return null;
        Map<?, ?> root = (Map<?, ?>) parsed;
        Object name = root.get("device_name"), pin = root.get("device_pin"), port = root.get("last_port"), good = root.get("last_good_address");
        if (!(pin instanceof String) || !Tls.validPin((String) pin)) return null;
        List<String> addresses = addressesOf(root.get("addresses"));
        if (addresses.isEmpty()) return null; // a record with no address to try is not a pairing: the phone shows the pairing screen (review N9)
        Object answered = root.get("last_answered"); // when the device last answered (epoch millis); a record of an older build has none
        answeredAt = answered instanceof Number ? Math.max(0, ((Number) answered).longValue()) : 0;
        return new Pairing(name instanceof String ? (String) name : "", (String) pin, addresses,
            port instanceof Number ? ((Number) port).intValue() : 0, good instanceof String ? (String) good : null, Boolean.TRUE.equals(root.get("revoked")), ++generations, true);
    }

    private void save() throws IOException {
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("version", 1);
        root.put("device_name", pairing.deviceName);
        root.put("device_pin", pairing.devicePin);
        root.put("addresses", new ArrayList<Object>(pairing.addresses));
        root.put("last_port", pairing.lastPort);
        if (pairing.lastGoodAddress != null) root.put("last_good_address", pairing.lastGoodAddress);
        if (answeredAt > 0) root.put("last_answered", answeredAt);
        if (pairing.revoked) root.put("revoked", Boolean.TRUE);
        byte[] bytes = (Json.write(root) + "\n").getBytes(StandardCharsets.UTF_8);
        File temporary = new File(recordFile.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(temporary)) {
            out.write(bytes);
            out.getFD().sync();
        }
        Files.move(temporary.toPath(), recordFile.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
    }

    // --- small helpers -----------------------------------------------------------------------------------------

    private static List<String> addressesOf(Object value) {
        List<String> out = new ArrayList<>();
        if (value instanceof List) for (Object item : (List<?>) value) if (item instanceof String && Addresses.wellFormed((String) item)) out.add((String) item);
        return out;
    }

    private static String quote(String text) {
        return Json.write(text);
    }

    private static String encode(String text) {
        StringBuilder out = new StringBuilder();
        for (byte b : text.getBytes(StandardCharsets.UTF_8)) {
            char c = (char) (b & 0xff);
            if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.') out.append(c);
            else out.append('%').append(String.format(Locale.ROOT, "%02X", b & 0xff));
        }
        return out.toString();
    }

    private static String decode(String text) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '%') {
                if (i + 2 >= text.length() || !text.substring(i + 1, i + 3).matches("[0-9A-Fa-f]{2}")) throw new IOException("the pairing code is damaged");
                out.write(Integer.parseInt(text.substring(i + 1, i + 3), 16));
                i += 2;
            } else {
                out.write(c);
            }
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }
}
