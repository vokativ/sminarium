package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Random;

/**
 * Workstation checks of the phone's side (docs/PHONE_CLIENT.md sections 3 and 3A), against the real PhoneListener. Run by
 * tests/test_phone_link.py; prints "PASS name" or "FAIL name: why" per check and exits 1 on any failure.
 */
public final class PhoneLinkClientCheck {
    static int failures;

    interface Body { void run() throws Exception; }

    static void check(String name, Body body) {
        try { body.run(); System.out.println("PASS " + name); }
        catch (Throwable error) { failures++; System.out.println("FAIL " + name + "\t" + String.valueOf(error).replace('\n', ' ')); } // a tab: names may contain ": "
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    /** A well-formed 43-character pin of one letter (not a real key's pin). Java 8 has no String.repeat. */
    static String pin43(char letter) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < 43; i++) out.append(letter);
        return out.toString();
    }

    /**
     * Binds a listening socket on a port a listener has just been stopped on, once. The caller has awaited the listener's accept thread
     * ({@link Rig#stopListener}), which is the moment the kernel releases the port; the earlier "try for 5 s" loop papered over that lag.
     */
    static ServerSocket listenOn(int port) throws Exception {
        ServerSocket socket = new ServerSocket();
        socket.setReuseAddress(true);
        try {
            socket.bind(new java.net.InetSocketAddress(port));
        } catch (IOException busy) { socket.close(); throw busy; }
        return socket;
    }

    /**
     * A listening port whose accept queue is full: a further connection is neither accepted nor refused, its SYN is dropped, as on the way to a device that is off the network. The
     * sockets that fill the queue are added to {@code held} (the caller closes them). Linux behaviour; a machine that never drops them fails the check that asked for it.
     */
    static ServerSocket silentPort(List<java.net.Socket> held) throws Exception {
        ServerSocket server = new ServerSocket(0, 1, java.net.InetAddress.getByName("127.0.0.1"));
        for (int i = 0; i < 20; i++) {
            java.net.Socket filler = new java.net.Socket();
            try {
                filler.connect(new java.net.InetSocketAddress("127.0.0.1", server.getLocalPort()), 300);
                held.add(filler);
            } catch (java.net.SocketTimeoutException full) {
                filler.close();
                return server;
            }
        }
        server.close();
        throw new AssertionError("this machine accepts connections past a full queue: the check needs a port that stays silent");
    }

    /** Sends these bytes verbatim as the paired phone (its key, the device's pin) and returns the raw reply: for requests PhoneLink never makes. */
    static String rawCall(Rig r, String request) throws Exception {
        javax.net.ssl.SSLContext context = Tls.client(r.phoneKey, r.device.pin());
        try (javax.net.ssl.SSLSocket socket = (javax.net.ssl.SSLSocket) context.getSocketFactory().createSocket()) {
            socket.connect(new java.net.InetSocketAddress("127.0.0.1", r.listener.port()), 5000);
            socket.setSoTimeout(8000);
            socket.startHandshake();
            socket.getOutputStream().write(request.getBytes(StandardCharsets.UTF_8));
            socket.getOutputStream().flush();
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            int n;
            try { while ((n = socket.getInputStream().read(buffer)) > 0) out.write(buffer, 0, n); } catch (IOException ended) { }
            return out.toString("ISO-8859-1");
        }
    }

    /** A phone and a device on one workstation: a real listener in front of a stub job server, and a PhoneLink to pair with it. */
    static final class Rig implements PhoneListener.Upstream {
        final File dir;
        final PhoneLinkCheck.Stub stub;
        final TestIdentity device, phoneKey;
        final PairingStore store;
        PhoneListener listener;
        final PhoneLink link;
        volatile List<String> addresses = new ArrayList<>(Arrays.asList("127.0.0.1"));

        final int[] ports;
        private final PhoneLinkCheck.PortHold[] holds;

        PhoneLink newPhone() throws IOException {
            return new PhoneLink(phoneKey, new File(dir, "phone"), PhoneLink.SYSTEM, new Random(), ports);
        }

        /**
         * {@code holds} are the reservations of the listed ports (PhoneLinkCheck.PortHold.shared): the rig owns them and closes them with
         * the listener. A port that a check stops the listener on and expects to be refused, or restarts the listener on, must be one of these:
         * a port picked and freed ("0", or a probe socket) can be taken by another process in between.
         */
        Rig(int[] ports, PhoneLinkCheck.PortHold... holds) throws Exception {
            this.holds = holds;
            try {
                dir = Files.createTempDirectory("client").toFile();
                stub = new PhoneLinkCheck.Stub();
                device = TestIdentity.make(dir, "device");
                phoneKey = TestIdentity.make(dir, "phone");
                store = new PairingStore(new File(dir, "pairing"));
                listener = new PhoneListener(device, store, this, ports);
                listener.start();
                this.ports = ports.clone();
                link = newPhone();
            } catch (Throwable failed) { for (PhoneLinkCheck.PortHold hold : holds) hold.close(); throw failed; }
        }

        /** A rig on one reserved port, for a check that stops the listener and brings it back on the same port, or needs that port to refuse. */
        static Rig restartable() throws Exception {
            PhoneLinkCheck.PortHold hold = PhoneLinkCheck.PortHold.shared();
            return new Rig(new int[] {hold.port}, hold);
        }

        /**
         * Stops the listener and waits until its port is really released: closing a ServerSocket leaves the port accepting connections and
         * unbindable until the accept thread has left accept() (see PhoneLinkCheck.awaitPorts). Without the wait, a call made right after
         * the stop can be answered, and a restart can fail to bind.
         */
        void stopListener() throws InterruptedException {
            listener.stop();
            PhoneLinkCheck.awaitPorts("accept", 0);
        }

        @Override public int port() { return stub.port(); }
        @Override public String token() { return PhoneLinkCheck.TOKEN; }
        volatile String name = "Test Tablet";
        @Override public String deviceName() { return name; }
        @Override public List<String> addresses() { return addresses; }
        volatile String tailscale;
        @Override public String tailscale() { return tailscale; }

        PhoneLink.Offer offer() throws Exception {
            PhoneListener.Pairing p = listener.openOffer();
            return new PhoneLink.Offer(Arrays.asList("127.0.0.1"), listener.port(), p.port, device.pin(), p.offer.code, "Test Tablet");
        }

        void pair() throws Exception { link.pair(PhoneLink.Offer.parse(offer().uri()), "Pixel 9"); }

        /**
         * Stops the loop and the listener. stopLoop runs on its own daemon thread with a 3 s limit: a link that is deadlocked (review N11)
         * would block this in a finally and turn a failed check into a hung run that only a timeout ends.
         */
        void close() {
            Thread stopper = new Thread(new Runnable() { @Override public void run() { link.stopLoop(); } }, "rig-stop-loop");
            stopper.setDaemon(true);
            stopper.start();
            try { stopper.join(3000); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            listener.stop();
            for (PhoneLinkCheck.PortHold hold : holds) hold.close();
        }
    }

    static String text(PhoneLink.Reply reply) { return new String(reply.body, StandardCharsets.UTF_8); }

    public static void main(String[] args) throws Exception {
        check("the phone waits longer for the reply to an import or a fork than for any other call", new Body() { @Override public void run() throws Exception {
            String id = "0123456789abcdef";
            for (String prefix : new String[] {"", "/vm"}) {
                expect(PhoneLink.readMillis("POST", prefix + "/v1/acp/sessions/import") == PhoneLink.LOAD_READ_MILLIS, "import " + prefix);
                expect(PhoneLink.readMillis("POST", prefix + "/v1/acp/sessions/" + id + "/fork?client=c" + id) == PhoneLink.LOAD_READ_MILLIS, "fork " + prefix);
                expect(PhoneLink.readMillis("POST", prefix + "/v1/acp/sessions/" + id + "/rpc?client=c" + id) == PhoneLink.READ_MILLIS, "rpc " + prefix);
                expect(PhoneLink.readMillis("POST", prefix + "/v1/acp/sessions") == PhoneLink.READ_MILLIS, "create " + prefix);
                expect(PhoneLink.readMillis("GET", prefix + "/v1/acp/sessions/import") == PhoneLink.READ_MILLIS, "a GET is not an import " + prefix);
                expect(PhoneLink.readMillis("POST", prefix + "/v1/acp/sessions/" + id + "/fork/x") == PhoneLink.READ_MILLIS, "only the exact route " + prefix);
            }
            expect(PhoneLink.LOAD_READ_MILLIS == 180_000 && PhoneListener.LOAD_SECONDS == 180, "the shared import/fork deadline is 180 s on both sides");
            expect(PhoneLink.LOAD_READ_MILLIS >= PhoneListener.LOAD_SECONDS * 1000, "the phone does not give up before the device's own limit");
            expect(PhoneListener.LOAD_SECONDS >= JobServer.LONG_OPERATION_SECONDS, "the device's listener does not cut an import or a fork before the backend's own watchdog does");
        } });

        check("a QR round-trips, and damaged or foreign codes are refused with a plain reason", new Body() { @Override public void run() throws Exception {
            String pin = pin43('A');
            PhoneLink.Offer offer = new PhoneLink.Offer(Arrays.asList("100.101.2.3", "192.168.1.20"), 8771, 51234, pin, "abcdefghijklmnop12345", "Kitchen Tablet \u00e9");
            String uri = offer.uri();
            expect(uri.length() < 200, "the QR text is " + uri.length() + " characters");
            PhoneLink.Offer back = PhoneLink.Offer.parse(uri);
            expect(back.addresses.equals(offer.addresses) && back.port == 8771 && back.pairingPort == 51234 && back.pin.equals(pin)
                && back.code.equals("abcdefghijklmnop12345") && back.name.equals("Kitchen Tablet \u00e9"), "round trip");
            for (String bad : new String[] {null, "", "http://x", "pba://pair/2?h=1.2.3.4", "pba://pair/1?h=&p=1&q=1&s=" + pin + "&k=abcdefghijklmnop",
                "pba://pair/1?h=1.2.3.4&p=0&q=1&s=" + pin + "&k=abcdefghijklmnop", "pba://pair/1?h=1.2.3.4&p=1&q=1&s=short&k=abcdefghijklmnop",
                "pba://pair/1?h=1.2.3.4&p=1&q=1&s=" + pin + "&k=x", "pba://pair/1?h=999.1.1.1&p=1&q=1&s=" + pin + "&k=abcdefghijklmnop",
                "pba://pair/1?h=1.2.3.4&p=1&q=1&s=" + pin + "&k=abcdefghijklmnop&n=%zz",
                "pba://pair/1?h=1.2.3.4&p=1&q=1&s=" + pin + "&k=abcdefghijklmnop&n=%4"}) {
                try { PhoneLink.Offer.parse(bad); expect(false, "must refuse: " + bad); } catch (IOException expected) { }
            }
        } });

        check("pairing from a QR stores a record that survives a restart of the phone's app", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                expect(r.link.connection().state == PhoneLink.State.NOT_PAIRED, "starts unpaired");
                r.pair();
                expect(r.link.connection().state == PhoneLink.State.CONNECTED, "connected after pairing");
                PhoneLink.Pairing p = r.link.paired();
                expect(p.deviceName.equals("Test Tablet") && p.devicePin.equals(r.device.pin()), "record");
                PhoneLink again = r.newPhone();
                expect(again.paired() != null && again.paired().devicePin.equals(r.device.pin()), "reloaded");
                expect(again.connection().state == PhoneLink.State.RECONNECTING, "a reloaded pairing starts as RECONNECTING until it connects");
                PhoneLink.Reply reply = again.call("GET", "/v1/health", null, null);
                expect(reply.status == 200 && text(reply).contains("\"ok\":true"), "a call works after reload: " + reply.status);
                expect(again.connection().state == PhoneLink.State.CONNECTED, "connected after the first call");
            } finally { r.close(); }
        } });

        check("the phone's own client reaches the sign-out route: POST /v1/accounts/pi/logout passes the listener and arrives at the job server (PR #163, 24 November 2026: the tablet answered 404)", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                byte[] body = "{\"confirm\":\"pi\",\"stop_tasks\":false}".getBytes(StandardCharsets.UTF_8);
                PhoneLink.Reply reply = r.link.call("POST", "/v1/accounts/pi/logout", body, null);
                expect(reply.status != 404, "the listener refused the sign-out route: " + reply.status + " " + text(reply));
                boolean arrived = false;
                synchronized (r.stub.heads) { for (String head : r.stub.heads) if (head.startsWith("POST /v1/accounts/pi/logout ")) arrived = true; }
                expect(arrived, "the job server never saw the sign-out: " + r.stub.heads);
            } finally { r.close(); }
        } });

        check("with the debug flag on every request is one PbaDebug line (route, status, time, lengths, the error), never a body, a query or a whole id; off, none", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            java.io.PrintStream real = System.err;
            java.io.ByteArrayOutputStream captured = new java.io.ByteArrayOutputStream();
            try {
                r.pair();
                System.setErr(new java.io.PrintStream(captured, true, "UTF-8"));
                Thread.sleep(1200); // the flag is read at most once a second
                r.link.call("GET", "/v1/health", null, null);
                expect(captured.size() == 0, "the flag is off: nothing may be logged: " + captured);
                System.setProperty("pba.debuglog", "1");
                Thread.sleep(1200);
                r.link.call("GET", "/v1/health", null, null);
                byte[] pasted = "{\"text\":\"PASTED-CODE-4711\"}".getBytes(StandardCharsets.UTF_8);
                r.link.call("POST", "/v1/logins/0123456789abcdef/input?code=QUERYSECRET", pasted, null);
                r.stopListener();
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "the stopped listener must not answer"); } catch (IOException expected) { }
                System.clearProperty("pba.debuglog");
                String raw = captured.toString("UTF-8");
                expect(raw.matches("(?s)(PbaDebug \\d{9,11}\\.\\d{3} [^\n]*\n)+"), "every line is stamped with its epoch: " + raw);
                String lines = raw.replaceAll("PbaDebug \\d{9,11}\\.\\d{3} ", "PbaDebug ");
                String[] each = lines.trim().split("\n");
                expect(lines.contains("PbaDebug link GET /v1/health -> 200 ") && lines.contains("ms in=0B out="), "a health line: " + lines);
                expect(lines.contains("PbaDebug link POST /v1/logins/0123../input? -> ") && lines.contains(" in=" + pasted.length + "B "), "the route with the id cut to four characters, the query as a bare ?, the body as its length: " + lines);
                expect(lines.contains(" no answer ") && lines.contains("error=UnreachableException: could not reach the device"), "a failed call says no answer and the error (nothing answered at any address: UnreachableException): " + lines);
                expect(lines.contains("link state RECONNECTING attempt=1"), "a state change is logged: " + lines);
                for (String secret : new String[] {"PASTED-CODE-4711", "QUERYSECRET", "0123456789abcdef"}) expect(!lines.contains(secret), secret + " must not be logged: " + lines);
                expect(each.length >= 4, "one line per request: " + lines);
            } finally { System.clearProperty("pba.debuglog"); System.setErr(real); r.close(); }
        } });

        check("a wrong code or an expired offer fails pairing with a plain reason and stores nothing", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                PhoneLink.Offer good = r.offer();
                PhoneLink.Offer wrong = new PhoneLink.Offer(good.addresses, good.port, good.pairingPort, good.pin, "wrongwrongwrongwrong1", good.name);
                try { r.link.pair(wrong, "Pixel"); expect(false, "a wrong code must fail"); } catch (IOException e) { expect(e.getMessage().contains("wrong or has expired"), e.getMessage()); }
                expect(r.link.paired() == null && r.link.connection().state == PhoneLink.State.NOT_PAIRED, "nothing stored");
                try { r.link.pair(new PhoneLink.Offer(good.addresses, good.port, good.pairingPort, pin43('B'), good.code, good.name), "Pixel"); expect(false, "a wrong device pin must fail"); }
                catch (IOException expected) { }
                expect(r.link.paired() == null, "nothing stored after a wrong pin");
            } finally { r.close(); }
        } });

        check("a call tries every address without waiting for a dead one, and the working one becomes last good", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                // 192.0.2.1 is TEST-NET-1: connects to it hang until the 3 s timeout. The working address is second in the list.
                PhoneLink.Pairing p = r.link.paired();
                PhoneLink phone = withAddresses(r, p, Arrays.asList("192.0.2.1", "127.0.0.1"));
                long t0 = System.nanoTime();
                PhoneLink.Reply reply = phone.call("GET", "/v1/health", null, null);
                long ms = (System.nanoTime() - t0) / 1_000_000;
                expect(reply.status == 200, "reply " + reply.status);
                expect(ms < 2000, "a dead first address must not cost its 3 s timeout: " + ms + " ms");
                expect("127.0.0.1".equals(phone.paired().lastGoodAddress), "last good is the one that worked");
                long t1 = System.nanoTime();
                phone.call("GET", "/v1/health", null, null);
                expect((System.nanoTime() - t1) / 1_000_000 < 700, "the last good address is tried first the next time");
            } finally { r.close(); }
        } });

        check("a listener killed and restarted is found again, on the same port and on another, with no call from the user", new Body() { @Override public void run() throws Exception {
            // Both ports are reserved for the whole check (shared holds): the listener binds them, nobody else can take one while it is free.
            PhoneLinkCheck.PortHold keepA = PhoneLinkCheck.PortHold.shared(), keepB = PhoneLinkCheck.PortHold.shared();
            int a = keepA.port, b = keepB.port;
            Rig r = new Rig(new int[] {a, b}, keepA, keepB);
            try {
                r.pair();
                expect(r.listener.port() == a, "first on a");
                r.stopListener();
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "must fail while the listener is down"); } catch (IOException expected) { }
                expect(r.link.connection().state == PhoneLink.State.RECONNECTING && r.link.connection().attempt == 1, "RECONNECTING after one failure");
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {a, b});
                r.listener.start();
                expect(r.link.call("GET", "/v1/health", null, null).status == 200, "found again on the same port");
                expect(r.link.connection().state == PhoneLink.State.CONNECTED, "CONNECTED again");
                // Now the listener comes back on the other port only: the phone finds it by key, not by port.
                r.stopListener();
                ServerSocket holdA = listenOn(a);
                try {
                    r.listener = new PhoneListener(r.device, r.store, r, new int[] {a, b});
                    expect(r.listener.start() == b, "restarted on b");
                    PhoneLink.Reply reply = r.newPhone().call("GET", "/v1/health", null, null);
                    expect(reply.status == 200, "found on the other port");
                    expect(r.link.call("GET", "/v1/health", null, null).status == 200 && r.link.paired().lastPort == b, "last port updated to b");
                } finally { holdA.close(); }
            } finally { r.close(); }
        } });

        check("the state sequence is CONNECTED, RECONNECTING, CONNECTED", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                final List<PhoneLink.State> seen = Collections.synchronizedList(new ArrayList<PhoneLink.State>());
                r.link.addListener(new PhoneLink.Listener() { @Override public void onConnection(PhoneLink.Connection c) { seen.add(c.state); } });
                int port = r.listener.port();
                r.stopListener();
                try { r.link.call("GET", "/v1/health", null, null); } catch (IOException expected) { }
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {port});
                r.listener.start();
                r.link.call("GET", "/v1/health", null, null);
                expect(seen.equals(Arrays.asList(PhoneLink.State.RECONNECTING, PhoneLink.State.CONNECTED)), "saw " + seen);
            } finally { r.close(); }
        } });

        check("a sink that asks for the declared length gets it before the first body byte and may decline: nothing is written, and it says so", new Body() { @Override public void run() throws Exception {
            class Probe extends java.io.ByteArrayOutputStream implements PhoneLink.Lengthed {
                final boolean accept;
                long told = -2;
                int calls;
                Probe(boolean accept) { this.accept = accept; }
                @Override public boolean declared(long length) { calls++; told = length; return accept; }
            }
            byte[] body = "0123456789".getBytes(StandardCharsets.ISO_8859_1);
            byte[] withLength = ("HTTP/1.0 200 OK\r\nContent-Length: 10\r\n\r\n0123456789").getBytes(StandardCharsets.ISO_8859_1);
            byte[] noLength = ("HTTP/1.0 200 OK\r\n\r\n0123456789").getBytes(StandardCharsets.ISO_8859_1);
            Probe declines = new Probe(false);
            try { PhoneLink.readReply(new java.io.ByteArrayInputStream(withLength), declines); expect(false, "a declined body ends the download"); }
            catch (PhoneLink.DownloadException declined) { expect(declined.declined && !declined.tooLarge, "marked declined"); }
            expect(declines.told == 10 && declines.size() == 0 && declines.calls == 1, "told " + declines.told + ", wrote " + declines.size());
            Probe absent = new Probe(false);
            try { PhoneLink.readReply(new java.io.ByteArrayInputStream(noLength), absent); expect(false, "declined"); } catch (PhoneLink.DownloadException declined) { }
            expect(absent.told == -1 && absent.size() == 0, "no Content-Length is told as -1: " + absent.told);
            Probe accepts = new Probe(true);
            PhoneLink.readReply(new java.io.ByteArrayInputStream(withLength), accepts);
            expect(accepts.told == 10 && Arrays.equals(accepts.toByteArray(), body), "accepted: the body arrives whole");
            Probe notFound = new Probe(false);
            PhoneLink.Reply refused = PhoneLink.readReply(new java.io.ByteArrayInputStream("HTTP/1.0 404 Not Found\r\nContent-Length: 2\r\n\r\n{}".getBytes(StandardCharsets.ISO_8859_1)), notFound);
            expect(refused.status == 404 && notFound.calls == 0, "a refusal is not a body: the sink is not asked");
        } });

        check("a revoked phone ends in UNPAIRED after one 403, and the loop makes no further attempts", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                String id = r.store.phones().get(0).id;
                r.listener.unpair(id);
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "must be refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED");
                int before = r.stub.heads.size();
                r.link.startLoop();
                Thread.sleep(600);
                r.link.reconnectNow();
                Thread.sleep(400);
                expect(r.stub.heads.size() == before, "nothing may reach the job server");
                // The loop itself must have ended on the 403.
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "still UNPAIRED");
            } finally { r.close(); }
        } });

        check("a revocation is written to disk: a new process reads it as UNPAIRED, never as RECONNECTING, and makes no request; the revocation hook ran at the transition", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                final int[] hooked = {0};
                r.link.setRevocationHook(new Runnable() { @Override public void run() { hooked[0]++; } });
                r.listener.unpair(r.store.phones().get(0).id);
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "must be refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(hooked[0] == 1, "the hook ran once at the 403: " + hooked[0]);
                expect(r.link.paired() != null && r.link.paired().revoked, "the pairing in memory is marked");
                expect(PhoneLink.livePin(r.link.paired(), r.link.connection()) == null, "no live pin");
                String onDisk = new String(Files.readAllBytes(new File(r.dir, "phone/pairing.json").toPath()), java.nio.charset.StandardCharsets.UTF_8);
                expect(onDisk.contains("\"revoked\":true") || onDisk.contains("\"revoked\": true"), "marked on disk: " + onDisk);
                PhoneLink again = r.newPhone(); // a new process: fresh objects reading the disk
                int before = r.stub.heads.size();
                expect(again.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED at start, not RECONNECTING: " + again.connection().state);
                expect(again.paired() != null && again.paired().revoked && PhoneLink.livePin(again.paired(), again.connection()) == null, "revoked, no live pin");
                try { again.call("GET", "/v1/health", null, null); expect(false, "must be refused"); } catch (PhoneLink.NotPairedException expected) { }
                try { again.learnTailscaleAddresses(); expect(false, "must be refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(r.stub.heads.size() == before, "nothing reached the job server");
                final int[] found = {0};
                again.setRevocationHook(new Runnable() { @Override public void run() { found[0]++; } });
                expect(found[0] == 1, "a hook set on a pairing found revoked on disk runs at once: " + found[0]);
            } finally { r.close(); }
        } });

        check("a refusal that comes back after the pairing was made again changes nothing: not the new pairing, its record, the copies or the connection", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                PhoneLink.Pairing old = r.link.paired();
                final int[] hooked = {0};
                r.link.setRevocationHook(new Runnable() { @Override public void run() { hooked[0]++; } });
                r.pair(); // made again with the same device: another pairing
                PhoneLink.Pairing fresh = r.link.paired();
                expect(fresh.generation != old.generation, "a new pairing has its own number");
                expect(!r.link.revoked(old, true), "the old request's 403, late: not applied (the caller gets a plain failure, StaleAnswerException, not a refusal)");
                expect(!r.link.paired().revoked && r.link.connection().state == PhoneLink.State.CONNECTED, "the new pairing stands: " + r.link.connection().state);
                expect(hooked[0] == 0, "the copies were not purged");
                String onDisk = new String(Files.readAllBytes(new File(r.dir, "phone/pairing.json").toPath()), StandardCharsets.UTF_8);
                expect(!onDisk.contains("revoked"), "the record is not marked: " + onDisk);
                expect(r.link.revoked(fresh, true), "its own refusal does apply"); //
                expect(r.link.paired().revoked && hooked[0] == 1, "the pairing that issued the request is the one revoked");
            } finally { r.close(); }
        } });

        check("a success that comes back after the pairing was forgotten or made again writes nothing", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                PhoneLink.Pairing old = r.link.paired();
                expect(!PhoneLink.NotPairedException.class.isInstance(new PhoneLink.StaleAnswerException()), "a stale answer is no NotPairedException: AcpOpen does not purge, the loop does not stop");
                PhoneLink.Attempt answer = new PhoneLink.Attempt(new PhoneLink.Reply(200, new byte[0]), "10.9.9.9", 4242);
                File record = new File(r.dir, "phone/pairing.json");
                r.link.forget();
                expect(!record.exists(), "forgotten");
                r.link.succeeded(old, answer);
                expect(!record.exists() && r.link.paired() == null, "a late success does not bring the pairing back");
                expect(r.link.connection().state == PhoneLink.State.NOT_PAIRED, "still not paired: " + r.link.connection().state);
                r.pair();
                int port = r.link.paired().lastPort;
                String before = new String(Files.readAllBytes(record.toPath()), StandardCharsets.UTF_8);
                r.link.succeeded(old, answer);
                expect(r.link.paired().lastPort == port && before.equals(new String(Files.readAllBytes(record.toPath()), StandardCharsets.UTF_8)), "nor does it write an old pairing's address into the new one");
                r.link.succeeded(r.link.paired(), answer);
                expect(r.link.paired().lastPort == 4242 && "10.9.9.9".equals(r.link.paired().lastGoodAddress), "its own does");
            } finally { r.close(); }
        } });

        check("a refusal whose record cannot be written deletes the record: no restart can load a pairing the device refused; the copies go after the record is settled", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                File record = new File(r.dir, "phone/pairing.json");
                expect(new File(record.getPath() + ".tmp").mkdir(), "the write of the record will fail (its temporary file is a folder)");
                final boolean[] marked = {false}, existed = {false};
                r.link.setRevocationHook(new Runnable() { @Override public void run() { marked[0] = r.link.paired().revoked; existed[0] = record.exists(); } });
                r.listener.unpair(r.store.phones().get(0).id);
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(marked[0] && !existed[0], "the record was settled (the unmarkable one deleted) and the mark was in memory before the copies were deleted: " + marked[0] + " " + existed[0]);
                expect(!record.exists(), "the record that could not be marked was deleted");
                expect(r.link.paired().revoked && r.link.connection().state == PhoneLink.State.UNPAIRED, "this process refuses");
                PhoneLink again = r.newPhone();
                expect(again.paired() == null && again.connection().state == PhoneLink.State.NOT_PAIRED, "a restart has no pairing to load");
            } finally { r.close(); }
        } });

        check("a refusal whose record can neither be marked nor deleted: this process refuses; after a restart the old record is not live until the device answers it", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            File folder = new File(r.dir, "phone");
            try {
                r.pair();
                File record = new File(folder, "pairing.json");
                final int[] hooked = {0};
                r.link.setRevocationHook(new Runnable() { @Override public void run() { hooked[0]++; } });
                r.listener.unpair(r.store.phones().get(0).id);
                expect(folder.setWritable(false), "the folder of the record is made read-only: the write and the deletion both fail");
                boolean blocked;
                try { blocked = !new File(folder, "probe").createNewFile(); } catch (IOException denied) { blocked = true; } // a refused create is the block itself
                if (!blocked) { new File(folder, "probe").delete(); folder.setWritable(true); expect(true, "skipped: this user ignores folder permissions"); return; }
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(hooked[0] == 1, "the copies go once: " + hooked[0]);
                expect(r.link.paired().revoked && PhoneLink.livePin(r.link.paired(), r.link.connection()) == null, "this process refuses");
                expect(record.exists(), "the old record is still there (nothing could be written or deleted)");
                PhoneLink again = r.newPhone();
                expect(again.paired() != null && !again.paired().revoked, "a restart reads the old, unmarked record");
                expect(PhoneLink.livePin(again.paired(), again.connection()) == null, "but it is not live: a receiver's earlier grant is refused until the device answers it");
                PhoneLink answered = r.newPhone(); // another process on the same old record, read before the device's refusal is learned
                folder.setWritable(true);
                try { again.call("GET", "/v1/health", null, null); expect(false, "the device refuses it again"); } catch (PhoneLink.NotPairedException expected) { }
                expect(again.paired().revoked, "and now it is marked");
                answered.succeeded(answered.paired(), new PhoneLink.Attempt(new PhoneLink.Reply(200, new byte[0]), "127.0.0.1", 1));
                expect(PhoneLink.livePin(answered.paired(), answered.connection()) != null, "a pairing the device answered is live");
            } finally { folder.setWritable(true); r.close(); }
        } });

        check("a pairing made again while a revocation is cleaning up waits for the cleanup: the cleanup is the revoked pairing's alone", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                final long revokedGeneration = r.link.paired().generation;
                final long[] seenInHook = {-1};
                final boolean[] replacedInHook = {true};
                final Thread[] replacement = {null};
                final Throwable[] failed = {null};
                r.link.setRevocationHook(new Runnable() { @Override public void run() {
                    replacement[0] = new Thread(new Runnable() { @Override public void run() { try { r.pair(); } catch (Throwable t) { failed[0] = t; } } }, "replacement");
                    replacement[0].start();
                    try { Thread.sleep(400); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
                    seenInHook[0] = r.link.paired().generation;
                    replacedInHook[0] = r.link.paired().generation != revokedGeneration;
                } });
                r.listener.unpair(r.store.phones().get(0).id);
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(!replacedInHook[0] && seenInHook[0] == revokedGeneration, "no replacement existed while the cleanup ran: " + seenInHook[0]);
                replacement[0].join(10000);
                expect(failed[0] == null, "the replacement paired afterwards: " + failed[0]);
                expect(r.link.paired().generation != revokedGeneration && !r.link.paired().revoked, "and it stands");
            } finally { r.close(); }
        } });

        check("the /gw/v1/info poll of the loop that learns a 403 marks the pairing revoked on disk too", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.listener.unpair(r.store.phones().get(0).id);
                r.link.startLoop();
                long end = System.currentTimeMillis() + 5000;
                while (r.link.connection().state != PhoneLink.State.UNPAIRED && System.currentTimeMillis() < end) Thread.sleep(50);
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED");
                PhoneLink again = r.newPhone();
                expect(again.connection().state == PhoneLink.State.UNPAIRED && again.paired().revoked, "a restart reads it as revoked: " + again.connection().state);
            } finally { r.close(); }
        } });

        check("a pairing made after a revocation is in force again (not marked)", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.listener.unpair(r.store.phones().get(0).id);
                try { r.link.call("GET", "/v1/health", null, null); } catch (PhoneLink.NotPairedException expected) { }
                r.pair();
                expect(!r.link.paired().revoked && PhoneLink.livePin(r.link.paired(), r.link.connection()) != null, "paired again: " + r.link.connection().state);
                expect(!r.newPhone().paired().revoked, "and on disk");
            } finally { r.close(); }
        } });

        check("a revocation during RECONNECTING ends in UNPAIRED once the device is back", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                int port = r.listener.port();
                r.stopListener();
                try { r.link.call("GET", "/v1/health", null, null); } catch (IOException expected) { }
                expect(r.link.connection().state == PhoneLink.State.RECONNECTING, "RECONNECTING");
                r.store.unpair(r.store.phones().get(0).id); // revoked while the phone could not reach the device
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {port});
                r.listener.start();
                try { r.link.call("GET", "/v1/health", null, null); expect(false, "must be refused"); } catch (PhoneLink.NotPairedException expected) { }
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED");
            } finally { r.close(); }
        } });

        check("a device with a new key (reset) is never trusted silently: the phone stays RECONNECTING", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                int port = r.listener.port();
                r.stopListener();
                TestIdentity reset = TestIdentity.make(r.dir, "device2");
                PhoneListener impostor = new PhoneListener(reset, new PairingStore(new File(r.dir, "pairing2")), r, new int[] {port});
                impostor.start();
                try {
                    int before = r.stub.heads.size();
                    try { r.link.call("GET", "/v1/health", null, null); expect(false, "must not talk to a different key"); } catch (PhoneLink.NotPairedException wrong) { expect(false, "a new key is not a 403"); } catch (IOException expected) { }
                    expect(r.link.connection().state == PhoneLink.State.RECONNECTING, "RECONNECTING, not UNPAIRED and not CONNECTED");
                    expect(r.stub.heads.size() == before, "nothing may be sent to the impostor's upstream");
                    expect(r.link.paired().devicePin.equals(r.device.pin()), "the pinned key is unchanged");
                } finally { impostor.stop(); }
            } finally { r.close(); }
        } });

        check("backoff follows 1, 2, 4, 8, 15, 30 s with at most 20 percent jitter and then stays at 30", new Body() { @Override public void run() throws Exception {
            File dir = Files.createTempDirectory("backoff").toFile();
            PhoneLink link = new PhoneLink(TestIdentity.make(dir, "p"), new File(dir, "phone"), PhoneLink.SYSTEM, new Random(7));
            long[] expected = {1, 2, 4, 8, 15, 30, 30, 30};
            for (int round = 0; round < 50; round++) {
                for (int failures = 1; failures <= expected.length; failures++) {
                    long ms = link.backoffMillis(failures), base = expected[failures - 1] * 1000;
                    expect(ms >= base * 0.8 - 1 && ms <= base * 1.2 + 1, "failures=" + failures + " gave " + ms + " ms, base " + base);
                }
            }
        } });

        check("the loop retries a down device with backoff and reconnects by itself when it returns; reconnectNow cuts the wait", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                int port = r.listener.port();
                r.stopListener();
                r.link.startLoop();
                long deadline = System.currentTimeMillis() + 8000;
                while (r.link.connection().state != PhoneLink.State.RECONNECTING && System.currentTimeMillis() < deadline) Thread.sleep(50);
                expect(r.link.connection().state == PhoneLink.State.RECONNECTING, "the loop must notice the outage");
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {port});
                r.listener.start();
                long t0 = System.nanoTime();
                r.link.reconnectNow();
                deadline = System.currentTimeMillis() + 8000;
                while (r.link.connection().state != PhoneLink.State.CONNECTED && System.currentTimeMillis() < deadline) Thread.sleep(50);
                expect(r.link.connection().state == PhoneLink.State.CONNECTED, "the loop must reconnect by itself");
                expect((System.nanoTime() - t0) / 1_000_000 < 3000, "reconnectNow must not wait out the backoff");
            } finally { r.close(); }
        } });

        check("a stranger service on a listed port is skipped: the phone finds the device by its key on the next port", new Body() { @Override public void run() throws Exception {
            // The strangers listen on ports of their own from the start, so nothing can take them; the device's port is reserved by the rig.
            final ServerSocket plain = new ServerSocket(0), silent = new ServerSocket(0);
            final int a = plain.getLocalPort(), b = silent.getLocalPort();
            Thread talker = new Thread(new Runnable() { @Override public void run() {
                while (true) {
                    try (java.net.Socket s = plain.accept()) { s.getOutputStream().write("HTTP/1.0 200 OK\r\n\r\nhello".getBytes(StandardCharsets.US_ASCII)); }
                    catch (IOException closed) { return; }
                }
            } });
            Thread mute = new Thread(new Runnable() { @Override public void run() {
                while (true) { try { silent.accept().close(); } catch (IOException closed) { return; } }
            } });
            talker.setDaemon(true); mute.setDaemon(true); talker.start(); mute.start();
            Rig r = Rig.restartable();
            int c = r.listener.port();
            try {
                r.pair();
                // The phone's list is a, b, c: two strangers, then the device. Its record says a, as after a restart on another port.
                PhoneLink phone = new PhoneLink(r.phoneKey, new File(r.dir, "phone"), PhoneLink.SYSTEM, new Random(), new int[] {a, b, c});
                PhoneLink.Reply reply = phone.call("GET", "/v1/health", null, null);
                expect(reply.status == 200 && text(reply).contains("\"ok\":true"), "must reach the device through the strangers: " + reply.status);
                expect(phone.paired().lastPort == c, "the working port is remembered: " + phone.paired().lastPort);
            } finally { r.close(); plain.close(); silent.close(); }
        } });

        check("the phone learns the device's new addresses after a call", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "100.101.2.3", "192.168.1.77"));
                r.link.learnAddresses();
                expect(r.link.paired().addresses.equals(Arrays.asList("100.101.2.3", "192.168.1.77", "127.0.0.1")) || r.link.paired().addresses.containsAll(Arrays.asList("100.101.2.3", "192.168.1.77")),
                    "addresses: " + r.link.paired().addresses);
                expect(r.link.paired().addresses.get(0).equals("100.101.2.3"), "Tailscale first: " + r.link.paired().addresses);
            } finally { r.close(); }
        } });

        check("the phone learns what the device says about its own Tailscale, keeps the device's Tailscale address when it is off, and an older device that says nothing is never reported off", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.link.learnAddresses();
                expect(!r.link.hostTailscaleOff(), "a device that says nothing is not off");
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "100.101.2.3"));
                r.tailscale = "on";
                r.link.learnAddresses();
                expect(!r.link.hostTailscaleOff() && r.link.tailscaleAddresses().equals(Arrays.asList("100.101.2.3")), "on: " + r.link.paired().addresses);
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "192.168.1.77"));
                r.tailscale = "off";
                r.link.learnAddresses();
                expect(r.link.hostTailscaleOff(), "said off");
                expect(r.link.tailscaleAddresses().equals(Arrays.asList("100.101.2.3")) && r.link.paired().addresses.contains("192.168.1.77"), "the Tailscale address is kept: " + r.link.paired().addresses);
                r.tailscale = "not_installed";
                r.link.learnAddresses();
                expect(r.link.hostTailscaleOff(), "not installed counts as off");
                r.tailscale = "on";
                r.link.learnAddresses();
                expect(!r.link.hostTailscaleOff(), "back on");
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "100.64.9.9")); // a 100.x address that may be a carrier's or a LAN's, from a spare phone whose Tailscale is off
                r.tailscale = "off";
                r.link.learnAddresses();
                expect(r.link.tailscaleAddresses().containsAll(Arrays.asList("100.101.2.3", "100.64.9.9")), "the confirmed Tailscale route stays and the advertised address stays a candidate: " + r.link.paired().addresses);
                r.tailscale = null; // an info reply with no supported word: unknown again, never the old answer
                r.link.learnAddresses();
                expect(!r.link.hostTailscaleOff(), "no word: unknown");
                r.tailscale = "off";
                r.link.learnAddresses();
                expect(r.link.hostTailscaleOff(), "off again");
                r.link.forget();
                r.pair(); // the same device, made again: another pairing generation
                expect(!r.link.hostTailscaleOff(), "a pairing made again starts with the status unknown, not the old pairing's answer");
            } finally { r.close(); }
        } });

        check("the phone knows when the device last answered, keeps it across a restart of the app, and a failed call does not move it", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                expect(r.link.lastAnsweredMillis() == 0, "nothing before pairing");
                long before = System.currentTimeMillis();
                r.pair();
                long paired = r.link.lastAnsweredMillis();
                expect(paired >= before && paired <= System.currentTimeMillis(), "pairing is an answer: " + paired);
                Thread.sleep(20);
                r.link.call("GET", "/gw/v1/info", null, null);
                long answered = r.link.lastAnsweredMillis();
                expect(answered > paired, "a call is an answer");
                expect(r.newPhone().lastAnsweredMillis() == answered, "kept in the record: a restart of the app still knows it");
                Thread.sleep(20);
                r.link.reachAt(Arrays.asList("127.0.0.1")); // the away test's request: it leaves the state and addresses alone but it is an answer for "Last reached" (review of #192)
                expect(r.link.lastAnsweredMillis() > answered && r.link.connection().state == PhoneLink.State.CONNECTED, "the away test's request is an answer too");
                answered = r.link.lastAnsweredMillis();
                r.stopListener();
                boolean failed = false;
                try { r.link.call("GET", "/gw/v1/info", null, null); } catch (IOException expected) { failed = true; }
                expect(failed && r.link.connection().state == PhoneLink.State.RECONNECTING && r.link.lastAnsweredMillis() == answered, "a failed call is not an answer");
                r.link.forget();
                expect(r.link.lastAnsweredMillis() == 0, "forgotten with the pairing");
            } finally { r.close(); }
        } });

        check("a silent device is given up after one connect timeout, not one per port, and the outage is dated from the start of the attempt that failed", new Body() { @Override public void run() throws Exception {
            List<java.net.Socket> held = new ArrayList<>();
            List<ServerSocket> silent = new ArrayList<>();
            Rig r = Rig.restartable();
            try {
                for (int i = 0; i < 3; i++) silent.add(silentPort(held));
                r.pair();
                int[] ports = new int[3];
                for (int i = 0; i < 3; i++) ports[i] = silent.get(i).getLocalPort();
                PhoneLink phone = new PhoneLink(r.phoneKey, new File(r.dir, "phone"), PhoneLink.SYSTEM, new Random(), ports); // the stored last port is the listener's: it answers first
                phone.call("GET", "/gw/v1/info", null, null);
                expect(phone.connection().state == PhoneLink.State.CONNECTED, "the listener answers while it is up");
                r.stopListener(); // the last port now refuses at once; the three others drop every connection
                long started = System.currentTimeMillis();
                boolean unreachable = false;
                try { phone.call("GET", "/gw/v1/info", null, null); } catch (PhoneLink.UnreachableException expected) { unreachable = true; }
                long took = System.currentTimeMillis() - started;
                expect(unreachable, "no address answered: the failure says so");
                expect(took >= 2_500 && took < 7_500, "one silent port costs one connect timeout and the others only FOLLOW_MILLIS each (three timeouts used to cost about 9 s, and none may be skipped): " + took + " ms");
                PhoneLink.Connection down = phone.connection();
                expect(down.state == PhoneLink.State.RECONNECTING && down.attempt == 1 && down.sinceMillis >= started && down.sinceMillis <= started + 500,
                    "the outage counts from the start of the attempt, not its end: since " + (down.sinceMillis - started) + " ms after it began, attempt " + down.attempt);
            } finally {
                for (ServerSocket each : silent) try { each.close(); } catch (IOException ignored) { }
                for (java.net.Socket each : held) try { each.close(); } catch (IOException ignored) { }
                r.close();
            }
        } });

        check("a device that moved to another port is still found when the old port is silent", new Body() { @Override public void run() throws Exception {
            List<java.net.Socket> held = new ArrayList<>();
            ServerSocket silent = null;
            Rig r = Rig.restartable();
            try {
                silent = silentPort(held);
                r.pair();
                File record = new File(new File(r.dir, "phone"), "pairing.json");
                String text = new String(Files.readAllBytes(record.toPath()), StandardCharsets.UTF_8);
                Files.write(record.toPath(), text.replaceAll("\"last_port\"\\s*:\\s*\\d+", "\"last_port\":" + silent.getLocalPort()).getBytes(StandardCharsets.UTF_8)); // the phone remembers the old, now silent, port
                PhoneLink phone = new PhoneLink(r.phoneKey, new File(r.dir, "phone"), PhoneLink.SYSTEM, new Random(), new int[] {silent.getLocalPort(), r.ports[0]});
                long started = System.currentTimeMillis();
                PhoneLink.Reply reply = phone.call("GET", "/gw/v1/info", null, null);
                expect(reply.status == 200 && phone.connection().state == PhoneLink.State.CONNECTED, "the listener on the later port answered: " + reply.status);
                expect(System.currentTimeMillis() - started < 6_000, "after one timeout the later port is tried at once");
            } finally {
                if (silent != null) try { silent.close(); } catch (IOException ignored) { }
                for (java.net.Socket each : held) try { each.close(); } catch (IOException ignored) { }
                r.close();
            }
        } });

        check("an existing pairing learns the device's new name from its info reply, and keeps it after a restart of the phone", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                expect(r.link.paired().deviceName.equals("Test Tablet"), "paired under the old name");
                r.name = "Kitchen Tablet";
                r.link.learnAddresses();
                expect(r.link.paired().deviceName.equals("Kitchen Tablet"), "learned: " + r.link.paired().deviceName);
                expect(r.newPhone().paired().deviceName.equals("Kitchen Tablet"), "saved: " + r.newPhone().paired().deviceName);
                r.name = "";
                r.link.learnAddresses();
                expect(r.link.paired().deviceName.equals("Kitchen Tablet"), "a blank name from the device never erases the one known: " + r.link.paired().deviceName);
            } finally { r.close(); }
        } });

        check("unpairing from the phone removes it on the device, then locally; if the device is unreachable the pairing is kept", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                int port = r.listener.port();
                r.stopListener();
                try { r.link.unpairSelf(); expect(false, "must fail while the device is down"); } catch (IOException expected) { }
                expect(r.link.paired() != null, "the pairing is kept when the device could not be told");
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {port});
                r.listener.start();
                r.link.unpairSelf();
                expect(r.link.paired() == null && r.store.phones().isEmpty(), "removed on both sides");
                expect(r.link.connection().state == PhoneLink.State.NOT_PAIRED, "NOT_PAIRED");
            } finally { r.close(); }
        } });

        check("F1: with two reachable addresses and a slow job server, one POST is delivered once, not once per address", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                // Two addresses that both reach the same listener (127.0.0.1 and 127.0.0.2 are both loopback). The stub answers after
                // 700 ms, longer than the 250 ms stagger, so a client that sends before choosing would send the POST twice.
                r.stub.delayMillis = 700;
                PhoneLink phone = withAddresses(r, r.link.paired(), Arrays.asList("127.0.0.1", "127.0.0.2"));
                int before = r.stub.heads.size();
                PhoneLink.Reply reply = phone.call("POST", "/v1/jobs", "{\"harness\":\"codex\",\"prompt\":\"x\"}".getBytes(StandardCharsets.UTF_8), "0123456789abcdef0123");
                expect(reply.status == 200, "reply " + reply.status);
                Thread.sleep(1200); // a duplicate, if there were one, would have arrived by now
                int delivered = r.stub.heads.size() - before;
                expect(delivered == 1, "the POST reached the job server " + delivered + " times; it must be exactly once");
            } finally { r.stub.delayMillis = 0; r.close(); }
        } });

        check("F2: the Idempotency-Key reaches the job server; a repeated or malformed one is refused, never dropped", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                String key = "retry-key-0123456789abcd";
                expect(r.link.call("POST", "/v1/jobs", "{}".getBytes(StandardCharsets.UTF_8), key).status == 200, "relayed");
                String head = r.stub.heads.get(r.stub.heads.size() - 1);
                expect(head.contains("Idempotency-Key: " + key + "\r\n"), "the key must be forwarded: " + head.replace("\r\n", "|"));
                // Refused, not dropped: each of these must be a 400 from the listener and must not reach the job server.
                int before = r.stub.heads.size();
                String body = "{}";
                String[] bad = {
                    "Idempotency-Key: " + key + "\r\nIdempotency-Key: " + key + "\r\n",   // repeated: ambiguous
                    "Idempotency-Key: short\r\n",                                           // too short
                    "Idempotency-Key: bad key with spaces 0123456789\r\n",                  // not the alphabet
                    "Idempotency-Key: " + key + "%0d%0aX: y\r\n"                           // an attempt to smuggle a line
                };
                for (String header : bad) {
                    String request = "POST /v1/jobs HTTP/1.0\r\nContent-Type: application/json\r\n" + header + "Content-Length: " + body.length() + "\r\n\r\n" + body;
                    String reply = rawCall(r, request);
                    expect(reply.startsWith("HTTP/1.0 400"), "must be refused: " + header.replace("\r\n", "|") + " got " + reply.split("\r\n")[0]);
                }
                expect(r.stub.heads.size() == before, "a refused request must not reach the job server");
                // A quoted key is the same key.
                String quoted = "POST /v1/jobs HTTP/1.0\r\nContent-Type: application/json\r\nIdempotency-Key: \"" + key + "\"\r\nContent-Length: 2\r\n\r\n{}";
                expect(rawCall(r, quoted).startsWith("HTTP/1.0 200"), "a quoted key is accepted");
                expect(r.stub.heads.get(r.stub.heads.size() - 1).contains("Idempotency-Key: " + key + "\r\n"), "and forwarded unquoted");
            } finally { r.close(); }
        } });

        check("F3: a phone that unpairs itself has its other open connections cut, and its own reply still arrives", new Body() { @Override public void run() throws Exception {
            final Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.stub.delayMillis = 4000; // a /files-like request that is still in flight when the phone unpairs itself
                final String[] other = {null};
                Thread slow = new Thread(new Runnable() { @Override public void run() {
                    try { other[0] = String.valueOf(r.link.call("GET", "/v1/jobs/0123456789abcdef/files", null, null).status); }
                    catch (IOException cut) { other[0] = "cut"; }
                } });
                slow.start();
                Thread.sleep(500); // the slow request is now inside the relay
                r.stub.delayMillis = 0;
                PhoneLink second = r.newPhone();
                long t0 = System.nanoTime();
                second.unpairSelf(); // the unpair reply itself must arrive
                slow.join(8000);
                long took = (System.nanoTime() - t0) / 1_000_000;
                expect("cut".equals(other[0]), "the other connection was not cut: " + other[0] + " after " + took + " ms");
                expect(took < 3000, "it must be cut at once, not when the 4 s delay ends: " + took + " ms");
                expect(!r.store.isPaired(r.phoneKey.pin()), "removed");
            } finally { r.stub.delayMillis = 0; r.close(); }
        } });

        check("F9: a stalled job server reply is not given a second status line, and a short reply is refused by the phone", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                // The stub promises 1000 bytes, sends 10 and closes: a short reply, as a cut upstream would give.
                r.stub.shortReply = true;
                try { r.link.call("GET", "/v1/jobs/0123456789abcdef", null, null); expect(false, "a reply shorter than its Content-Length must fail"); }
                catch (IOException expected) { expect(expected.getMessage().contains("cut short"), "message: " + expected.getMessage()); }
                expect(!(r.link.connection().state == PhoneLink.State.UNPAIRED), "a cut reply is not an unpairing");
            } finally { r.stub.shortReply = false; r.close(); }
        } });

        check("A declared Content-Length ends the read: a stream that fails after the body (Android 10 on a JDK host's TLS 1.3 user_canceled) still gives the reply", new Body() { @Override public void run() throws Exception {
            final byte[] reply = "HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok".getBytes(StandardCharsets.ISO_8859_1);
            java.io.InputStream failsAfter = new java.io.InputStream() {
                int at;
                @Override public int read() throws IOException {
                    if (at >= reply.length) throw new IOException("Read error: alert after the body");
                    return reply[at++] & 0xff;
                }
                @Override public int read(byte[] into, int offset, int count) throws IOException {
                    if (at >= reply.length) throw new IOException("Read error: alert after the body");
                    int n = Math.min(count, reply.length - at);
                    System.arraycopy(reply, at, into, offset, n);
                    at += n;
                    return n;
                }
            };
            PhoneLink.Reply got = PhoneLink.readReply(failsAfter, null);
            expect(got.status == 200 && "ok".equals(new String(got.body, StandardCharsets.UTF_8)), "reply: " + got.status);
            java.io.ByteArrayOutputStream sink = new java.io.ByteArrayOutputStream();
            final byte[] again = reply.clone();
            java.io.InputStream second = new java.io.ByteArrayInputStream(again) {
                @Override public synchronized int read(byte[] into, int offset, int count) {
                    if (available() == 0) throw new IllegalStateException("read past the declared length");
                    return super.read(into, offset, count);
                }
            };
            PhoneLink.readReply(second, sink);
            expect("ok".equals(sink.toString("UTF-8")), "download sink: " + sink);
        } });

        check("N9: a record or an offer with no address is not a pairing, call fails with an IOException, and the reconnect loop does not die", new Body() { @Override public void run() throws Exception {
            File dir = Files.createTempDirectory("n9").toFile();
            TestIdentity key = TestIdentity.make(dir, "phone");
            File link = new File(dir, "link");
            link.mkdirs();
            // A record with a valid pin and no address, as a damaged or edited file would be.
            Files.write(new File(link, "pairing.json").toPath(), ("{\"version\":1,\"device_name\":\"d\",\"device_pin\":\"" + pin43('A')
                + "\",\"addresses\":[],\"last_port\":0}").getBytes(StandardCharsets.UTF_8));
            PhoneLink phone = new PhoneLink(key, link, PhoneLink.SYSTEM, new Random(), new int[] {8771});
            expect(phone.paired() == null, "a record with no address must load as not paired");
            expect(phone.connection().state == PhoneLink.State.NOT_PAIRED, "and the state is NOT_PAIRED: " + phone.connection().state);
            try { phone.call("GET", "/v1/health", null, null); expect(false, "call must fail"); }
            catch (PhoneLink.NotPairedException expected) { } // an IOException, not an IllegalArgumentException
            // An offer whose host list is only separators splits to nothing.
            for (String hosts : new String[] {",", ",,,", ""}) {
                try { PhoneLink.Offer.parse("pba://pair/1?h=" + hosts + "&p=8771&q=9000&s=" + pin43('A') + "&k=abcdefghijklmnop12345"); expect(false, "an offer with h=" + hosts + " must be refused"); }
                catch (IOException expected) { }
            }
            // The loop must survive a phone with no pairing (it idles) rather than end on an exception.
            phone.startLoop();
            Thread.sleep(800);
            boolean alive = false;
            for (Thread t : Thread.getAllStackTraces().keySet()) if (t.getName().equals("phone-link-loop") && t.isAlive()) alive = true;
            phone.stopLoop();
            expect(alive, "the reconnect loop thread must still be running");
        } });

        check("Greptile 1: a missing local key ends in UNPAIRED, but a Keystore that cannot be read right now is retried", new Body() { @Override public void run() throws Exception {
            final Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                // The phone's key is gone: a definite absence. No retry can work, so it is UNPAIRED and the loop ends.
                final boolean[] mode = {true}; // true: MissingKeyException, false: a plain IOException (the Keystore cannot be read now)
                Identity broken = new Identity() {
                    @Override public java.security.PrivateKey privateKey() throws IOException {
                        if (mode[0]) throw new Identity.MissingKeyException("the key pba-phone is missing");
                        throw new IOException("cannot open the Keystore");
                    }
                    @Override public java.security.cert.X509Certificate certificate() throws IOException { return r.phoneKey.certificate(); }
                    @Override public String pin() throws IOException { return r.phoneKey.pin(); }
                };
                PhoneLink lost = new PhoneLink(broken, new File(r.dir, "phone"), PhoneLink.SYSTEM, new Random(), r.ports);
                try { lost.call("GET", "/v1/health", null, null); expect(false, "must fail"); }
                catch (PhoneLink.NotPairedException expected) { expect(expected.getMessage().contains("must be paired again"), "message: " + expected.getMessage()); }
                expect(lost.connection().state == PhoneLink.State.UNPAIRED, "a lost key is UNPAIRED, not RECONNECTING: " + lost.connection().state);
                // Control: the same phone with a Keystore that merely cannot be read now keeps trying.
                mode[0] = false;
                PhoneLink flaky = new PhoneLink(broken, new File(r.dir, "phone"), PhoneLink.SYSTEM, new Random(), r.ports);
                try { flaky.call("GET", "/v1/health", null, null); expect(false, "must fail"); }
                catch (PhoneLink.NotPairedException unexpected) { expect(false, "a transient Keystore error must not be treated as unpaired"); }
                catch (IOException expected) { }
                expect(flaky.connection().state == PhoneLink.State.RECONNECTING, "a transient error stays RECONNECTING: " + flaky.connection().state);
            } finally { r.close(); }
        } });

        check("Greptile 2: stop then start straight away leaves exactly one reconnect loop", new Body() { @Override public void run() throws Exception {
            final Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                for (int round = 0; round < 5; round++) { r.link.startLoop(); r.link.stopLoop(); }
                r.link.startLoop();
                Thread.sleep(600); // an old loop that was only interrupted would be back in its wait by now
                int loops = 0;
                for (Thread t : Thread.getAllStackTraces().keySet()) if (t.getName().equals("phone-link-loop") && t.isAlive()) loops++;
                expect(loops == 1, "exactly one reconnect loop must run, found " + loops);
                // And two starts in a row are still one loop.
                r.link.startLoop();
                loops = 0;
                for (Thread t : Thread.getAllStackTraces().keySet()) if (t.getName().equals("phone-link-loop") && t.isAlive()) loops++;
                expect(loops == 1, "a second startLoop must not add one, found " + loops);
            } finally { r.close(); }
        } });

        check("Greptile 4: a pairing that cannot be saved is not kept, so memory and disk agree", new Body() { @Override public void run() throws Exception {
            if ("root".equals(System.getProperty("user.name"))) return; // root ignores directory permissions: the failure cannot be made
            final Rig r = new Rig(new int[] {0});
            File phoneDir = new File(r.dir, "phone2");
            try {
                PhoneLink phone = new PhoneLink(r.phoneKey, phoneDir, PhoneLink.SYSTEM, new Random(), r.ports);
                PhoneLink.Offer offer = r.offer();
                // Make the record directory unwritable after the phone started, so the device pairs it and then the save fails.
                expect(phoneDir.setWritable(false) && phoneDir.setExecutable(false), "could not make the directory unwritable");
                try { phone.pair(offer, "Pixel"); expect(false, "pair must fail when the record cannot be written"); }
                catch (IOException expected) { expect(expected.getMessage().contains("could not save"), "message: " + expected.getMessage()); }
                expect(phone.paired() == null, "the new pairing must not stay in memory when it was not saved");
                expect(phone.connection().state == PhoneLink.State.NOT_PAIRED, "state follows the record: " + phone.connection().state);
            } finally { phoneDir.setWritable(true); phoneDir.setExecutable(true); r.close(); }
        } });

        check("N11: a listener that holds the link's monitor and then calls reconnectNow does not deadlock against the loop's wake-up", new Body() { @Override public void run() throws Exception {
            final Rig r = Rig.restartable();
            try {
                r.pair();
                final PhoneLink link = r.link;
                link.startLoop();
                Thread.sleep(400); // the loop has made its first request and is in its wait for the next heartbeat
                // Listeners run while the link holds its monitor. This one stays there for 400 ms and then calls reconnectNow, which
                // needs the wake-up lock. In the first design that lock was a second monitor, and the loop held it while it called
                // current(), which needs the link's monitor: a listener waiting for the loop and the loop waiting for the listener
                // (review N11). The 400 ms window makes the interleaving certain instead of a matter of luck. Oracle: the JVM's own
                // deadlock detector, plus the call finishing.
                final boolean[] sleepNext = {true};
                link.addListener(new PhoneLink.Listener() { @Override public void onConnection(PhoneLink.Connection c) {
                    if (!sleepNext[0]) return;
                    sleepNext[0] = false;
                    try { Thread.sleep(400); } catch (InterruptedException stop) { return; }
                    link.reconnectNow();
                } });
                final Throwable[] failure = {null};
                final boolean[] finished = {false};
                Thread caller = new Thread(new Runnable() { @Override public void run() {
                    try {
                        r.stopListener();                                      // the device goes away, so the next call fails: RECONNECTING
                        try { link.call("GET", "/v1/health", null, null); } catch (IOException expected) { } // fires the listener, which sleeps
                        finished[0] = true;
                    } catch (Throwable error) { failure[0] = error; }
                } }, "n11-caller");
                caller.setDaemon(true);
                caller.start();
                Thread.sleep(120);        // the listener is now asleep inside the link's monitor
                link.reconnectNow();      // wakes the loop while the listener holds the monitor: the loop must not end up holding the other lock
                long deadline = System.currentTimeMillis() + 8000;
                while (caller.isAlive() && System.currentTimeMillis() < deadline) {
                    long[] dead = java.lang.management.ManagementFactory.getThreadMXBean().findDeadlockedThreads();
                    expect(dead == null, "the JVM reports " + (dead == null ? 0 : dead.length) + " deadlocked threads");
                    Thread.sleep(50);
                }
                expect(!caller.isAlive(), "the call did not finish in 8 s: the link is hung");
                expect(failure[0] == null, "the caller failed: " + failure[0]);
                expect(finished[0], "the call did not complete");
            } finally { r.close(); }
        } });

        // NOTE: this does NOT force the race of review N13 (a retired loop clearing the active loop's wake request needs it to run in the
        // instant between its request and its wait, which nothing here can schedule). A mutant that restores the shared flag passes it. It
        // checks a property that matters on its own: after churn, reconnectNow wakes the current loop at once instead of after its backoff.
        check("after loops have been stopped and started, reconnectNow reaches the current loop at once, not after its backoff (not a regression for N13)", new Body() { @Override public void run() throws Exception {
            final Rig r = Rig.restartable();
            try {
                r.pair();
                int port = r.listener.port();
                r.stopListener(); // the device is down, so the loop is retrying with a backoff of 1 s, 2 s, 4 s ...
                // Churn the loop so that retired generations exist, then let the current one settle into a long wait.
                for (int i = 0; i < 5; i++) { r.link.startLoop(); r.link.stopLoop(); }
                r.link.startLoop();
                long deadline = System.currentTimeMillis() + 15_000;
                while (r.link.connection().attempt < 3 && System.currentTimeMillis() < deadline) Thread.sleep(50); // now waiting about 4 s
                int before = r.link.connection().attempt;
                expect(before >= 3, "the loop should have failed a few times by now: " + before);
                long t0 = System.nanoTime();
                r.link.reconnectNow();
                long waited = 0;
                while (r.link.connection().attempt == before && waited < 3000) { Thread.sleep(25); waited = (System.nanoTime() - t0) / 1_000_000; }
                expect(r.link.connection().attempt > before, "reconnectNow was lost: no new attempt within 3 s (the backoff here is about 4 s)");
                expect(waited < 2500, "the new attempt took " + waited + " ms; it must not wait out the backoff");
                r.listener = new PhoneListener(r.device, r.store, r, new int[] {port}); // let the rig close cleanly
                r.listener.start();
            } finally { r.close(); }
        } });

        // --- the at-home test of the away setup: one request, to the Tailscale address first and then any stored address (owner, 28 November 2026) ---
        check("the away test asks the device's own Tailscale address first and then any stored address: with none of its own, or a dead one, a live home address answers it (a subnet route)", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            final List<String> lines = Collections.synchronizedList(new ArrayList<String>());
            r.listener.setLog(new PhoneListener.Log() { @Override public void line(String text) { lines.add(text); } });
            try {
                r.pair(); // the device lists 127.0.0.1 only: not a Tailscale address
                expect(r.link.tailscaleAddresses().isEmpty(), "no Tailscale address is stored: " + r.link.paired().addresses);
                lines.clear();
                expect("127.0.0.1".equals(r.link.reachViaTailscale()) && lines.size() == 1, "a device that never had Tailscale on answers at its home address: " + lines);
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "100.64.0.77"));
                r.link.learnAddresses();
                expect(r.link.tailscaleAddresses().equals(Arrays.asList("100.64.0.77")), "learned: " + r.link.paired().addresses);
                lines.clear();
                String answered = r.link.reachViaTailscale(); // 100.64.0.77 is nobody here; the stored 127.0.0.1 is the device (a stand-in for its home address reached over another Tailscale device's subnet route)
                expect("127.0.0.1".equals(answered), "the device answered at its other stored address: " + answered);
                expect(lines.size() == 1, "the device saw one connection: " + lines);
                expect(r.link.connection().state == PhoneLink.State.CONNECTED, "a test is not an outage: " + r.link.connection().state);
            } finally { r.close(); }
        } });

        check("a reached test returns the answering address, writes one connection line on the device, and changes no connection state or address", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            final List<String> lines = Collections.synchronizedList(new ArrayList<String>());
            r.listener.setLog(new PhoneListener.Log() { @Override public void line(String text) { lines.add(text); } });
            try {
                r.pair();
                PhoneLink.Pairing before = r.link.paired();
                PhoneLink.Connection state = r.link.connection();
                lines.clear();
                String address = r.link.reachAt(Arrays.asList("127.0.0.1"));
                expect("127.0.0.1".equals(address), "answered at " + address);
                expect(lines.size() == 1 && lines.get(0).contains("result=ok") && lines.get(0).contains("on=127.0.0.1:" + r.listener.port()), "one line: " + lines);
                PhoneLink.Pairing after = r.link.paired();
                expect(after.lastGoodAddress == before.lastGoodAddress || (before.lastGoodAddress != null && before.lastGoodAddress.equals(after.lastGoodAddress)), "last good address untouched");
                expect(after.addresses.equals(before.addresses), "stored addresses untouched");
                expect(r.link.connection() == state || r.link.connection().state == state.state, "state untouched");
            } finally { r.close(); }
        } });

        check("the away test asks for the device's key: a device with another key is no answer, not a revocation", new Body() { @Override public void run() throws Exception {
            PhoneLinkCheck.PortHold keepA = PhoneLinkCheck.PortHold.shared(), keepB = PhoneLinkCheck.PortHold.shared();
            int a = keepA.port, b = keepB.port;
            Rig r = new Rig(new int[] {a, b}, keepA, keepB);
            try {
                r.pair();
                r.stopListener();
                TestIdentity other = TestIdentity.make(r.dir, "other-device");
                PhoneListener impostor = new PhoneListener(other, new PairingStore(new File(r.dir, "impostor")), r, new int[] {b});
                try {
                    impostor.start();
                    try { r.link.reachAt(Arrays.asList("127.0.0.1")); expect(false, "a device with another key must not answer"); }
                    catch (PhoneLink.NotPairedException wrong) { throw new AssertionError("another key is not a revocation"); }
                    catch (IOException noAnswer) { /* the pin check refused it */ }
                    expect(r.link.connection().state != PhoneLink.State.UNPAIRED, "still paired: " + r.link.connection().state);
                } finally { impostor.stop(); }
            } finally { r.close(); }
        } });

        check("the away test of a phone the device has forgotten ends in UNPAIRED", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.store.reset(); // the device forgets this phone
                try { r.link.reachAt(Arrays.asList("127.0.0.1")); expect(false, "an unpaired phone must be refused"); }
                catch (PhoneLink.NotPairedException refused) { /* the expected end */ }
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED: " + r.link.connection().state);
            } finally { r.close(); }
        } });

        check("learning the Tailscale address for the away test adds only Tailscale addresses and leaves the connection state, attempts and last good address alone", new Body() { @Override public void run() throws Exception {
            Rig r = new Rig(new int[] {0});
            try {
                r.pair();
                r.link.call("GET", "/v1/health", null, null);
                PhoneLink.Pairing before = r.link.paired();
                PhoneLink.Connection state = r.link.connection();
                r.addresses = new ArrayList<>(Arrays.asList("127.0.0.1", "100.64.0.77", "192.168.9.9"));
                r.link.learnTailscaleAddresses();
                PhoneLink.Pairing after = r.link.paired();
                expect(r.link.tailscaleAddresses().equals(Arrays.asList("100.64.0.77")), "the Tailscale address is stored: " + after.addresses);
                expect(!after.addresses.contains("192.168.9.9") && after.addresses.containsAll(before.addresses), "no Wi-Fi address was added or dropped: " + after.addresses);
                expect(after.lastPort == before.lastPort && java.util.Objects.equals(after.lastGoodAddress, before.lastGoodAddress), "last good address and port untouched");
                expect(r.link.connection().state == state.state && r.link.connection().attempt == state.attempt && r.link.connection().sinceMillis == state.sinceMillis, "connection untouched");
                r.link.learnTailscaleAddresses(); // asking again adds nothing
                expect(r.link.paired().addresses.equals(after.addresses), "idempotent");
            } finally { r.close(); }
        } });

        check("learning the address while the device is unreachable fails without a connection event; a 403 is UNPAIRED", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                PhoneLink.Connection state = r.link.connection();
                int attempts = state.attempt;
                r.stopListener();
                try { r.link.learnTailscaleAddresses(); expect(false, "no device, no answer"); }
                catch (PhoneLink.NotPairedException wrong) { throw new AssertionError("an unreachable device is not a revocation"); }
                catch (IOException expected) { /* the expected end */ }
                expect(r.link.connection().state == state.state && r.link.connection().attempt == attempts, "no RECONNECTING, no attempt counted: " + r.link.connection().state + " " + r.link.connection().attempt);
                r.listener = new PhoneListener(r.device, r.store, r, r.ports);
                r.listener.start();
                r.store.reset(); // the device forgets this phone
                try { r.link.learnTailscaleAddresses(); expect(false, "a forgotten phone must be refused"); }
                catch (PhoneLink.NotPairedException refused) { /* terminal, reaches the caller */ }
                expect(r.link.connection().state == PhoneLink.State.UNPAIRED, "UNPAIRED: " + r.link.connection().state);
            } finally { r.close(); }
        } });

        check("a download that reaches the device after a restart makes the restored pairing live, and its copy is accepted for that pairing; a replaced, refused or absent pairing rejects it", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                PhoneLink again = r.newPhone(); // a new process: the pairing is restored from disk and not yet answered
                PhoneLink.Pairing issuer = again.paired();
                expect(PhoneLink.livePin(issuer, again.connection()) == null, "a restored pairing is not live");
                expect(!PhoneLink.stillIssuedBy(issuer, again.paired(), again.connection()), "nothing is accepted before the device has answered");
                r.stopListener();
                try { again.download("/v1/health", new java.io.ByteArrayOutputStream()); expect(false, "the first request finds nobody"); } catch (IOException expected) { }
                expect(!PhoneLink.stillIssuedBy(issuer, again.paired(), again.connection()), "a failed request is no answer");
                expect(PhoneLink.standing(again.paired(), again.connection()) == PhoneLink.Standing.UNANSWERED, "restored, not answered, not refused: neither live nor gone");
                r.listener = new PhoneListener(r.device, r.store, r, r.ports);
                r.listener.start();
                java.io.ByteArrayOutputStream sink = new java.io.ByteArrayOutputStream();
                expect(again.download("/v1/health", sink) == 200, "the fallback download reconnects");
                expect(PhoneLink.stillIssuedBy(issuer, again.paired(), again.connection()), "the download is what made the pairing live: its copy is accepted for the pairing that authenticated it");
                expect(PhoneLink.standing(again.paired(), again.connection()) == PhoneLink.Standing.LIVE, "live");
                expect(!PhoneLink.stillIssuedBy(null, again.paired(), again.connection()), "no issuer, no copy");
                expect(!PhoneLink.stillIssuedBy(issuer, null, null), "forgotten while the bytes came: rejected");
                again.forget();
                expect(PhoneLink.standing(again.paired(), again.connection()) == PhoneLink.Standing.GONE, "forgotten: nothing is kept");
                again.pair(PhoneLink.Offer.parse(r.offer().uri()), "Pixel 9"); // the same device, a new pairing (a new generation)
                expect(PhoneLink.livePin(again.paired(), again.connection()) != null, "the new pairing is live");
                expect(!PhoneLink.stillIssuedBy(issuer, again.paired(), again.connection()), "a pairing replaced before the commit rejects the copy of the old one");
            } finally { r.close(); }
        } });

        check("a restored pairing is asked once before anything is decided: answered it is live, refused it is revoked and the copies go, an unreachable device settles nothing", new Body() { @Override public void run() throws Exception {
            Rig r = Rig.restartable();
            try {
                r.pair();
                Rig bare = new Rig(new int[] {0});
                try { expect(bare.link.revalidate() == PhoneLink.Revalidation.REFUSED, "no pairing at all is not live and has nothing to wait for"); } finally { bare.close(); }
                PhoneLink again = r.newPhone();
                expect(PhoneLink.unanswered(again.paired(), again.connection()), "restored and unanswered");
                r.stopListener();
                final int[] hooked = {0};
                again.setRevocationHook(new Runnable() { @Override public void run() { hooked[0]++; } });
                expect(again.revalidate() == PhoneLink.Revalidation.UNANSWERED, "the device cannot be asked");
                expect(hooked[0] == 0 && !again.paired().revoked && PhoneLink.unanswered(again.paired(), again.connection()), "nothing was revoked or purged because nobody answered");
                expect(new File(r.dir, "phone/pairing.json").exists(), "the record is untouched");
                r.listener = new PhoneListener(r.device, r.store, r, r.ports);
                r.listener.start();
                expect(again.revalidate() == PhoneLink.Revalidation.LIVE, "answered: live");
                expect(PhoneLink.livePin(again.paired(), again.connection()) != null && hooked[0] == 0, "with a live pin, and nothing purged");
                PhoneLink refused = r.newPhone();
                final int[] purged = {0};
                refused.setRevocationHook(new Runnable() { @Override public void run() { purged[0]++; } });
                r.listener.unpair(r.store.phones().get(0).id);
                expect(refused.revalidate() == PhoneLink.Revalidation.REFUSED, "the device does not know this phone any more");
                expect(purged[0] == 1 && refused.paired().revoked && PhoneLink.livePin(refused.paired(), refused.connection()) == null, "only a refusal purges: " + purged[0]);
                expect(refused.revalidate() == PhoneLink.Revalidation.REFUSED && purged[0] == 1, "a refused pairing is not asked again");
            } finally { r.close(); }
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    /** Writes a pairing record with these addresses where the phone keeps it and loads it, as the app does after a restart. */
    static PhoneLink withAddresses(Rig r, PhoneLink.Pairing p, List<String> addresses) throws Exception {
        java.util.Map<String, Object> root = new java.util.LinkedHashMap<>();
        root.put("version", 1);
        root.put("device_name", p.deviceName);
        root.put("device_pin", p.devicePin);
        root.put("addresses", new ArrayList<Object>(addresses));
        root.put("last_port", p.lastPort);
        Files.write(new File(new File(r.dir, "phone"), "pairing.json").toPath(), Json.write(root).getBytes(StandardCharsets.UTF_8));
        return r.newPhone();
    }
}
