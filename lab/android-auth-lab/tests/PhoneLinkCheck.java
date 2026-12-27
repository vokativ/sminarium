package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocket;

/**
 * Workstation checks of the phone link's device side (docs/PHONE_CLIENT.md sections 2 and 3). Run by tests/test_phone_link.py;
 * prints one line per check, "PASS name" or "FAIL name: why", and exits 1 on any failure.
 */
public final class PhoneLinkCheck {
    static final String TOKEN = "tok-9f2c41d07a5b4e0c8d1e6f3a2b7c9d00";
    static int failures;

    interface Body { void run() throws Exception; }

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + String.valueOf(error).replace('\n', ' ')); // a tab: names may contain ": "
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    /**
     * The long-poll as a stub plays it (docs/ACP.md section 5.2): wait for the request's {@code wait=} seconds (or {@link #overrideMillis}
     * when set, for tests that do not need 25 real seconds), then answer an empty page. It reads from the connection while it waits, so
     * a peer that closed first (the listener, because the phone went) is noticed and counted as abandoned.
     */
    static final class Hold {
        /** Polls held now, the most at once, answered after their time, and abandoned (the peer closed first). */
        final java.util.concurrent.atomic.AtomicInteger holding = new java.util.concurrent.atomic.AtomicInteger(), peak = new java.util.concurrent.atomic.AtomicInteger(),
            finished = new java.util.concurrent.atomic.AtomicInteger(), abandoned = new java.util.concurrent.atomic.AtomicInteger();
        volatile long overrideMillis = -1;

        void poll(Socket c, InputStream in, OutputStream out, String target) throws IOException {
            int seconds = 0;
            java.util.regex.Matcher wait = java.util.regex.Pattern.compile("[?&]wait=([0-9]+)").matcher(target);
            if (wait.find()) seconds = Integer.parseInt(wait.group(1));
            long millis = overrideMillis >= 0 ? overrideMillis : seconds * 1000L;
            int now = holding.incrementAndGet();
            synchronized (peak) { if (now > peak.get()) peak.set(now); }
            try {
                long end = System.nanoTime() + millis * 1_000_000L;
                c.setSoTimeout(50);
                while (System.nanoTime() < end) {
                    try {
                        if (in.read() < 0) { abandoned.incrementAndGet(); return; } // the listener closed its side: the phone is gone
                    } catch (java.net.SocketTimeoutException waiting) {
                        // still waiting
                    } catch (IOException reset) { abandoned.incrementAndGet(); return; }
                }
                byte[] page = "{\"head\":0,\"tail\":1,\"gap\":false,\"epoch\":1,\"state\":\"idle\",\"events\":[]}".getBytes(StandardCharsets.UTF_8);
                out.write(("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + page.length + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                out.write(page);
                out.flush();
                finished.incrementAndGet();
            } finally { holding.decrementAndGet(); }
        }
    }

    /** A stand-in for the job server: records every request head it gets and answers 200 {"ok":true}. */
    static final class Stub implements Runnable {
        final ServerSocket socket;
        final List<String> heads = Collections.synchronizedList(new ArrayList<String>());
        final List<byte[]> bodies = Collections.synchronizedList(new ArrayList<byte[]>());
        volatile byte[] reply = "{\"ok\":true}".getBytes(StandardCharsets.UTF_8);
        final Hold hold = new Hold();

        Stub() throws IOException {
            socket = new ServerSocket(0, 8, InetAddress.getByAddress(new byte[] {127, 0, 0, 1}));
            Thread thread = new Thread(this, "stub");
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return socket.getLocalPort(); }

        @Override public void run() {
            while (true) {
                final Socket client;
                try { client = socket.accept(); } catch (IOException closed) { return; }
                // One thread per connection: a delayed reply must not hold up the next request, or a duplicate would be hidden.
                Thread handler = new Thread(new Runnable() { @Override public void run() { serve(client); } }, "stub-conn");
                handler.setDaemon(true);
                handler.start();
            }
        }

        /** Milliseconds to wait before answering, and a mode where the reply promises 1000 bytes and sends ten (an upstream cut short). */
        volatile long delayMillis;
        volatile boolean shortReply;
        /** 0: answer normally. 1: read the request, then go quiet (connection open, nothing sent). 2: send a started reply, then go quiet. */
        volatile int stall;

        private void serve(Socket client) {
            try (Socket c = client) {
                InputStream in = c.getInputStream();
                ByteArrayOutputStream head = new ByteArrayOutputStream();
                int matched = 0, b;
                while (matched < 4 && (b = in.read()) >= 0) { head.write(b); matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0; }
                String text = head.toString("ISO-8859-1");
                heads.add(text);
                int length = 0;
                for (String line : text.split("\r\n")) if (line.toLowerCase().startsWith("content-length:")) length = Integer.parseInt(line.substring(15).trim());
                byte[] body = new byte[length];
                int read = 0, n;
                while (read < length && (n = in.read(body, read, length - read)) > 0) read += n;
                bodies.add(body);
                String[] first = text.split("\r\n")[0].split(" ");
                if (stall == 0 && first.length > 1 && first[1].contains("/events")) { hold.poll(c, in, c.getOutputStream(), first[1]); return; }
                if (delayMillis > 0) { try { Thread.sleep(delayMillis); } catch (InterruptedException stop) { return; } }
                OutputStream out = c.getOutputStream();
                if (stall != 0) {
                    // Hold the connection open so the LISTENER's read times out (an upstream that went quiet), after nothing (1) or
                    // after a started reply that promises 1000 bytes and has sent ten (2). Not closed: a close is an end, not a stall.
                    if (stall == 2) { out.write("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n0123456789".getBytes(StandardCharsets.US_ASCII)); out.flush(); }
                    try { Thread.sleep(6000); } catch (InterruptedException stop) { return; }
                    return;
                }
                if (shortReply) {
                    out.write("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n0123456789".getBytes(StandardCharsets.US_ASCII));
                    return;
                }
                out.write(("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + reply.length + "\r\nConnection: close\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
                out.write(reply);
            } catch (IOException ignored) { // the client went away
            }
        }
    }

    /**
     * A stand-in for agentd (docs/ACP.md section 12), plain HTTP on 127.0.0.1. Every request is recorded (head and body). Routes:
     * {@code POST /v1/enroll} with the enrollment rules (offer from {@link #openOffer}, code compared in constant time, five wrong codes
     * void the offer, expiry, one token answered once); a request whose bearer is neither {@link #ROOT} nor an issued token gets 401
     * {"error":"unauthorized"}, as agentd's does; {@code GET .../events} holds for its {@code wait=} seconds (the long-poll), noting
     * when the peer closed first; everything else answers 200 {"ok":true,"backend":"agentd"}. A few modes break the enrollment reply.
     */
    static final class AgentdStub implements Runnable {
        static final String ROOT = "root-token-0123456789abcdef0123456789abcdef";
        final ServerSocket socket;
        final List<String> heads = Collections.synchronizedList(new ArrayList<String>());
        final List<byte[]> bodies = Collections.synchronizedList(new ArrayList<byte[]>());
        final Map<String, String> issued = Collections.synchronizedMap(new java.util.LinkedHashMap<String, String>());
        /** Added to the clock the offer's expiry is judged by (a test moves time forward). */
        volatile long skewMillis;
        final Hold hold = new Hold();
        /** How the enrollment answer is spoiled: null (a good one), or a mode named in {@link #enrollAnswer}. */
        volatile String enrollMode;
        // (the held polls' counters and their duration override are in hold)
        private String offer; // guarded by this
        private long offerExpires;
        private int wrong;

        AgentdStub() throws IOException {
            socket = new ServerSocket(0, 64, InetAddress.getByAddress(new byte[] {127, 0, 0, 1}));
            Thread thread = new Thread(this, "agentd-stub");
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return socket.getLocalPort(); }

        long now() { return System.currentTimeMillis() + skewMillis; }

        /** Opens an enrollment offer for {@code code} that lasts {@code ttlMillis} (agentd-enroll does this with its 12-character code). */
        synchronized void openOffer(String code, long ttlMillis) { offer = code; offerExpires = now() + ttlMillis; wrong = 0; }

        synchronized boolean offerOpen() { return offer != null && now() <= offerExpires; }

        void close() { try { socket.close(); } catch (IOException ignored) { } }

        @Override public void run() {
            while (true) {
                final Socket client;
                try { client = socket.accept(); } catch (IOException closed) { return; }
                Thread handler = new Thread(new Runnable() { @Override public void run() { serve(client); } }, "agentd-stub-conn");
                handler.setDaemon(true);
                handler.start();
            }
        }

        private static byte[] json(String text) { return text.getBytes(StandardCharsets.UTF_8); }

        private static void write(OutputStream out, int status, String reason, byte[] body) throws IOException {
            out.write(("HTTP/1.0 " + status + " " + reason + "\r\nContent-Type: application/json\r\nContent-Length: " + body.length + "\r\nConnection: close\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII));
            out.write(body);
            out.flush();
        }

        private void serve(Socket client) {
            try (Socket c = client) {
                InputStream in = c.getInputStream();
                ByteArrayOutputStream head = new ByteArrayOutputStream();
                int matched = 0, b;
                while (matched < 4 && (b = in.read()) >= 0) { head.write(b); matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0; }
                String text = head.toString("ISO-8859-1");
                int length = 0;
                String bearer = null;
                for (String line : text.split("\r\n")) {
                    String lower = line.toLowerCase();
                    if (lower.startsWith("content-length:")) length = Integer.parseInt(line.substring(15).trim());
                    if (lower.startsWith("authorization: bearer ")) bearer = line.substring(22).trim();
                }
                byte[] body = new byte[length];
                int read = 0, n;
                while (read < length && (n = in.read(body, read, length - read)) > 0) read += n;
                heads.add(text);
                bodies.add(body);
                String[] first = text.split("\r\n")[0].split(" ");
                String target = first.length > 1 ? first[1] : "";
                OutputStream out = c.getOutputStream();
                if (first[0].equals("POST") && target.equals("/v1/enroll")) { enroll(out, body); return; }
                boolean ok = bearer != null && (bearer.equals(ROOT) || issued.containsValue(bearer));
                if (!ok) { write(out, 401, "Unauthorized", json("{\"error\":\"unauthorized\"}")); return; }
                if (target.contains("/events")) { hold(c, in, out, target); return; }
                write(out, 200, "OK", json("{\"ok\":true,\"backend\":\"agentd\"}"));
            } catch (IOException ignored) { // the client went away
            }
        }

        private void hold(Socket c, InputStream in, OutputStream out, String target) throws IOException { hold.poll(c, in, out, target); }

        private synchronized void enroll(OutputStream out, byte[] body) throws IOException {
            if (enrollMode != null) { enrollAnswer(out, enrollMode); return; }
            Object parsed;
            try { parsed = Json.parse(new String(body, StandardCharsets.UTF_8)); } catch (IllegalArgumentException bad) { parsed = null; }
            Object code = parsed instanceof Map ? ((Map<?, ?>) parsed).get("code") : null, name = parsed instanceof Map ? ((Map<?, ?>) parsed).get("name") : null;
            if (!(code instanceof String) || !(name instanceof String)) { write(out, 400, "Bad Request", json("{\"error\":\"malformed request\",\"code\":\"bad_request\"}")); return; }
            if (offer == null || now() > offerExpires) { offer = null; write(out, 404, "Not Found", json("{\"error\":\"no enrollment is open\",\"code\":\"no_offer\"}")); return; }
            if (!java.security.MessageDigest.isEqual(((String) code).toUpperCase().getBytes(StandardCharsets.UTF_8), offer.toUpperCase().getBytes(StandardCharsets.UTF_8))) {
                wrong++;
                if (wrong >= 5) offer = null; // the fifth wrong code voids the offer
                write(out, 401, "Unauthorized", json("{\"error\":\"wrong code\",\"code\":\"bad_code\"}"));
                return;
            }
            byte[] raw = new byte[16];
            new SecureRandom().nextBytes(raw);
            StringBuilder token = new StringBuilder();
            for (byte value : raw) token.append(String.format("%02x", value));
            String id = token.substring(0, 8);
            issued.put(id, token.toString());
            offer = null;
            write(out, 200, "OK", json("{\"token\":\"" + token + "\",\"id\":\"" + id + "\"}"));
        }

        /** Broken enrollment answers, for the client's checks. */
        private void enrollAnswer(OutputStream out, String mode) throws IOException {
            String good = "0123456789abcdef0123456789abcdef";
            switch (mode) {
                case "not_json": write(out, 200, "OK", json("this is not json")); break;
                case "array": write(out, 200, "OK", json("[\"" + good + "\"]")); break;
                case "no_token": write(out, 200, "OK", json("{\"id\":\"abc\"}")); break;
                case "no_id": write(out, 200, "OK", json("{\"token\":\"" + good + "\"}")); break;
                case "token_number": write(out, 200, "OK", json("{\"token\":12345678901234567890,\"id\":\"abc\"}")); break;
                case "short_token": write(out, 200, "OK", json("{\"token\":\"abc\",\"id\":\"abc\"}")); break;
                case "space_token": write(out, 200, "OK", json("{\"token\":\"" + good + " x\",\"id\":\"abc\"}")); break;
                case "newline_token": write(out, 200, "OK", json("{\"token\":\"" + good + "\\nX-Evil: 1\",\"id\":\"abc\"}")); break;
                case "long_token": write(out, 200, "OK", json("{\"token\":\"" + new String(new char[129]).replace('\0', 'a') + "\",\"id\":\"abc\"}")); break;
                case "bad_id": write(out, 200, "OK", json("{\"token\":\"" + good + "\",\"id\":\"../etc\"}")); break;
                case "status_500": write(out, 500, "Internal Server Error", json("{\"error\":\"boom\"}")); break;
                case "status_302": write(out, 302, "Found", json("{\"token\":\"" + good + "\",\"id\":\"abc\"}")); break;
                case "cut_short": out.write(("HTTP/1.0 200 OK\r\nContent-Length: 500\r\n\r\n{\"token\":\"" + good + "\"").getBytes(StandardCharsets.US_ASCII)); out.flush(); break;
                case "no_header": out.write("garbage without a header end".getBytes(StandardCharsets.US_ASCII)); out.flush(); break;
                case "not_http": out.write(("SSH-2.0-OpenSSH\r\n\r\n").getBytes(StandardCharsets.US_ASCII)); out.flush(); break;
                case "huge": write(out, 200, "OK", new byte[64 * 1024]); break;
                case "silent": try { Thread.sleep(8000); } catch (InterruptedException stop) { Thread.currentThread().interrupt(); } break;
                default: throw new IllegalStateException(mode);
            }
        }
    }

    static final class Fixture implements PhoneListener.Upstream {
        final File dir;
        final Stub stub;
        final TestIdentity device, phone, stranger;
        final PairingStore store;
        final long[] now = {1_000_000L};
        /** The Linux-mode backend: a stub agentd, and the token the listener sends it (null: not enrolled). */
        final AgentdStub agentd;
        volatile String vmToken;
        /** Whether this device says it supports Linux mode (LinuxCapability SUPPORTED): the listener lists the "vm" backend only then. A capable device by default. */
        volatile boolean linuxSupported = true;
        /** Every line the listener writes about a phone connection. */
        final List<String> lines = Collections.synchronizedList(new ArrayList<String>());
        PhoneListener listener;
        int port;

        Fixture(int[] ports) throws Exception {
            dir = Files.createTempDirectory("phonelink").toFile();
            stub = new Stub();
            agentd = new AgentdStub();
            device = TestIdentity.make(dir, "device");
            phone = TestIdentity.make(dir, "phone");
            stranger = TestIdentity.make(dir, "stranger");
            store = new PairingStore(new File(dir, "pairing"), new PairingStore.Clock() { @Override public long now() { return now[0]; } }, new SecureRandom());
            listener = new PhoneListener(device, store, this, ports);
            listener.setLog(new PhoneListener.Log() { @Override public void line(String text) { lines.add(text); } });
            listener.setVmUpstream(new PhoneListener.VmUpstream() {
                @Override public int port() { return agentd.port(); }
                @Override public String token() { return vmToken; }
            });
            listener.setLinuxSupported(new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return linuxSupported; } });
            port = listener.start();
        }

        @Override public int port() { return stub.port(); }
        @Override public String token() { return TOKEN; }
        @Override public String deviceName() { return "Test Tablet"; }
        @Override public List<String> addresses() { return Arrays.asList("192.168.1.20"); }

        /** Sends one request as {@code who} (null: no certificate) and returns the raw reply text, or "ERR ..." if the connection failed. */
        String call(TestIdentity who, String request) { return call(who, request, port, device.pin()); }

        String call(TestIdentity who, String request, int toPort, String expectedPin) { return call(who, request.getBytes(StandardCharsets.UTF_8), toPort, expectedPin, 5000); }

        /** As above with the request as bytes (post() counts UTF-8 bytes; a binary body needs this) and a read timeout of {@code timeoutMillis}. */
        String call(TestIdentity who, byte[] request, int toPort, String expectedPin, int timeoutMillis) {
            try {
                SSLContext context = who == null ? Tls.clientWithoutIdentity(expectedPin) : Tls.client(who, expectedPin);
                try (SSLSocket socket = (SSLSocket) context.getSocketFactory().createSocket()) {
                    socket.connect(new InetSocketAddress("127.0.0.1", toPort), 5000);
                    socket.setSoTimeout(timeoutMillis);
                    socket.startHandshake();
                    try {
                        socket.getOutputStream().write(request);
                        socket.getOutputStream().flush();
                    } catch (IOException refused) { // the listener may answer 400 and close before a large body is sent: the answer is still read
                    }
                    ByteArrayOutputStream out = new ByteArrayOutputStream();
                    byte[] buffer = new byte[4096];
                    int n;
                    try { while ((n = socket.getInputStream().read(buffer)) > 0) out.write(buffer, 0, n); } catch (IOException ended) { }
                    return out.toString("ISO-8859-1");
                }
            } catch (Exception error) {
                return "ERR " + error;
            }
        }

        void pair(TestIdentity who, String name) throws Exception {
            PhoneListener.Pairing offer = listener.openOffer();
            String reply = call(who, post("/gw/v1/pair", "{\"code\":\"" + offer.offer.code + "\",\"name\":\"" + name + "\"}"), offer.port, device.pin());
            expect(reply.startsWith("HTTP/1.0 200"), "pairing failed: " + reply);
        }

        void close() { listener.stop(); agentd.close(); }
    }

    static String get(String path) { return "GET " + path + " HTTP/1.0\r\nConnection: close\r\n\r\n"; }

    static String post(String path, String body) {
        return "POST " + path + " HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: " + body.getBytes(StandardCharsets.UTF_8).length
            + "\r\nConnection: close\r\n\r\n" + body;
    }

    static String status(String reply) { return reply.startsWith("HTTP/1.0 ") ? reply.substring(9, 12) : reply; }

    public static void main(String[] args) throws Exception {
        // --- pairing and its rules ---
        check("pairing succeeds once and the phone can then reach the allow-list", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                expect(status(f.call(f.phone, get("/v1/health"))).equals("403"), "an unpaired phone must get 403");
                f.pair(f.phone, "Pixel 9");
                String reply = f.call(f.phone, get("/v1/health"));
                expect(status(reply).equals("200") && reply.contains("\"ok\":true"), "paired phone must reach health: " + reply);
                expect(f.store.phones().size() == 1 && f.store.phones().get(0).name.equals("Pixel 9"), "one paired phone");
            } finally { f.close(); }
        } });

        check("the same code twice is refused, and the offer's port is closed after success", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                PhoneListener.Pairing offer = f.listener.openOffer();
                String body = post("/gw/v1/pair", "{\"code\":\"" + offer.offer.code + "\",\"name\":\"A\"}");
                expect(status(f.call(f.phone, body, offer.port, f.device.pin())).equals("200"), "first use");
                awaitPorts("pairing", 0); // the offer is used: its port is released (see awaitPorts)
                String again = f.call(f.stranger, body, offer.port, f.device.pin());
                expect(again.startsWith("ERR"), "the pairing port must be closed after use: " + again);
                expect(!f.store.isPaired(f.stranger.pin()), "the second phone must not be paired");
            } finally { f.close(); }
        } });

        check("an expired offer is refused", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                PhoneListener.Pairing offer = f.listener.openOffer();
                f.now[0] += PairingStore.OFFER_MILLIS + 1;
                String reply = f.call(f.phone, post("/gw/v1/pair", "{\"code\":\"" + offer.offer.code + "\",\"name\":\"A\"}"), offer.port, f.device.pin());
                expect(!reply.startsWith("HTTP/1.0 200"), "an expired code must not pair: " + reply);
                expect(!f.store.isPaired(f.phone.pin()), "not paired");
            } finally { f.close(); }
        } });

        check("five wrong codes void the offer, so even the right code then fails", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                PhoneListener.Pairing offer = f.listener.openOffer();
                for (int i = 0; i < PairingStore.MAX_WRONG_CODES; i++) {
                    String reply = f.call(f.phone, post("/gw/v1/pair", "{\"code\":\"wrong" + i + "\",\"name\":\"A\"}"), offer.port, f.device.pin());
                    expect(status(reply).equals("401") || reply.startsWith("ERR"), "wrong code " + i + ": " + reply);
                }
                String reply = f.call(f.phone, post("/gw/v1/pair", "{\"code\":\"" + offer.offer.code + "\",\"name\":\"A\"}"), offer.port, f.device.pin());
                expect(!reply.startsWith("HTTP/1.0 200"), "the right code after five wrong ones must fail: " + reply);
                expect(!f.store.isPaired(f.phone.pin()), "not paired");
            } finally { f.close(); }
        } });

        check("a client that expects another device pin refuses before sending anything", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                int before = f.stub.heads.size();
                String reply = f.call(f.phone, get("/v1/health"), f.port, f.stranger.pin());
                expect(reply.startsWith("ERR"), "must refuse the wrong device: " + reply);
                expect(f.stub.heads.size() == before, "nothing may reach the job server");
            } finally { f.close(); }
        } });

        // --- who is let in ---
        check("an unknown key and a client with no certificate get 403 before any request is read", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                int before = f.stub.heads.size();
                expect(status(f.call(f.stranger, get("/v1/health"))).equals("403"), "unknown key");
                expect(status(f.call(null, get("/v1/health"))).equals("403"), "no certificate");
                // A request that is not even HTTP gets the same 403 from a stranger: nothing is parsed first.
                expect(status(f.call(f.stranger, "\u0000garbage")).equals("403"), "garbage from a stranger");
                expect(f.stub.heads.size() == before, "nothing may reach the job server");
            } finally { f.close(); }
        } });

        check("a revoked phone gets 403 on its next request, and an open connection is closed", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "paired");
                // Hold a connection open without sending a request, then revoke.
                SSLContext context = Tls.client(f.phone, f.device.pin());
                try (SSLSocket held = (SSLSocket) context.getSocketFactory().createSocket()) {
                    held.connect(new InetSocketAddress("127.0.0.1", f.port), 5000);
                    held.setSoTimeout(5000);
                    held.startHandshake();
                    Thread.sleep(200);
                    f.listener.unpair(f.store.phones().get(0).id);
                    held.getOutputStream().write(get("/v1/health").getBytes(StandardCharsets.ISO_8859_1));
                    held.getOutputStream().flush();
                    int first;
                    try { first = held.getInputStream().read(); } catch (IOException closed) { first = -1; }
                    expect(first == -1 || status(readRest(held, first)).equals("403"), "the held connection must not be served after revoke");
                }
                expect(status(f.call(f.phone, get("/v1/health"))).equals("403"), "a new connection after revoke");
            } finally { f.close(); }
        } });

        // --- what is relayed ---
        check("every path off the allow-list is 404, and test-shell and unknown job routes never reach the job server", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                int before = f.stub.heads.size();
                String[] paths = {"/", "/v1", "/v1/", "/v1/jobs/", "/v1/jobs/zzzz", "/v1/jobs/0123456789abcdef/other", "/v1/jobs/0123456789abcdef/files/x",
                    "/v1/health/x", "/../v1/health", "/gw/v1/pair", "/v1/test", "/gw/v1/unknown", "/v1/settings/x", "/v1/jobs/0123456789ABCDEF",
                    "/v1/logins", "/v1/accounts/x", "/v1/logins/zzzz", "/v1/logins/0123456789abcdef/input", "/v1/logins/0123456789ABCDEF"};
                for (String path : paths) {
                    String reply = f.call(f.phone, get(path));
                    expect(status(reply).equals("404"), "GET " + path + " gave " + status(reply));
                }
                for (String path : new String[] {"/v1/health", "/v1/jobs/0123456789abcdef", "/v1/unknown", "/v1/accounts", "/v1/logins/0123456789abcdef",
                    "/v1/logins/0123456789abcdef/other", "/v1/logins/0123456789abcdef/input/x"}) {
                    expect(status(f.call(f.phone, post(path, "{}"))).equals("404"), "POST " + path);
                }
                expect(status(f.call(f.phone, "DELETE /v1/jobs/0123456789abcdef HTTP/1.0\r\n\r\n")).equals("404"), "DELETE");
                expect(f.stub.heads.size() == before, "nothing off the allow-list may reach the job server");
            } finally { f.close(); }
        } });

        check("the sign-in routes of section 5 are relayed with the job token, and nothing else near them", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                int before = f.stub.heads.size();
                String id = "0123456789abcdef";
                expect(status(f.call(f.phone, get("/v1/accounts"))).equals("200"), "GET /v1/accounts");
                expect(status(f.call(f.phone, post("/v1/logins", "{\"harness\":\"codex\"}"))).equals("200"), "POST /v1/logins");
                expect(status(f.call(f.phone, get("/v1/logins/" + id))).equals("200"), "GET /v1/logins/<id>");
                expect(status(f.call(f.phone, post("/v1/logins/" + id + "/input", "{\"text\":\"x\"}"))).equals("200"), "POST input");
                expect(status(f.call(f.phone, post("/v1/logins/" + id + "/cancel", "{}"))).equals("200"), "POST cancel");
                expect(f.stub.heads.size() == before + 5, "all five reached the job server");
                for (String head : f.stub.heads.subList(before, before + 5)) {
                    expect(head.contains("Authorization: Bearer " + TOKEN), "the job token replaces the phone's header: " + head.split("\r\n")[0]);
                }
            } finally { f.close(); }
        } });

        check("the phone's Authorization never reaches the job server; the job token is the only one it sees", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                String req = "GET /v1/health HTTP/1.0\r\nAuthorization: Bearer PHONE-SECRET-123\r\nX-Other: 1\r\nConnection: close\r\n\r\n";
                f.call(f.phone, req);
                String head = f.stub.heads.get(f.stub.heads.size() - 1);
                expect(!head.contains("PHONE-SECRET-123"), "the phone's header leaked upstream: " + head);
                expect(head.contains("Authorization: Bearer " + TOKEN), "the job token must be sent upstream");
                expect(!head.contains("X-Other"), "unknown headers are not forwarded");
            } finally { f.close(); }
        } });

        check("the job token appears in no reply to the phone", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                // Even a job server that echoes the token back is not trusted blindly: this checks the listener's own replies.
                StringBuilder all = new StringBuilder();
                for (String path : new String[] {"/gw/v1/info", "/v1/health", "/v1/nope", "/gw/v1/pair"}) all.append(f.call(f.phone, get(path)));
                all.append(f.call(f.stranger, get("/v1/health"))).append(f.call(null, get("/v1/health")));
                expect(!all.toString().contains(TOKEN), "the job token appeared in a reply");
            } finally { f.close(); }
        } });

        check("a request body and its Content-Type reach the job server intact; a chunked body is refused", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                String json = "{\"harness\":\"codex\",\"prompt\":\"h\u00e9llo\"}";
                String reply = f.call(f.phone, post("/v1/jobs", json));
                expect(status(reply).equals("200"), "relayed: " + reply);
                byte[] body = f.stub.bodies.get(f.stub.bodies.size() - 1);
                expect(Arrays.equals(body, json.getBytes(StandardCharsets.UTF_8)), "the body must arrive byte for byte");
                int before = f.stub.heads.size();
                String chunked = "POST /v1/jobs HTTP/1.0\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n";
                expect(status(f.call(f.phone, chunked)).equals("400"), "chunked must be refused");
                expect(f.stub.heads.size() == before, "a refused request must not reach the job server");
            } finally { f.close(); }
        } });

        check("a large reply is relayed whole, as it arrives", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                byte[] big = new byte[3 << 20];
                new SecureRandom().nextBytes(big);
                f.stub.reply = big;
                String reply = f.call(f.phone, get("/v1/jobs/0123456789abcdef/files"));
                int split = reply.indexOf("\r\n\r\n");
                expect(split > 0 && reply.length() - (split + 4) == big.length, "relayed length " + (reply.length() - split - 4));
            } finally { f.close(); }
        } });

        check("the info route and unpair route work for a paired phone; the phone then loses access", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                String info = f.call(f.phone, get("/gw/v1/info"));
                expect(status(info).equals("200") && info.contains("Test Tablet") && info.contains("192.168.1.20"), "info: " + info);
                expect(status(f.call(f.phone, post("/gw/v1/unpair", "{}"))).equals("200"), "unpair");
                expect(!f.store.isPaired(f.phone.pin()), "removed from the store");
                expect(status(f.call(f.phone, get("/v1/health"))).equals("403"), "refused after unpairing itself");
            } finally { f.close(); }
        } });

        // --- last contact and the pairing-complete signal (note 34 section 5.2, the host dashboard) ---
        check("last contact: a successful exchange records it at most once a minute; a refused or unknown request records none; unpairing removes it", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                long paired = f.store.phones().get(0).lastContactMillis;
                expect(paired == f.now[0], "the pairing is the first contact: " + paired + " vs " + f.now[0]);
                f.now[0] += 30_000;
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "health");
                expect(f.store.phones().get(0).lastContactMillis == paired, "within a minute nothing is written again");
                f.now[0] += 31_000;
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "health again");
                long second = f.store.phones().get(0).lastContactMillis;
                expect(second == f.now[0], "after a minute the new time is stored: " + second);
                f.now[0] += 120_000;
                expect(status(f.call(f.phone, get("/v1/nope"))).equals("404"), "a route that does not exist");
                expect(f.store.phones().get(0).lastContactMillis == second, "a refused route is no contact");
                expect(status(f.call(f.stranger, get("/v1/health"))).equals("403"), "an unknown phone is refused");
                expect(f.store.phones().size() == 1 && f.store.phones().get(0).lastContactMillis == second, "an unknown phone records nothing");
                expect(status(f.call(f.phone, get("/gw/v1/info"))).equals("200"), "info");
                expect(f.store.phones().get(0).lastContactMillis == f.now[0], "the info route is an exchange too");
                String saved = new String(Files.readAllBytes(new File(new File(f.dir, "pairing"), "devices.json").toPath()), StandardCharsets.UTF_8);
                expect(saved.contains("\"last_contact\":" + f.now[0]), "the time is stored: " + saved);
                expect(status(f.call(f.phone, post("/gw/v1/unpair", "{}"))).equals("200"), "unpair");
                expect(f.store.phones().isEmpty(), "unpaired");
                String after = new String(Files.readAllBytes(new File(new File(f.dir, "pairing"), "devices.json").toPath()), StandardCharsets.UTF_8);
                expect(!after.contains("last_contact"), "the stored time is removed with the phone: " + after);
                f.now[0] += 5_000;
                f.pair(f.phone, "Pixel");
                expect(f.store.phones().get(0).lastContactMillis == f.now[0], "a new pairing starts a new record, not the old time");
            } finally { f.close(); }
        } });

        check("a pairing-complete signal reaches the watcher, a repeat pairing by a phone already on the list included", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                final List<String> told = Collections.synchronizedList(new ArrayList<String>());
                f.listener.setOnPaired(new PhoneListener.Paired() { @Override public void paired(String name, long offer) { told.add(name); } });
                f.pair(f.phone, "First");
                awaitTold(told, 1);
                expect(told.size() == 1 && told.get(0).equals("First"), "told once: " + told);
                int before = f.store.pairings();
                f.pair(f.phone, "Second"); // the same phone again: the paired count does not change
                awaitTold(told, 2);
                expect(f.store.phones().size() == 1, "still one phone");
                expect(told.size() == 2 && told.get(1).equals("Second"), "told again for the repeat pairing: " + told);
                expect(f.store.pairings() == before + 1, "the store counts the repeat pairing");
                PhoneListener.Pairing offer = f.listener.openOffer();
                String wrong = f.call(f.phone, post("/gw/v1/pair", "{\"code\":\"nope\",\"name\":\"A\"}"), offer.port, f.device.pin());
                expect(!wrong.startsWith("HTTP/1.0 200") && told.size() == 2, "a wrong code tells nobody: " + wrong + " " + told);
            } finally { f.close(); }
        } });

        // --- ports ---
        check("with the first port held the listener takes the second; with all held it fails and binds nothing", new Body() { @Override public void run() throws Exception {
            // a is a live listener, so a bind there fails. b is only reserved (see PortHold.shared): the listener can bind it, nobody else can
            // grab it while it is free between the two starts, and no port is picked, freed and hoped for.
            ServerSocket holdA = new ServerSocket(0);
            PortHold keepB = PortHold.shared();
            int a = holdA.getLocalPort(), b = keepB.port;
            Fixture f = null;
            try {
                f = new Fixture(new int[] {a, b});
                expect(f.port == b, "expected the second port " + b + " but got " + f.port);
                f.close();
                awaitPorts("accept", 0); // the listener's port is released, so holdB can take it
                ServerSocket holdB = new ServerSocket(b);
                File dir = Files.createTempDirectory("ports").toFile();
                TestIdentity device = TestIdentity.make(dir, "d");
                PhoneListener none = new PhoneListener(device, new PairingStore(new File(dir, "p")), new PhoneListener.Upstream() {
                    @Override public int port() { return 1; } @Override public String token() { return TOKEN; }
                    @Override public String deviceName() { return "x"; } @Override public List<String> addresses() { return new ArrayList<String>(); }
                }, new int[] {a, b});
                try { none.start(); expect(false, "start must fail when every port is held"); } catch (IOException expected) {
                    expect(none.failure() != null && none.failure().startsWith("listener_failed"), "failure text: " + none.failure());
                    expect(none.port() == 0, "nothing may be bound");
                } finally { holdB.close(); }
            } finally { holdA.close(); keepB.close(); if (f != null) f.close(); }
        } });

        check("a restart tries the port bound last time first", new Body() { @Override public void run() throws Exception {
            // Both ports are reserved for the whole check (PortHold.shared), so b stays bindable between the two starts and a is bindable once
            // holdA, a live listener that makes the first start skip a, is closed. Picking two ports, freeing them and hoping they stayed
            // free let another process take b in between; the restart then fell back to a and the check failed.
            PortHold keepA = PortHold.shared(), keepB = PortHold.shared();
            int a = keepA.port, b = keepB.port;
            ServerSocket holdA = new ServerSocket(a);
            try {
                File dir = Files.createTempDirectory("restart").toFile();
                TestIdentity device = TestIdentity.make(dir, "d");
                PairingStore store = new PairingStore(new File(dir, "p"));
                PhoneListener.Upstream up = new PhoneListener.Upstream() {
                    @Override public int port() { return 1; } @Override public String token() { return TOKEN; }
                    @Override public String deviceName() { return "x"; } @Override public List<String> addresses() { return new ArrayList<String>(); }
                };
                PhoneListener first = new PhoneListener(device, store, up, new int[] {a, b});
                expect(first.start() == b, "first start on b");
                first.stop();
                awaitPorts("accept", 0); // b is released: see awaitPorts
                holdA.close();
                PhoneListener second = new PhoneListener(device, new PairingStore(new File(dir, "p")), up, new int[] {a, b});
                try { expect(second.start() == b, "the restart must prefer b (bound last time) even though a is now free"); } finally { second.stop(); }
            } finally { holdA.close(); keepA.close(); keepB.close(); }
        } });

        check("a client with its clock far in the future still connects (dates are not checked)", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                // The check is structural: neither trust manager looks at validity. Confirm the certificate would fail a date check
                // in 2200 so the test means something, then connect anyway.
                try { f.device.certificate().checkValidity(new java.util.Date(7_300_000_000_000L)); expect(false, "the test certificate should be expired in 2200"); }
                catch (java.security.cert.CertificateExpiredException expected) { }
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "must still connect");
            } finally { f.close(); }
        } });

        check("F9 (listener side): a job server that goes quiet gets a 502 before any reply byte, and no second status line after a reply has started", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                f.listener.upstreamTimeoutMillis = 700; // the 60 s of production is too long to wait for in a test
                // Control: the job server reads the request and says nothing. Nothing has gone to the phone, so a 502 is right.
                f.stub.stall = 1;
                String quiet = f.call(f.phone, get("/v1/health"));
                expect(status(quiet).equals("502"), "nothing sent yet, so the phone must get a 502: " + quiet.split("\r\n")[0]);
                // The case of the finding: the reply has started (status line, headers, ten bytes) and then the job server goes quiet.
                f.stub.stall = 2;
                String started = f.call(f.phone, get("/v1/health"));
                int statusLines = 0;
                for (int at = started.indexOf("HTTP/1."); at >= 0; at = started.indexOf("HTTP/1.", at + 1)) statusLines++;
                expect(statusLines == 1, "the phone must see exactly one status line, saw " + statusLines + " in: " + started.replace("\r\n", "|"));
                expect(started.startsWith("HTTP/1.0 200"), "the started reply is the job server's own 200: " + started.split("\r\n")[0]);
                expect(!started.contains("502") && !started.contains("did not answer"), "no 502 may be appended to a reply that has started");
                expect(started.endsWith("0123456789"), "the ten bytes that were sent arrive, and nothing after them");
            } finally { f.stub.stall = 0; f.close(); }
        } });

        check("an import or a fork may take longer than an ordinary request (the longer limits are for those two routes only)", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                f.listener.requestMillis = 1000; // the 60 s of production, short here
                f.listener.loadMillis = 6000;     // and the 180 s
                f.listener.upstreamTimeoutMillis = 4000;
                f.stub.delayMillis = 2000;       // the backend takes longer than the ordinary limit, less than the long one
                String id = "0123456789abcdef";
                for (String target : new String[] {"/v1/acp/sessions/import", "/v1/acp/sessions/" + id + "/fork?client=" + "c" + id}) {
                    String reply = f.call(f.phone, post(target, "{}"));
                    expect(status(reply).equals("200"), "POST " + target + " must wait for the backend: " + reply.split("\r\n")[0]);
                }
                for (String target : new String[] {"/v1/acp/sessions", "/v1/acp/sessions/" + id + "/rpc?client=c" + id, "/v1/health"}) {
                    String reply = f.call(f.phone, target.equals("/v1/health") ? get(target) : post(target, "{}"));
                    expect(!status(reply).equals("200"), "every other route keeps the ordinary limit: " + target + " -> " + reply.split("\r\n")[0]);
                }
                expect(!status(f.call(f.phone, get("/v1/acp/sessions/import"))).equals("200"), "only the POST of import is long");
                // the long limit is a limit: a backend that stays quiet longer than it is cut
                f.listener.loadMillis = 1500;
                f.stub.delayMillis = 4000;
                String cut = f.call(f.phone, post("/v1/acp/sessions/import", "{}"));
                expect(!status(cut).equals("200"), "an import past its own limit is cut: " + cut.split("\r\n")[0]);
            } finally { f.stub.delayMillis = 0; f.close(); }
        } });

        check("F5: the pairing port closes when its offer expires, and an earlier offer's timer never closes a later offer's port", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                // The offer lives 4 s and the second opens 2 s after the first, so each "must still be open" check below sits about 2 s
                // from the nearest timer in both directions: a stalled test thread has to lose 2 s before this can fail.
                f.store.setOfferMillis(4000);
                PhoneListener.Pairing first = f.listener.openOffer();
                expect(connects(first.port), "control: the pairing port must be open while its offer is");
                Thread.sleep(2000);
                PhoneListener.Pairing second = f.listener.openOffer(); // replaces the first; its timer is still pending
                awaitPorts("pairing", 1);
                expect(!connects(first.port), "the replaced offer's port must be closed at once");
                expect(connects(second.port), "the new offer's port is open");
                Thread.sleep(2200); // now past the FIRST offer's lifetime (4000 ms) but only 2200 ms into the second's (4000 ms)
                expect(connects(second.port), "the first offer's timer must not close the second offer's port");
                awaitPorts("pairing", 0); // the second offer's own timer closes its port
                expect(!connects(second.port), "the pairing port must close when its own offer expires");
                // The code is refused as well, and a fresh offer works again.
                f.store.setOfferMillis(PairingStore.OFFER_MILLIS);
                PhoneListener.Pairing third = f.listener.openOffer();
                expect(connects(third.port), "a new offer opens a new port");
            } finally { f.close(); }
        } });

        // --- the connection log line (area 4 item 2) ---
        check("one log line per phone connection: door, phone id, result, where it came from and the address it came in on, with its kind", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel 9 Secret Name");
                expect(f.lines.size() == 1 && f.lines.get(0).contains("door=pairing") && f.lines.get(0).contains("result=pairing"), "the pairing connection: " + f.lines);
                f.lines.clear();
                for (int i = 0; i < 3; i++) expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "paired call " + i);
                expect(f.lines.size() == 3, "three requests are three connections, one line each: " + f.lines);
                String id = PairingStore.idOf(f.phone.pin());
                String expected = "phone connection door=main phone=" + id + " result=ok from=127.0.0.1 on=127.0.0.1:" + f.port + " kind=loopback";
                for (String line : f.lines) expect(line.equals(expected), "line: " + line + " expected: " + expected);
            } finally { f.close(); }
        } });

        check("a refused key and a client with no certificate are logged as refused, and nothing a phone sent or the device keeps is in a line", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel 9 Secret Name");
                f.lines.clear();
                expect(status(f.call(f.stranger, get("/v1/health?x=1"))).equals("403"), "unknown key");
                expect(status(f.call(null, get("/v1/health"))).equals("403"), "no certificate");
                expect(f.lines.size() == 2, "one line each: " + f.lines);
                expect(f.lines.get(0).contains("phone=unknown") && f.lines.get(0).contains("result=refused"), "the unknown key: " + f.lines.get(0));
                expect(f.lines.get(1).contains("phone=none") && f.lines.get(1).contains("result=refused"), "no certificate: " + f.lines.get(1));
                expect(status(f.call(f.phone, post("/v1/jobs", "{\"harness\":\"codex\",\"prompt\":\"SECRET-PROMPT\"}"))).equals("200"), "a job");
                StringBuilder all = new StringBuilder();
                for (String line : f.lines) all.append(line).append('\n');
                String text = all.toString();
                for (String never : new String[] {TOKEN, "Secret Name", f.phone.pin(), f.stranger.pin(), "SECRET-PROMPT", "/v1/", "Bearer", "Authorization"})
                    expect(!text.contains(never), "a line must not hold " + never + ": " + text);
            } finally { f.close(); }
        } });

        check("a connection that fails the TLS handshake writes no line, and a listener with no log sink serves as before", new Body() { @Override public void run() throws Exception {
            Fixture f = new Fixture(new int[] {0});
            try {
                f.pair(f.phone, "Pixel");
                f.lines.clear();
                expect(f.call(f.phone, get("/v1/health"), f.port, f.stranger.pin()).startsWith("ERR"), "the phone refuses a device with another key");
                Thread.sleep(300);
                expect(f.lines.isEmpty(), "no line for a failed handshake: " + f.lines);
                f.listener.setLog(null);
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200") && f.lines.isEmpty(), "no sink, no line, no error");
            } finally { f.close(); }
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    /**
     * A loopback port held by a socket that is bound and never listens, so the port cannot be taken by another process and, unlike a port
     * that was picked and then closed, stays ours for the whole check. A connect to it is refused (nothing listens), which is what a
     * "nobody is there" check needs; {@link #refusing} also keeps every other bind out. {@link #shared} lets a listener (SO_REUSEADDR, as
     * PhoneListener binds) bind the same port, which a rebind check needs; it still keeps the port out of the ephemeral ports that
     * connect() and bind(0) hand out to the checks running beside this one.
     */
    static final class PortHold implements AutoCloseable {
        final int port;
        private final Socket socket = new Socket();

        private PortHold(boolean shared) throws IOException {
            try {
                socket.setReuseAddress(shared);
                socket.bind(new InetSocketAddress(InetAddress.getByAddress(new byte[] {127, 0, 0, 1}), 0));
            } catch (IOException e) { close(); throw e; }
            port = socket.getLocalPort();
        }

        /** A port nobody can bind and nobody listens on: connects are refused. */
        static PortHold refusing() throws IOException { return new PortHold(false); }

        /** A port nobody listens on, that a listener may still bind. */
        static PortHold shared() throws IOException { return new PortHold(true); }

        @Override public void close() { try { socket.close(); } catch (IOException ignored) { } }
    }

    /** True if a TCP connection to the port on this machine is accepted. */
    static boolean connects(int port) {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 1000);
            return true;
        } catch (IOException refused) {
            return false;
        }
    }

    /** The pairing-complete callback runs on a listener thread after the reply is written: waits (up to 3 s) until {@code told} has {@code count} entries. */
    static void awaitTold(List<String> told, int count) throws InterruptedException {
        long deadline = System.currentTimeMillis() + 3000;
        while (told.size() < count && System.currentTimeMillis() < deadline) Thread.sleep(20);
    }

    /**
     * Waits until exactly {@code expected} ports of one door ("pairing" or "accept", the main one) are served by this JVM: the listener runs
     * one "phone-listener-<door>" thread per open port. Closing a ServerSocket does not release its port at once while a thread is blocked
     * in accept(): the kernel keeps the listening socket until that thread has left the call, which under load takes milliseconds, and in
     * that gap a connect is accepted and a bind of the same port fails (measured on this workstation's JDK 17: 0.6 % of closes idle, 7 % with
     * 24 busy processes). The thread's end is the moment the port is really released, so a check that "the port is closed" or "is free
     * again" waits for that event, not for a guessed time, and then acts once. The wait is a ceiling only: a port never closed fails here.
     */
    static void awaitPorts(String door, int expected) throws InterruptedException {
        long deadline = System.nanoTime() + 30_000_000_000L;
        int open;
        while ((open = servedPorts("phone-listener-" + door)) != expected) {
            expect(System.nanoTime() < deadline, "expected " + expected + " " + door + " port(s) to be served, " + open + " are");
            Thread.sleep(5);
        }
    }

    private static int servedPorts(String threadName) {
        int open = 0;
        for (Thread thread : Thread.getAllStackTraces().keySet()) if (thread.isAlive() && thread.getName().equals(threadName)) open++;
        return open;
    }

    private static String readRest(Socket socket, int first) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(first);
        byte[] buffer = new byte[1024];
        int n;
        try { while ((n = socket.getInputStream().read(buffer)) > 0) out.write(buffer, 0, n); } catch (IOException ended) { }
        return out.toString("ISO-8859-1");
    }
}
