package com.vokativ.phoneagent.authlab;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.BindException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLServerSocket;
import javax.net.ssl.SSLSocket;

/**
 * The front door the daily phone reaches (docs/PHONE_CLIENT.md section 2). A TLS 1.3 listener on the first free port of
 * 8771 to 8774, in front of the job server, which stays on 127.0.0.1 and unchanged:
 *
 * <pre>
 * phone --TLS 1.3, both sides prove a key--> PhoneListener --plain HTTP, 127.0.0.1--> JobServer
 *                                             holds the job token
 * </pre>
 *
 * A paired phone's request is checked against an allow-list of method and path, its Authorization header is replaced with the
 * job token, and the job server's reply is relayed as it comes (a /files archive of any size is never held in memory). The
 * token never leaves the app. Anything else is 404. The caller's identity is its pin, read from the handshake and looked up
 * before one request byte is read: unknown, missing or revoked gets 403 and a closed connection. The pin is looked up again
 * on every request, and unpairing closes that phone's open connections.
 *
 * A second backend (docs/ACP.md section 12): "/vm/v1/..." is relayed to agentd in the Terminal VM at 127.0.0.1:8765 with "/vm"
 * taken off and agentd's enrolled token as the bearer (see {@link VmUpstream}); without that token it answers 503 not_enrolled.
 * The ACP routes of section 4 are on both backends. A long-poll holds a handler up to 25 s, so the relay notices a phone that has
 * gone and lets go of its handler and the backend connection ({@link #relay}).
 *
 * While an offer is open (PairingStore) two more sockets are open: the QR's pairing port, which serves only the QR's route, and the short
 * code's port, which serves only its two routes and is the one the Pair screen advertises and shows (docs/PHONE_CLIENT.md section 3.1).
 *
 * Plain Java with an injected {@link Identity}, so the workstation tests run it. Anonymous classes, not lambdas: android.jar
 * has no LambdaMetafactory to compile them against. HTTP/1.0, one request per connection, like JobServer.
 */
final class PhoneListener {
    /** True in the app (Android's runtime calls itself "Dalvik", ART included); false on the workstation's JDK. */
    static final boolean ON_ANDROID = "Dalvik".equals(System.getProperty("java.vm.name"));
    /**
     * 32 handlers, not 16 (ACP milestone 1): a handler is held for the whole of a long-poll (25 s, docs/ACP.md section 5.2) and each
     * backend admits 8 at once, so 16 polls can run together and 16 handlers would leave none for a health check, a prompt or a
     * sign-in. The queue stays 16: a queued connection has not started its TLS handshake and the phone gives up after 3 s, so a
     * longer queue only holds sockets nobody waits for.
     */
    static final int MAX_HEAD = 16384, MAX_BODY = 8 << 20, HANDLERS = 32, QUEUE = 16, MAX_PAIR_BODY = 2048;
    static final long REQUEST_SECONDS = 60, FILES_SECONDS = 3600;
    /**
     * A file route (one file, or a tar of the task's files) is closed after this long without a byte relayed to the phone: a phone whose app is frozen in the background
     * keeps the kernel ACKing with a zero window, and the relay's blocking write would otherwise hold a handler (1 of {@link #HANDLERS}) and the backend's stream slot until
     * {@link #FILES_SECONDS}. The same number as JobServer.FILE_STALL_SECONDS (the host's own stall limit on the same stream; tests/PhoneAcpCheck.java asserts it).
     */
    static final long FILE_STALL_SECONDS = 60;
    /**
     * An import or a fork runs a one-shot adapter that replays a whole conversation: the backend's own worst case for it (the waits,
     * the answers and the stop, docs/ACP.md 6.7 and 6.8) stays below 180 s, so these two routes, and only these, get 180 s in total
     * and 180 s of backend silence; JobServer.LONG_OPERATION_SECONDS, PhoneLink.LOAD_READ_MILLIS and the workstation bridge's
     * LOAD_TIMEOUT (lab/client/phonelink.py) are the same number.
     */
    static final long LOAD_SECONDS = 180;
    /** How often a relay waiting for the backend looks whether the phone is still there (milliseconds). */
    private static final int PROBE_MILLIS = 250;
    private static final Pattern JOB_ID = Pattern.compile("/v1/jobs/[0-9a-f]{16}");
    private static final Pattern JOB_FILES = Pattern.compile("/v1/jobs/[0-9a-f]{16}/files");
    private static final Pattern JOB_CANCEL = Pattern.compile("/v1/jobs/[0-9a-f]{16}/cancel");
    private static final Pattern LOGIN_ID = Pattern.compile("/v1/logins/[0-9a-f]{16}");
    private static final Pattern ACCOUNT_LOGOUT = Pattern.compile("/v1/accounts/[a-z0-9-]{1,32}/logout");
    private static final Pattern LOGIN_ACT = Pattern.compile("/v1/logins/[0-9a-f]{16}/(input|cancel)");

    // --- the allow-list ----------------------------------------------------------------------------------------

    /**
     * One allowed route: a method, the whole path (matched in full, so nothing is decoded, normalised or trimmed), and the query
     * keys it takes with the pattern each value must match. {@code query == null} means any query is passed on (the routes of the
     * job API, as before the ACP routes were added); an empty map means none. Paths are written for the app backend ("/v1/...");
     * the Linux-mode backend ("/vm/v1/...") reaches the same table with "/vm" taken off, minus the {@code appOnly} routes.
     */
    private static final class Route {
        final String method;
        final Pattern path;
        final Map<String, Pattern> query;
        final boolean appOnly, files, loads;

        Route(String method, String path, boolean appOnly, boolean files, Map<String, Pattern> query) {
            this(method, path, appOnly, files, false, query);
        }

        Route(String method, String path, boolean appOnly, boolean files, boolean loads, Map<String, Pattern> query) {
            this.loads = loads;
            this.method = method;
            this.path = Pattern.compile(path);
            this.appOnly = appOnly;
            this.files = files;
            this.query = query;
        }

        /** True if {@code raw} (the text after the first '?', or null if there was none) is acceptable. */
        boolean queryOk(String raw) {
            if (query == null || raw == null) return true;
            if (raw.isEmpty()) return false; // a bare '?' on a route with a fixed query set is a malformed request
            Map<String, Boolean> seen = new HashMap<>();
            for (String pair : raw.split("&", -1)) {
                int equals = pair.indexOf('=');
                if (equals <= 0) return false;
                String key = pair.substring(0, equals), value = pair.substring(equals + 1);
                Pattern allowed = query.get(key);
                if (allowed == null || seen.put(key, true) != null || !allowed.matcher(value).matches()) return false; // unknown or repeated key
            }
            return true;
        }
    }

    private static final String ID = "[0-9a-f]{16}", ACP = "/v1/acp";
    private static final Pattern INTEGER = Pattern.compile("[0-9]{1,18}"), SECONDS = Pattern.compile("[0-9]{1,2}(\\.[0-9]{1,3})?"),
        TIME = Pattern.compile("[0-9]{1,12}(\\.[0-9]{1,9})?"), CLIENT = Pattern.compile("[A-Za-z0-9_-]{16,64}"),
        NAME = Pattern.compile("[a-z0-9_-]{1,40}"), STATE = Pattern.compile("[a-z_]{1,32}"), FLAG = Pattern.compile("[01]");
    /**
     * Query values of harness-sessions (docs/ACP.md 6.7): the cwd filter is an absolute path of printable ASCII (no "..", at most 1024 characters as sent) and the
     * cursor is the adapter's opaque token (at most 256). Besides the plain characters, a percent-escape of a printable character is taken (a space, "&", "#", a
     * non-reserved symbol), but not one that decodes to ".", "/" or "%" and no control character, so nothing can spell ".." or a second path.
     */
    private static final String ESCAPED = "%(?!2[eEfF5]|7[fF])[2-7][0-9A-Fa-f]";
    private static final Pattern CWD = Pattern.compile("(?!.*\\.\\.)(?=.{1,1024}$)/(?:[A-Za-z0-9._~@:,=+/-]|" + ESCAPED + ")*"),
        CURSOR = Pattern.compile("(?=.{1,256}$)(?:[A-Za-z0-9._~@:,=+/-]|" + ESCAPED + ")+");
    /**
     * The {@code path} of the file route: the strict UTF-8 percent-codec of AcpUri.query and nothing else, so only RFC 3986 unreserved characters and "%XX" (the door
     * decodes nothing, and "/" arrives as %2F). At most 1,024 bytes once decoded, 3 characters each at most. The host decodes it strictly and applies the path rules
     * (AcpWorkFiles.segments); a request that passes here and fails there is a plain 404. Possessive, so a long value costs no recursion.
     */
    private static final Pattern FILE_PATH = Pattern.compile("(?=.{1,3072}$)(?:[A-Za-z0-9._~-]++|%[0-9A-Fa-f]{2})++"), MEDIA = Pattern.compile("[0-9a-f]{64}");
    /** The file route's own path: its refusals are all one 404 with the host's body (docs/ACP.md section 4), so the door says no more than the host does. */
    private static final Pattern FILE_ROUTE = Pattern.compile(ACP + "/sessions/" + ID + "/(?:file|preview)");
    private static final List<Route> ROUTES = routes();

    private static Map<String, Pattern> query(Object... keyAndPattern) {
        Map<String, Pattern> out = new HashMap<>();
        for (int i = 0; i < keyAndPattern.length; i += 2) out.put((String) keyAndPattern[i], (Pattern) keyAndPattern[i + 1]);
        return out;
    }

    private static List<Route> routes() {
        List<Route> list = new ArrayList<>();
        // The job API and the sign-in routes: as they were. Any query is relayed (the job server ignores what it does not know).
        list.add(new Route("GET", "/v1/health", false, false, null));
        list.add(new Route("GET", "/v1/settings", false, false, null));
        list.add(new Route("GET", "/v1/accounts", true, false, null));
        list.add(new Route("GET", JOB_ID.pattern(), false, false, null));
        list.add(new Route("GET", JOB_FILES.pattern(), false, true, null));
        list.add(new Route("GET", LOGIN_ID.pattern(), true, false, null));
        list.add(new Route("POST", "/v1/jobs", false, false, null));
        list.add(new Route("POST", "/v1/settings", false, false, null));
        list.add(new Route("POST", "/v1/logins", true, false, null));
        list.add(new Route("POST", ACCOUNT_LOGOUT.pattern(), true, false, true, null)); // sign out of one agent on the spare device (docs/PHONE_CLIENT.md 5.5); app backend only, agentd answers 404
        list.add(new Route("POST", JOB_CANCEL.pattern(), false, false, null));
        list.add(new Route("POST", LOGIN_ACT.pattern(), true, false, null));
        // The ACP routes (docs/ACP.md section 4). Fixed query keys with a value pattern each; nothing else.
        list.add(new Route("GET", ACP + "/harnesses", false, false, query("refresh", FLAG, "probe", FLAG)));
        list.add(new Route("POST", ACP + "/sessions", false, false, query()));
        list.add(new Route("GET", ACP + "/harness-sessions", false, false, query("harness", NAME, "cwd", CWD, "cursor", CURSOR)));
        list.add(new Route("GET", ACP + "/importable", false, false, query()));
        list.add(new Route("POST", ACP + "/sessions/import", false, false, true, query()));
        list.add(new Route("POST", ACP + "/signins/check", false, false, query())); // Linux mode's sign-in check (D64): only agentd has it; the app backend answers 404
        list.add(new Route("GET", ACP + "/sessions", false, false, query("harness", NAME, "state", STATE, "limit", INTEGER, "before", TIME)));
        list.add(new Route("GET", ACP + "/sessions/" + ID, false, false, query()));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/events", false, false, query("after", INTEGER, "wait", SECONDS, "limit", INTEGER)));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/transcript", false, false, query("before", INTEGER, "limit", INTEGER)));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/files", false, true, query()));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/ls", false, false, query("changed_since", TIME, "generated", FLAG)));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/file", false, true, query("path", FILE_PATH, "media", MEDIA)));
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/preview", false, false, query("path", FILE_PATH))); // an HTML page of the folder as pictures made on this device (AcpPreview); same path grammar as the file route
        // The live view of the agent's browser page and the user's turn at it (docs/BROWSER.md); app backend only, so "/vm" answers 404. `since` is required by the host (400 without it); the door only checks shapes.
        list.add(new Route("GET", ACP + "/sessions/" + ID + "/browser/frame", true, false, query("since", INTEGER, "client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/browser/hold", true, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/browser/release", true, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/browser/input", true, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/files", false, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/attach", false, false, query()));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/rpc", false, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/close", false, false, query("client", CLIENT)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/delete", false, false, query("client", CLIENT, "if_empty", FLAG)));
        list.add(new Route("POST", ACP + "/sessions/" + ID + "/fork", false, false, true, query("client", CLIENT)));
        return list;
    }

    /** What the listener needs from the app: the job server's port, its token, and the name and addresses to tell phones. */
    interface Upstream {
        /** The port of the job server on 127.0.0.1. */
        int port();

        /** The job token, or null if there is none. Read on each request, never kept, never logged. */
        String token();

        /** The device's name, shown to the phone. */
        String deviceName();

        /** The device's own addresses, for the phone to try (Tailscale first). */
        List<String> addresses();

        /**
         * This device's own Tailscale, for the phone's outage sentence (25 November 2026): {@code "on"} (a VPN carries a Tailscale address),
         * {@code "off"} (the app is installed, no VPN carries one: switched off, signed out, or another VPN is on) or {@code "not_installed"};
         * null when the device cannot tell. The default is null, so an upstream that does not know leaves the field out.
         */
        default String tailscale() { return null; }
    }

    /**
     * The second backend, agentd in the Terminal VM (docs/ACP.md section 12): "/vm/v1/..." goes to it with "/vm" taken off. The token
     * is the one agentd issued to this app at enrollment; like the job token it is read on each request and never kept, logged or sent
     * to the phone. Without a token (never enrolled, or forgotten) every "/vm/..." request is answered 503 "not_enrolled".
     */
    interface VmUpstream {
        /** The port of agentd on 127.0.0.1 (the Terminal app's forwarder publishes it on 8765). */
        int port();

        /** agentd's token for this app, or null if the app is not enrolled. */
        String token();
    }

    private final Identity identity;
    private final PairingStore store;
    private final Upstream upstream;
    private final int[] ports;
    private final Object lock = new Object();
    private final ThreadPoolExecutor handlers = new ThreadPoolExecutor(HANDLERS, HANDLERS, 60, TimeUnit.SECONDS,
        new ArrayBlockingQueue<Runnable>(QUEUE), daemon("phone-listener"));
    private final ScheduledExecutorService watchdog = Executors.newSingleThreadScheduledExecutor(daemon("phone-listener-watchdog"));
    private final Map<String, List<Socket>> open = new HashMap<>(); // pin -> that phone's open sockets
    private SSLContext context;
    private ServerSocket main, pairing, codePairing; // pairing: the QR's port; codePairing: the short code's
    private long offerGeneration; // the offer the two pairing sockets belong to
    /** For tests only: the next pairing that succeeds is stored, then its connection is cut before the reply (a reply lost on the way). */
    volatile boolean dropNextPairedReply;
    /** For tests only: runs on the connection's thread once a pairing that succeeded is stored, before the device answers it (a slow network: the test holds the answer as long as it needs). null in the app. */
    volatile Runnable beforePairedReply;
    private static final int MAIN = 0, QR = 1, CODE = 2; // which socket a connection came in on
    private volatile boolean stopped;
    /** How long the relay waits for the job server's next bytes. 60 s; a test sets it short to reach the stalled-reply path. */
    volatile int upstreamTimeoutMillis = 60_000;
    /** The total request limit, and the two limits of an import or a fork (total and backend silence). A test sets them short. */
    volatile long requestMillis = REQUEST_SECONDS * 1000, loadMillis = LOAD_SECONDS * 1000;
    /** The stall limit and the overall cap of a file route (see {@link StallGuard}). A test sets them short. */
    volatile long fileStallMillis = FILE_STALL_SECONDS * 1000, fileCapMillis = FILES_SECONDS * 1000;
    private volatile VmUpstream vmUpstream;
    private volatile BooleanSupplier linuxSupported;
    private String failure;

    /** Sets the Linux-mode backend; null (the default) means "/vm/..." answers 503 not_enrolled. */
    void setVmUpstream(VmUpstream vm) { this.vmUpstream = vm; }

    /**
     * Whether this device can run Linux mode (LinuxCapability is SUPPORTED); null (the default) means no. Asked on each info request on
     * a handler thread, where it may take a moment (the caller caches the answer).
     */
    void setLinuxSupported(BooleanSupplier supported) { this.linuxSupported = supported; }

    /** Handlers running a connection now (for tests and the service status). */
    int activeHandlers() { return handlers.getActiveCount(); }

    PhoneListener(Identity identity, PairingStore store, Upstream upstream) { this(identity, store, upstream, Wire.PORTS); }

    /** For tests: another port list (0 asks the system for a free one). */
    PhoneListener(Identity identity, PairingStore store, Upstream upstream, int[] ports) {
        this.identity = identity;
        this.store = store;
        this.upstream = upstream;
        this.ports = ports.clone();
    }

    // --- lifecycle ---------------------------------------------------------------------------------------------

    /**
     * Binds the first free port (the one bound last time first) and starts serving; returns the port. Throws, with nothing
     * bound and {@link #failure()} set, if every port is taken. Never falls back to a random port: a phone could not find it.
     */
    synchronized int start() throws IOException {
        if (main != null) return main.getLocalPort();
        context = Tls.server(identity);
        List<Integer> order = new ArrayList<>();
        int last = store.lastPort();
        for (int port : ports) if (port == last) order.add(port);
        for (int port : ports) if (port != last) order.add(port);
        IOException lastError = null;
        for (int port : order) {
            try {
                main = bind(port);
                break;
            } catch (BindException taken) {
                lastError = taken;
            }
        }
        if (main == null) {
            failure = "listener_failed: every connection port is in use";
            throw new IOException(failure, lastError);
        }
        failure = null;
        try { store.setLastPort(main.getLocalPort()); } catch (IOException ignored) { } // only a hint for the next start
        final ServerSocket socket = main;
        daemon("phone-listener-accept").newThread(new Runnable() { @Override public void run() { accept(socket, MAIN, 0); } }).start();
        return main.getLocalPort();
    }

    /** The reason the listener is not running, or null. */
    synchronized String failure() { return failure; }

    synchronized int port() { return main == null ? 0 : main.getLocalPort(); }

    /** Stops serving: closes both sockets and every open connection. */
    synchronized void stop() {
        stopped = true;
        closeQuietly(main);
        closeQuietly(pairing);
        closeQuietly(codePairing);
        main = null;
        pairing = null;
        codePairing = null;
        closeAll(null, null);
        handlers.shutdownNow();
        watchdog.shutdownNow();
    }

    /**
     * Opens a pairing offer and its two ports: the QR's and the short code's. Replaces any open offer. The ports close when the offer is
     * used or expires, and on {@link #closeOffer}. A connection either port accepted serves only this offer (review of #162): after "Get a
     * new code" an old connection is answered as if no offer were open.
     */
    synchronized Pairing openOffer() throws IOException {
        if (main == null) throw new IOException("the listener is not running");
        closeSockets();
        PairingStore.Offer offer = store.open();
        final long generation = offer.generation;
        final ServerSocket qr = bind(0);
        final ServerSocket code;
        try {
            code = bind(0);
        } catch (IOException noSecond) {
            closeQuietly(qr);
            store.close();
            throw noSecond;
        }
        pairing = qr;
        codePairing = code;
        offerGeneration = generation;
        daemon("phone-listener-pairing").newThread(new Runnable() { @Override public void run() { accept(qr, QR, generation); } }).start();
        daemon("phone-listener-code").newThread(new Runnable() { @Override public void run() { accept(code, CODE, generation); } }).start();
        // The ports are open only while the offer is (review F5): when the five minutes are up they are closed. The task is tied to this
        // offer, so it never closes a later offer's.
        try {
            watchdog.schedule(new Runnable() { @Override public void run() { closeOffer(generation); } }, store.offerMillis(), TimeUnit.MILLISECONDS);
        } catch (RejectedExecutionException stopped) { // the listener was stopped: stop() closes the sockets
        }
        return new Pairing(offer, qr.getLocalPort(), code.getLocalPort());
    }

    /** Ends the offer {@code generation} and closes its ports if it is still the open one; a newer offer is left alone. */
    private synchronized void closeOffer(long generation) {
        if (generation != offerGeneration) return;
        store.close();
        closeSockets();
    }

    synchronized void closeOffer() {
        store.close();
        closeSockets();
    }

    private void closeSockets() {
        closeQuietly(pairing);
        closeQuietly(codePairing);
        pairing = null;
        codePairing = null;
    }

    /** An open offer and the ports it is served on: {@code port} the QR's, {@code codePort} the short code's. */
    static final class Pairing {
        final PairingStore.Offer offer;
        final int port, codePort;

        Pairing(PairingStore.Offer offer, int port, int codePort) { this.offer = offer; this.port = port; this.codePort = codePort; }
    }

    /** Removes a phone and closes its open connections; its next request, on any connection, is refused. */
    boolean unpair(String id) throws IOException {
        String pin = null;
        for (PairingStore.Phone phone : store.phones()) if (phone.id.equals(id)) pin = phone.pin;
        boolean removed = store.unpair(id);
        if (pin != null) closeAll(pin, null);
        return removed;
    }

    /** The one revocation path of a phone that unpairs itself: removes its pin, then closes every connection of it but {@code keep}. */
    private void revoke(String pin, Socket keep) throws IOException {
        for (PairingStore.Phone phone : store.phones()) {
            if (phone.pin.equals(pin)) { store.unpair(phone.id); break; }
        }
        closeAll(pin, keep);
    }

    /**
     * Forgets every phone and closes every connection: "Reset pairing". The listener's own key is kept, so this is not a new device
     * identity: a compromised listener key stays compromised. Replacing the key (stop, delete the Keystore key, start again) is
     * proposed and not built (PHONE_CLIENT.md section 3; HARDENING_BACKLOG.md section 23, F7).
     */
    void resetPairing() throws IOException {
        store.reset();
        closeAll(null, null);
    }

    private ServerSocket bind(int port) throws IOException {
        SSLServerSocket socket = (SSLServerSocket) context.getServerSocketFactory().createServerSocket();
        try {
            socket.setReuseAddress(true);
            socket.setEnabledProtocols(new String[] {Tls.PROTOCOL});
            socket.setWantClientAuth(true);
            socket.bind(new InetSocketAddress((InetAddress) null, port), 50);
        } catch (IOException error) {
            closeQuietly(socket);
            throw error;
        }
        return socket;
    }

    // --- serving -----------------------------------------------------------------------------------------------

    private void accept(final ServerSocket socket, final int door, final long generation) {
        while (!stopped) {
            final Socket client;
            try {
                client = socket.accept();
            } catch (IOException error) {
                if (socket.isClosed()) return;
                continue;
            }
            try {
                handlers.execute(new Runnable() { @Override public void run() { serve((SSLSocket) client, door, generation); } });
            } catch (RejectedExecutionException busy) {
                closeQuietly(client);
            }
        }
    }

    private void serve(SSLSocket client, int door, long generation) {
        ScheduledFuture<?>[] deadline = {watchdog.schedule(closer(client), requestMillis, TimeUnit.MILLISECONDS)};
        String pin = null;
        OutputStream out = null;
        try {
            client.setSoTimeout(30_000);
            client.startHandshake(); // before this returns the peer has signed with its key, or the handshake failed
            pin = Tls.peerPin(client.getSession());
            InputStream in = new BufferedInputStream(client.getInputStream());
            out = new BufferedOutputStream(client.getOutputStream(), 65536);
            if (door != MAIN) {
                logConnection(client, door, pin, "pairing");
                pair(in, out, pin, door, generation);
            } else {
                // The check that matters: before one request byte is read.
                if (!store.isPaired(pin)) {
                    logConnection(client, MAIN, pin, "refused");
                    reply(out, 403, error("this phone is not paired"));
                } else {
                    logConnection(client, MAIN, pin, "ok");
                    track(pin, client);
                    handle(in, out, client, deadline, pin);
                }
            }
            out.flush();
            // On the JDK only (the workstation test host): the end of a whole reply is a close_notify of its own. Without it the JDK closes a
            // TLS 1.3 socket with a user_canceled alert first, and Android 10's TLS stack fails the phone's read of a reply with no length (a
            // file download) on it (22 November 2026). Never on Android: Conscrypt's shutdownOutput can send the TCP FIN before close_notify
            // (review of #147), so there the ordinary close below stays the end of the reply.
            if (!ON_ANDROID) try { client.shutdownOutput(); } catch (IOException | UnsupportedOperationException noHalfClose) { }
        } catch (Throwable ignored) { // closed below; nothing to tell the other side
            // What was already written still goes to the phone, then the connection is cut: a reply that started and then broke
            // reaches the phone as a short reply (which it refuses), not as nothing, and with no second status line (review F9).
            if (out != null) try { out.flush(); } catch (IOException cannotWrite) { }
        } finally {
            deadline[0].cancel(false);
            if (pin != null) untrack(pin, client);
            closeQuietly(client);
        }
    }

    /** Where the listener writes its one line per phone connection (the app writes it to logcat); null writes nothing. */
    interface Log {
        void line(String text);
    }

    private volatile Log log;

    void setLog(Log log) { this.log = log; }

    /**
     * Told when a pairing has completed (a repeat pairing by a phone already on the list too): the Pair screen ends on it. Called on a listener thread.
     * {@code offer} is the generation of the offer that was used (PairingStore.Offer.generation): a completion of an earlier offer that arrives after
     * "Get a new code" is not the new code's, and the screen keeps the new code up (review of #162).
     */
    interface Paired {
        void paired(String phoneName, long offer);
    }

    private volatile Paired onPaired;

    void setOnPaired(Paired watcher) { onPaired = watcher; }

    /** The name the store holds for the phone of this pin; empty if it is gone again. */
    private String pairedName(String pin) {
        for (PairingStore.Phone phone : store.phones()) if (phone.pin.equals(pin)) return phone.name;
        return "";
    }

    /** A phone's "last contact": a successful, authenticated exchange. The store writes it at most once a minute; a failure never touches the request. */
    private void noteContact(String pin) {
        try { store.noteContact(pin); } catch (RuntimeException ignored) { }
    }

    /**
     * One line per phone connection, with the address it came in on (the owner's 27 October 2026 away test could not show which
     * address a request used). Every request is its own connection (HTTP/1.0), so this is one line per request. It is written once the
     * handshake has passed, so a connection that fails TLS (a port scan, a client with another expected key) writes none. Fields:
     * {@code door} main, pairing (the QR's port) or code (the short code's); {@code phone} the paired phone's id (the first 16 hex of its pin's hash), {@code unknown} for a key not
     * paired, {@code none} for a client with no certificate; {@code result} ok, refused or pairing; {@code from} the phone's address;
     * {@code on} this device's address and port the connection came in on, and {@code kind} which sort that address is: tailscale
     * (100.64.0.0/10), lan (private ranges), loopback, other. Nothing else: no name (a phone chooses it), no path, no token, no pin.
     */
    private void logConnection(SSLSocket client, int door, String pin, String result) {
        Log sink = log;
        if (sink == null) return;
        try {
            String phone = pin == null ? "none" : store.isPaired(pin) ? PairingStore.idOf(pin) : "unknown";
            java.net.InetAddress local = client.getLocalAddress(), remote = client.getInetAddress();
            String on = local == null ? "unknown" : local.getHostAddress();
            Addresses.Kind sort = local == null ? null : Addresses.kind(on);
            String kind = local != null && local.isLoopbackAddress() ? "loopback" : sort == null ? "other" : sort.name().toLowerCase(Locale.ROOT);
            sink.line("phone connection door=" + (door == QR ? "pairing" : door == CODE ? "code" : "main") + " phone=" + phone + " result=" + result
                + " from=" + (remote == null ? "unknown" : remote.getHostAddress()) + " on=" + on + ":" + client.getLocalPort() + " kind=" + kind);
        } catch (RuntimeException unwritable) { // a log line never stops a connection
        }
    }

    /**
     * The pairing routes and nothing else: on the QR's port POST /gw/v1/pair {"code": ..., "name": ...}; on the short code's port its two
     * requests, POST /gw/v1/pair/code/begin {"x": ...} and /gw/v1/pair/code/finish {"session": ..., "confirm": ..., "name": ...}
     * (docs/PHONE_CLIENT.md section 3.1). A route on the other door is 404, so the advertised port cannot spend the QR's tries (review of #162).
     */
    private void pair(InputStream in, OutputStream out, String pin, int door, long generation) throws IOException {
        Request request = readRequest(in, MAX_PAIR_BODY);
        if (request == null) { reply(out, 400, error("malformed request")); return; }
        boolean qr = door == QR && request.path.equals(Wire.PAIR_PATH);
        boolean begin = door == CODE && request.path.equals(Wire.BEGIN_PATH), finish = door == CODE && request.path.equals(Wire.FINISH_PATH);
        if (!request.method.equals("POST") || !(qr || begin || finish)) { reply(out, 404, error("not found")); return; }
        Object body;
        try {
            body = Json.parse(new String(request.body, StandardCharsets.UTF_8));
        } catch (IllegalArgumentException bad) {
            reply(out, 400, error("the body must be JSON")); return;
        }
        if (!(body instanceof Map)) { reply(out, 400, error("the body must be a JSON object")); return; }
        Map<?, ?> fields = (Map<?, ?>) body;
        if (begin) { beginShort(out, fields, pin, generation); return; }
        if (finish) { finishShort(out, fields, pin, generation); return; }
        Object code = fields.get("code"), name = fields.get("name");
        PairingStore.Result result = store.pair(generation, code instanceof String ? (String) code : null, name instanceof String ? (String) name : null, pin);
        if (result == PairingStore.Result.PAIRED) {
            paired(out, pin, generation);
        } else if (result == PairingStore.Result.BAD_CODE) {
            reply(out, 401, error("wrong code"));
            if (!store.offerOpen(generation)) closeOffer(generation); // the fifth wrong code voids the QR; the offer ends if nothing else is left
        } else if (result == PairingStore.Result.NO_OFFER) {
            reply(out, 401, error("no pairing is open"));
        } else if (result == PairingStore.Result.FULL) {
            reply(out, 409, error("too many phones are paired"));
        } else {
            reply(out, 400, error("malformed request"));
        }
    }

    /** The answer to a pairing that succeeded, on either path, then the end of the offer and the Pair screen's signal. */
    private void paired(OutputStream out, String pin, long generation) throws IOException {
        if (dropNextPairedReply) { // tests only
            dropNextPairedReply = false;
            closeOffer(generation);
            Paired watcher = onPaired;
            if (watcher != null) watcher.paired(pairedName(pin), generation);
            throw new IOException("the reply was dropped for a test");
        }
        Runnable hold = beforePairedReply; // tests only
        if (hold != null) hold.run();
        Map<String, Object> answer = new LinkedHashMap<>();
        answer.put("paired", true);
        answer.put("device_name", upstream.deviceName());
        answer.put("addresses", upstream.addresses());
        answer.put("port", port());
        reply(out, 200, answer);
        closeOffer(generation);
        Paired watcher = onPaired;
        if (watcher != null) watcher.paired(pairedName(pin), generation); // the Pair screen's end state, also for a phone that was already on the list
    }

    /** Step 1 of the short code: the phone's SPAKE2 message in, the device's message and its confirmation out. */
    private void beginShort(OutputStream out, Map<?, ?> fields, String pin, long generation) throws IOException {
        byte[] message = hex(fields.get("x"), 65);
        if (message == null) { reply(out, 400, error("malformed request")); return; }
        PairingStore.Begin begun = store.beginShort(generation, identity.pin(), pin, message);
        if (begun.result == PairingStore.Result.BEGUN) {
            Map<String, Object> answer = new LinkedHashMap<>();
            answer.put("session", begun.session);
            answer.put("y", Spake2.toHex(begun.message));
            answer.put("confirm", Spake2.toHex(begun.confirm));
            reply(out, 200, answer);
        } else if (begun.result == PairingStore.Result.USED_UP) {
            reply(out, 429, error("too many tries with this code"));
        } else if (begun.result == PairingStore.Result.NO_OFFER) {
            reply(out, 401, error("no pairing is open"));
        } else {
            reply(out, 400, error("malformed request"));
        }
        if (!store.offerOpen(generation)) closeOffer(generation);
    }

    /** Step 2 of the short code: the phone's confirmation and its name in; the same answer as the QR's when it is right. */
    private void finishShort(OutputStream out, Map<?, ?> fields, String pin, long generation) throws IOException {
        Object session = fields.get("session"), name = fields.get("name");
        byte[] confirm = hex(fields.get("confirm"), 32);
        PairingStore.Result result = store.finishShort(generation, session instanceof String ? (String) session : null, pin, confirm, name instanceof String ? (String) name : null);
        if (result == PairingStore.Result.PAIRED) {
            paired(out, pin, generation);
        } else if (result == PairingStore.Result.BAD_CODE) {
            reply(out, 401, error("wrong code"));
            if (!store.offerOpen(generation)) closeOffer(generation);
        } else if (result == PairingStore.Result.NO_OFFER) {
            reply(out, 401, error("no pairing is open"));
        } else if (result == PairingStore.Result.FULL) {
            reply(out, 409, error("too many phones are paired"));
        } else {
            reply(out, 400, error("malformed request"));
        }
    }

    /** {@code value} as {@code length} bytes if it is a string of exactly that many hex pairs, else null. */
    private static byte[] hex(Object value, int length) {
        if (!(value instanceof String) || ((String) value).length() != 2 * length || !((String) value).matches("[0-9a-f]+")) return null;
        return Spake2.fromHex((String) value);
    }

    /** One request from a paired phone. */
    private void handle(InputStream in, OutputStream out, SSLSocket client, ScheduledFuture<?>[] deadline, String pin) throws IOException {
        Request request = readRequest(in, MAX_BODY);
        if (request == null) { reply(out, 400, error("malformed request")); return; }
        // Checked again, so a phone unpaired while this connection was open cannot send a request on it.
        if (!store.isPaired(pin)) { reply(out, 403, error("this phone is not paired")); return; }
        String method = request.method, path = request.path;
        if (method.equals("GET") && path.equals("/gw/v1/info")) { reply(out, 200, info()); noteContact(pin); return; }
        if (method.equals("POST") && path.equals("/gw/v1/unpair")) {
            // The phone removes itself. Through the same path as the device's own button (review F3): every other connection
            // of this phone is cut, and this one stays open until its reply is written.
            revoke(pin, client);
            reply(out, 200, ok());
            return;
        }
        Route route = route(method, path, request.query);
        if (route == null) { reply(out, 404, FILE_ROUTE.matcher(isVm(path) ? path.substring(3) : path).matches() ? error("not found", "not_found") : error("not found")); return; } // the host's own body for the file route
        boolean vm = isVm(path);
        int port;
        String token, target = request.target;
        if (vm) {
            // Checked after the allow-list, so a route that does not exist is 404 whether or not the app is enrolled.
            VmUpstream backend = vmUpstream;
            token = backend == null ? null : backend.token();
            if (token == null || !validToken(token)) { reply(out, 503, error("linux mode is not enrolled", "not_enrolled")); return; }
            port = backend.port();
            target = target.substring(3); // "/vm/v1/..." is "/v1/..." on agentd
        } else {
            token = upstream.token();
            if (token == null || token.isEmpty()) { reply(out, 503, error("the job server has no token")); return; }
            port = upstream.port();
        }
        OutputStream relayed = out;
        if (route.files) {
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(cutter(client), fileCapMillis, TimeUnit.MILLISECONDS); // the overall cap, from now; the first byte relayed puts the stall timer in its place
            relayed = new StallGuard(out, client, deadline, fileCapMillis);
        }
        if (route.loads) {
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(closer(client), loadMillis, TimeUnit.MILLISECONDS);
        }
        if (relay(request, vm, port, token, target, in, client, relayed, route.loads ? loadMillis : upstreamTimeoutMillis)) noteContact(pin); // the backend answered: an authenticated exchange
    }

    /**
     * The output of a file route: every write that completes pushes the stall deadline out again (at most once a second, so a fast stream costs no more than 60 cancelled timers
     * at a time), and a phone that stops reading loses its connection after {@link #fileStallMillis} without a byte moved. The overall cap ({@link #fileCapMillis}) stays the
     * limit of a transfer that keeps moving: no deadline is ever set past it. Until the first byte moves the connection is on the cap alone, and the relay's silence limit
     * ({@link #upstreamTimeoutMillis}) ends a reply that never starts, as before. A write into the 64 KiB buffer counts as moved; the buffer is full a moment later and the
     * next write blocks, so a stopped phone is found within the limit plus the second.
     */
    private final class StallGuard extends FilterOutputStream {
        private final SSLSocket client;
        private final ScheduledFuture<?>[] deadline; // the connection's one deadline, shared with serve(), which cancels the last one set
        private final long end; // the overall cap, as a System.nanoTime() value
        private long armed;
        private boolean started;

        StallGuard(OutputStream out, SSLSocket client, ScheduledFuture<?>[] deadline, long capMillis) {
            super(out);
            this.client = client;
            this.deadline = deadline;
            this.end = System.nanoTime() + capMillis * 1_000_000L;
        }

        @Override public void write(int b) throws IOException { out.write(b); moved(); }

        @Override public void write(byte[] buffer, int offset, int length) throws IOException { out.write(buffer, offset, length); moved(); }

        private void moved() {
            long now = System.nanoTime();
            if (started && now - armed < 1_000_000_000L) return;
            started = true;
            armed = now;
            long delay = Math.max(0, Math.min(fileStallMillis * 1_000_000L, end - now));
            deadline[0].cancel(false);
            deadline[0] = watchdog.schedule(cutter(client), delay, TimeUnit.NANOSECONDS);
        }
    }

    /** True if {@code path} belongs to the Linux-mode backend. */
    private static boolean isVm(String path) { return path.startsWith("/vm/"); }

    /** A token goes into a header line: printable ASCII only, no space, so no line break can ride in with it. */
    private static boolean validToken(String token) {
        if (token.isEmpty() || token.length() > 4096) return false;
        for (int i = 0; i < token.length(); i++) if (token.charAt(i) < 0x21 || token.charAt(i) > 0x7e) return false;
        return true;
    }

    /**
     * The allow-list of section 2.1 and docs/ACP.md section 4: nothing else reaches a backend. {@code path} is the path without its
     * query, as sent: "/v1/..." for the app's job server, "/vm/v1/..." for agentd. test-shell stays test-mode only, as there.
     */
    static boolean allowed(String method, String path) { return route(method, path, null) != null; }

    /** As {@link #allowed(String, String)}, with the text after the '?' (null if the target had none) held to the route's query keys. */
    static boolean allowed(String method, String path, String query) { return route(method, path, query) != null; }

    /**
     * The route a request matches, or null. The patterns do not overlap, so the first whose path matches decides, and a bad query
     * on it is a refusal, not a reason to try another. The path is matched exactly: no decoding, no normalising, no trailing slash,
     * no case folding; whatever does not match is refused.
     */
    private static Route route(String method, String path, String query) {
        if (method == null || path == null) return null;
        boolean vm = isVm(path);
        String backendPath = vm ? path.substring(3) : path;
        for (Route route : ROUTES) {
            if (!route.method.equals(method) || (vm && route.appOnly)) continue;
            if (route.path.matcher(backendPath).matches()) return route.queryOk(query) ? route : null;
        }
        return null;
    }

    /**
     * Sends the request to a backend with its token and copies the reply back as it arrives. The backend is the job server (port,
     * job token) or agentd (port, enrolled token); only the target differs ("/vm" taken off for agentd).
     *
     * While it waits for the backend it looks every {@value #PROBE_MILLIS} ms whether the phone is still there: a long-poll
     * (docs/ACP.md section 5.2) holds this handler for up to 25 s, and a phone that has gone must not keep a handler and a backend
     * connection for that long.
     */
    private boolean relay(Request request, boolean vm, int port, String token, String target, InputStream in, SSLSocket client, OutputStream out, long silenceMillis) throws IOException {
        boolean started = false; // set once the first byte of the backend's reply has been written to the phone
        try (Socket up = new Socket()) {
            up.connect(new InetSocketAddress(InetAddress.getByAddress(new byte[] {127, 0, 0, 1}), port), 5000);
            up.setSoTimeout(PROBE_MILLIS);
            OutputStream to = up.getOutputStream();
            StringBuilder head = new StringBuilder();
            head.append(request.method).append(' ').append(target).append(" HTTP/1.0\r\n");
            head.append("Authorization: Bearer ").append(token).append("\r\n");
            if (request.contentType != null) head.append("Content-Type: ").append(request.contentType).append("\r\n");
            if (request.idempotencyKey != null) head.append("Idempotency-Key: ").append(request.idempotencyKey).append("\r\n");
            head.append("Content-Length: ").append(request.body.length).append("\r\nConnection: close\r\n\r\n");
            to.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            to.write(request.body);
            to.flush();
            InputStream from = up.getInputStream();
            byte[] buffer = new byte[16384];
            long lastBytes = System.nanoTime();
            while (true) {
                int n;
                try {
                    n = from.read(buffer);
                } catch (java.net.SocketTimeoutException quiet) {
                    if (System.nanoTime() - lastBytes >= silenceMillis * 1_000_000L) throw quiet;
                    if (phoneGone(client, in)) return false; // closing "up" frees the backend's side as well
                    continue;
                }
                if (n <= 0) break;
                out.write(buffer, 0, n);
                started = true;
                lastBytes = System.nanoTime();
            }
        } catch (IOException failed) {
            // A 502 only while nothing of the backend's reply has gone to the phone (review F9). After the first byte the status
            // line is already sent: a second one would sit inside the first reply's body, so the stream is cut instead and the phone
            // sees a short reply, which PhoneLink refuses when it is shorter than its Content-Length.
            if (!started && (failed instanceof java.net.ConnectException || failed instanceof java.net.SocketTimeoutException)) {
                if (vm) reply(out, 502, error("linux mode did not answer", "upstream_unreachable"));
                else reply(out, 502, error("the job server did not answer"));
                return false;
            } else {
                throw failed;
            }
        }
        return started;
    }

    /**
     * True if the phone has closed or reset its side of the connection. The request has been read in full and a phone sends nothing
     * after it (HTTP/1.0, one request per connection), so a read that returns end-of-stream or fails means it is gone; a read that
     * times out means it is waiting for the answer. Whatever a phone should send in that time is read and dropped.
     */
    private static boolean phoneGone(SSLSocket client, InputStream in) {
        try {
            int before = client.getSoTimeout();
            client.setSoTimeout(1);
            try {
                return in.read() < 0;
            } finally {
                client.setSoTimeout(before);
            }
        } catch (java.net.SocketTimeoutException waiting) {
            return false;
        } catch (IOException gone) {
            return true;
        }
    }

    // --- requests and replies ----------------------------------------------------------------------------------

    private static final class Request {
        String method, target, path, query, contentType, idempotencyKey;
        byte[] body = new byte[0];
    }

    /** Parses one request, or returns null if malformed, over MAX_HEAD, or with a body that is chunked or too large. */
    private static Request readRequest(InputStream in, int maxBody) throws IOException {
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        int matched = 0, b;
        while (matched < 4 && (b = in.read()) >= 0) {
            if (head.size() >= MAX_HEAD) return null;
            head.write(b);
            matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0;
        }
        if (matched < 4) return null;
        byte[] bytes = head.toByteArray();
        String[] lines = new String(bytes, 0, bytes.length - 4, StandardCharsets.ISO_8859_1).split("\r\n");
        String[] first = lines[0].split(" ");
        if (first.length != 3 || !first[2].startsWith("HTTP/1.")) return null;
        Request request = new Request();
        request.method = first[0];
        request.target = first[1];
        if (!request.target.startsWith("/")) return null;
        // Printable ASCII only: a bare CR or LF, a NUL or any other control or non-ASCII byte in the target would be copied into the
        // request line sent to a backend. The ACP routes then hold the query to fixed keys and value shapes (Route.queryOk).
        for (int i = 0; i < request.target.length(); i++) if (request.target.charAt(i) < 0x21 || request.target.charAt(i) > 0x7e) return null;
        int question = request.target.indexOf('?');
        request.path = question < 0 ? request.target : request.target.substring(0, question);
        request.query = question < 0 ? null : request.target.substring(question + 1);
        Map<String, String> headers = new HashMap<>();
        for (int i = 1; i < lines.length; i++) {
            int colon = lines[i].indexOf(':');
            if (colon <= 0) return null;
            String name = lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT), value = lines[i].substring(colon + 1).trim();
            headers.put(name, headers.containsKey(name) ? null : value); // a repeated header is ambiguous
        }
        if (headers.containsKey("transfer-encoding")) return null;
        String declared = headers.containsKey("content-length") ? headers.get("content-length") : "0";
        if (declared == null || !declared.matches("[0-9]{1,10}") || Long.parseLong(declared) > maxBody) return null;
        request.contentType = headers.get("content-type");
        if (request.contentType != null && !headerValueOk(request.contentType)) return null; // a bare CR or LF would add a header line upstream
        // The key of docs/PHONE_CLIENT.md section 4, passed through so a retry through this door keeps its identity (review F2).
        // A repeated header is ambiguous and a malformed value could carry a line break upstream: both refuse the request, never
        // drop the key, because dropping it would turn a retry into a second job.
        if (headers.containsKey("idempotency-key")) {
            String key = headers.get("idempotency-key");
            if (key == null) return null;
            if (key.length() >= 2 && key.startsWith("\"") && key.endsWith("\"")) key = key.substring(1, key.length() - 1);
            if (!key.matches("[A-Za-z0-9_-]{16,64}")) return null;
            request.idempotencyKey = key;
        }
        // Grown as the bytes arrive, not allocated at the declared size: with 32 handlers, 32 requests that claim 8 MiB and send
        // nothing would otherwise hold 256 MiB of heap.
        int length = Integer.parseInt(declared);
        byte[] body = new byte[Math.min(length, 65536)];
        int read = 0, n;
        while (read < length) {
            if (read == body.length) body = java.util.Arrays.copyOf(body, (int) Math.min((long) length, body.length * 2L));
            if ((n = in.read(body, read, body.length - read)) <= 0) return null;
            read += n;
        }
        request.body = body;
        return request;
    }

    /** A value that is copied into a header line of the relayed request: printable ASCII (and tab) only, so no line break of any kind can ride in with it. */
    private static boolean headerValueOk(String value) {
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if ((c < 0x20 && c != '\t') || c > 0x7e) return false;
        }
        return true;
    }

    private Map<String, Object> info() {
        Map<String, Object> info = new LinkedHashMap<>();
        info.put("device_name", upstream.deviceName());
        info.put("addresses", upstream.addresses());
        info.put("port", port());
        String tailscale = upstream.tailscale(); // added after the fields above, which stay as they were; an older phone ignores it
        if ("on".equals(tailscale) || "off".equals(tailscale) || "not_installed".equals(tailscale)) info.put("tailscale", tailscale);
        // Which backends this device offers (docs/ACP.md section 12). Added after the fields above, which stay as they were; a client
        // that does not know "backends" ignores it. "enrolled" is whether agentd's token is on file, not whether agentd answers.
        List<Object> backends = new ArrayList<>();
        Map<String, Object> app = new LinkedHashMap<>();
        app.put("id", "app");
        app.put("prefix", "/v1");
        backends.add(app);
        // Linux mode is listed only when this device has said it can run it (docs/ACP.md section 12): "supported": true is the
        // phone's whole reason to show anything about Linux mode. Not supported, or not known to be: no "vm" entry at all.
        BooleanSupplier linux = linuxSupported;
        if (linux != null && linux.getAsBoolean()) {
            Map<String, Object> vm = new LinkedHashMap<>();
            VmUpstream backend = vmUpstream;
            String token = backend == null ? null : backend.token();
            vm.put("id", "vm");
            vm.put("prefix", "/vm/v1");
            vm.put("supported", true);
            vm.put("enrolled", token != null && validToken(token));
            backends.add(vm);
        }
        info.put("backends", backends);
        return info;
    }

    private static Map<String, Object> error(String message, String code) {
        Map<String, Object> out = error(message);
        out.put("code", code);
        return out;
    }

    private static Map<String, Object> error(String message) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("error", message);
        return out;
    }

    private static Map<String, Object> ok() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true);
        return out;
    }

    private static void reply(OutputStream out, int status, Object body) throws IOException {
        byte[] data = Json.write(body).getBytes(StandardCharsets.UTF_8);
        out.write(("HTTP/1.0 " + status + " " + reason(status) + "\r\nContent-Type: application/json\r\nContent-Length: "
            + data.length + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
        out.write(data);
    }

    private static String reason(int status) {
        switch (status) {
            case 200: return "OK";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 409: return "Conflict";
            case 429: return "Too Many Requests";
            case 502: return "Bad Gateway";
            default: return "Service Unavailable";
        }
    }

    // --- open connections --------------------------------------------------------------------------------------

    private void track(String pin, Socket socket) {
        synchronized (lock) {
            List<Socket> sockets = open.get(pin);
            if (sockets == null) { sockets = new ArrayList<>(); open.put(pin, sockets); }
            sockets.add(socket);
        }
    }

    private void untrack(String pin, Socket socket) {
        synchronized (lock) {
            List<Socket> sockets = open.get(pin);
            if (sockets != null) { sockets.remove(socket); if (sockets.isEmpty()) open.remove(pin); }
        }
    }

    /** Closes one phone's open sockets, or every phone's when {@code pin} is null; {@code keep} (may be null) is left open. */
    private void closeAll(String pin, Socket keep) {
        List<Socket> doomed = new ArrayList<>();
        synchronized (lock) {
            if (pin == null) { for (List<Socket> sockets : open.values()) doomed.addAll(sockets); open.clear(); }
            else {
                List<Socket> sockets = open.get(pin);
                if (sockets != null) {
                    for (Socket socket : sockets) if (socket != keep) doomed.add(socket);
                    sockets.retainAll(java.util.Collections.singletonList(keep));
                    if (sockets.isEmpty()) open.remove(pin);
                }
            }
        }
        for (Socket socket : doomed) closeQuietly(socket);
    }

    private static Runnable closer(final Socket socket) {
        return new Runnable() { @Override public void run() { closeQuietly(socket); } };
    }

    /**
     * What the timers of a file route do: cut the connection, whatever its writer is doing. On the JDK (the workstation's test host) an SSLSocket's close() first takes the
     * output lock, which a write blocked on a phone that stopped reading holds: the close would wait for the very write it is meant to end, and the watchdog thread with it.
     * With SO_LINGER set the JDK gives up on that lock and shuts the socket down instead. A connection cut for a stall or for the cap needs no orderly close, so the JDK's gets
     * SO_LINGER 0 first. On the device Conscrypt's close() interrupts the blocked write itself (inferred from its source, not run on a device) and is left as it was.
     */
    private static Runnable cutter(final Socket socket) {
        return new Runnable() {
            @Override public void run() {
                if (!ON_ANDROID) try { socket.setSoLinger(true, 0); } catch (IOException | RuntimeException ignored) { }
                closeQuietly(socket);
            }
        };
    }

    private static void closeQuietly(Socket socket) {
        if (socket != null) try { socket.close(); } catch (IOException ignored) { }
    }

    private static void closeQuietly(ServerSocket socket) {
        if (socket != null) try { socket.close(); } catch (IOException ignored) { }
    }

    private static java.util.concurrent.ThreadFactory daemon(final String name) {
        return new java.util.concurrent.ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, name);
                thread.setDaemon(true);
                return thread;
            }
        };
    }
}
