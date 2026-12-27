package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigInteger;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.SSLServerSocket;
import javax.net.ssl.SSLSocket;

/**
 * Workstation checks of the short pairing code (docs/PHONE_CLIENT.md section 3.1): SPAKE2 against RFC 9382's test vectors, the code's alphabet
 * and format, and the device's offer rules (expiry, one use, the attempt cap, a wrong code), then the whole exchange over the real pairing
 * port. Run by tests/test_phone_link.py; prints one line per check, "PASS name" or "FAIL name<TAB>why", and exits 1 on any failure.
 */
public final class ShortPairCheck {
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

    /** True while the thread is waiting for the monitor inside PhoneLink.pairWithCode: queued behind another pairing's finish. */
    static boolean queuedInPairing(Thread thread) {
        if (thread.getState() != Thread.State.BLOCKED) return false;
        for (StackTraceElement frame : thread.getStackTrace()) if (frame.getClassName().endsWith("PhoneLink") && frame.getMethodName().equals("pairWithCode")) return true;
        return false;
    }

    /** RFC 9382 appendix B, P256-SHA256-HKDF-HMAC: A, B, w, x, pA, y, pB, K, TT, Ke, KcA, KcB, A conf, B conf. */
    static final String[][] VECTORS = {
        {"server", "client", "2ee57912099d31560b3a44b1184b9b4866e904c49d12ac5042c97dca461b1a5f", "43dd0fd7215bdcb482879fca3220c6a968e66d70b1356cac18bb26c84a78d729", "04a56fa807caaa53a4d28dbb9853b9815c61a411118a6fe516a8798434751470f9010153ac33d0d5f2047ffdb1a3e42c9b4e6be662766e1eeb4116988ede5f912c", "dcb60106f276b02606d8ef0a328c02e4b629f84f89786af5befb0bc75b6e66be", "0406557e482bd03097ad0cbaa5df82115460d951e3451962f1eaf4367a420676d09857ccbc522686c83d1852abfa8ed6e4a1155cf8f1543ceca528afb591a1e0b7", "0412af7e89717850671913e6b469ace67bd90a4df8ce45c2af19010175e37eed69f75897996d539356e2fa6a406d528501f907e04d97515fbe83db277b715d3325",
         "06000000000000007365727665720600000000000000636c69656e74410000000000000004a56fa807caaa53a4d28dbb9853b9815c61a411118a6fe516a8798434751470f9010153ac33d0d5f2047ffdb1a3e42c9b4e6be662766e1eeb4116988ede5f912c41000000000000000406557e482bd03097ad0cbaa5df82115460d951e3451962f1eaf4367a420676d09857ccbc522686c83d1852abfa8ed6e4a1155cf8f1543ceca528afb591a1e0b741000000000000000412af7e89717850671913e6b469ace67bd90a4df8ce45c2af19010175e37eed69f75897996d539356e2fa6a406d528501f907e04d97515fbe83db277b715d332520000000000000002ee57912099d31560b3a44b1184b9b4866e904c49d12ac5042c97dca461b1a5f",
         "0e0672dc86f8e45565d338b0540abe69", "00c12546835755c86d8c0db7851ae86f", "a9fa3406c3b781b93d804485430ca27a", "58ad4aa88e0b60d5061eb6b5dd93e80d9c4f00d127c65b3b35b1b5281fee38f0", "d3e2e547f1ae04f2dbdbf0fc4b79f8ecff2dff314b5d32fe9fcef2fb26dc459b"},
        {"", "client", "0548d8729f730589e579b0475a582c1608138ddf7054b73b5381c7e883e2efae", "403abbe3b1b4b9ba17e3032849759d723939a27a27b9d921c500edde18ed654b", "04a897b769e681c62ac1c2357319a3d363f610839c4477720d24cbe32f5fd85f44fb92ba966578c1b712be6962498834078262caa5b441ecfa9d4a9485720e918a", "903023b6598908936ea7c929bd761af6039577a9c3f9581064187c3049d87065", "04e0f816fd1c35e22065d5556215c097e799390d16661c386e0ecc84593974a61b881a8c82327687d0501862970c64565560cb5671f696048050ca66ca5f8cc7fc", "048f83ec9f6e4f87cc6f9dc740bdc2769725f923364f01c84148c049a39a735ebda82eac03e00112fd6a5710682767cff5361f7e819e53d8d3c3a2922e0d837aa6",
         "00000000000000000600000000000000636c69656e74410000000000000004a897b769e681c62ac1c2357319a3d363f610839c4477720d24cbe32f5fd85f44fb92ba966578c1b712be6962498834078262caa5b441ecfa9d4a9485720e918a410000000000000004e0f816fd1c35e22065d5556215c097e799390d16661c386e0ecc84593974a61b881a8c82327687d0501862970c64565560cb5671f696048050ca66ca5f8cc7fc4100000000000000048f83ec9f6e4f87cc6f9dc740bdc2769725f923364f01c84148c049a39a735ebda82eac03e00112fd6a5710682767cff5361f7e819e53d8d3c3a2922e0d837aa620000000000000000548d8729f730589e579b0475a582c1608138ddf7054b73b5381c7e883e2efae",
         "642f05c473c2cd79909f9a841e2f30a7", "c6be376fc7cd1301fd0a13adf3e7bffd", "b7243f4ae60440a49b3f8cab3c1fba07", "47d29e6666af1b7dd450d571233085d7a9866e4d49d2645e2df975489521232b", "3313c5cefc361d27fb16847a91c2a73b766ffa90a4839122a9b70a2f6bd1d6df"},
        {"server", "", "626e0cdc7b14c9db3e52a0b1b3a768c98e37852d5db30febe0497b14eae8c254", "07adb3db6bc623d3399726bfdbfd3d15a58ea776ab8a308b00392621291f9633", "04f88fb71c99bfffaea370966b7eb99cd4be0ff1a7d335caac4211c4afd855e2e15a873b298503ad8ba1d9cbb9a392d2ba309b48bfd7879aefd0f2cea6009763b0", "b6a4fc8dbb629d4ba51d6f91ed1532cf87adec98f25dd153a75accafafedec16", "040c269d6be017dccb15182ac6bfcd9e2a14de019dd587eaf4bdfd353f031101e7cca177f8eb362a6e83e7d5e729c0732e1b528879c086f39ba0f31a9661bd34db", "0445ee233b8ecb51ebd6e7da3f307e88a1616bae2166121221fdc0dadb986afaf3ec8a988dc9c626fa3b99f58a7ca7c9b844bb3e8dd9554aafc5b53813504c1cbe",
         "06000000000000007365727665720000000000000000410000000000000004f88fb71c99bfffaea370966b7eb99cd4be0ff1a7d335caac4211c4afd855e2e15a873b298503ad8ba1d9cbb9a392d2ba309b48bfd7879aefd0f2cea6009763b04100000000000000040c269d6be017dccb15182ac6bfcd9e2a14de019dd587eaf4bdfd353f031101e7cca177f8eb362a6e83e7d5e729c0732e1b528879c086f39ba0f31a9661bd34db41000000000000000445ee233b8ecb51ebd6e7da3f307e88a1616bae2166121221fdc0dadb986afaf3ec8a988dc9c626fa3b99f58a7ca7c9b844bb3e8dd9554aafc5b53813504c1cbe2000000000000000626e0cdc7b14c9db3e52a0b1b3a768c98e37852d5db30febe0497b14eae8c254",
         "005184ff460da2ce59062c87733c299c", "f3da53604f0aeecea5a33be7bddf6edf", "9e3f86848736f159bd92b6e107ec6799", "bc9f9bbe99f26d0b2260e6456e05a86196a3307ec6663a18bf6ac825736533b2", "c2370e1bf813b086dff0d834e74425a06e6390f48f5411900276dcccc5a297ec"},
        {"", "", "7bf46c454b4c1b25799527d896508afd5fc62ef4ec59db1efb49113063d70cca", "8cef65df64bb2d0f83540c53632de911b5b24b3eab6cc74a97609fd659e95473", "04a65b367a3f613cf9f0654b1b28a1e3a8a40387956c8ba6063e8658563890f46ca1ef6a676598889fc28de2950ab8120b79a5ef1ea4c9f44bc98f585634b46d66", "d7a66f64074a84652d8d623a92e20c9675c61cb5b4f6a0063e4648a2fdc02d53", "04589f13218822710d98d8b2123a079041052d9941b9cf88c6617ddb2fcc0494662eea8ba6b64692dc318250030c6af045cb738bc81ba35b043c3dcb46adf6f58d", "041a3c03d51b452537ca2a1fea6110353c6d5ed483c4f0f86f4492ca3f378d40a994b4477f93c64d928edbbcd3e85a7c709b7ea73ee97986ce3d1438e135543772",
         "00000000000000000000000000000000410000000000000004a65b367a3f613cf9f0654b1b28a1e3a8a40387956c8ba6063e8658563890f46ca1ef6a676598889fc28de2950ab8120b79a5ef1ea4c9f44bc98f585634b46d66410000000000000004589f13218822710d98d8b2123a079041052d9941b9cf88c6617ddb2fcc0494662eea8ba6b64692dc318250030c6af045cb738bc81ba35b043c3dcb46adf6f58d4100000000000000041a3c03d51b452537ca2a1fea6110353c6d5ed483c4f0f86f4492ca3f378d40a994b4477f93c64d928edbbcd3e85a7c709b7ea73ee97986ce3d1438e13554377220000000000000007bf46c454b4c1b25799527d896508afd5fc62ef4ec59db1efb49113063d70cca",
         "fc6374762ba5cf11f4b2caa08b2cd1b9", "5dbd2f477166b7fb6d61febbd77a5563", "7689b4654407a5faeffdc8f18359d8a3", "dfb4db8d48ae5a675963ea5e6c19d98d4ea028d8e898dad96ea19a80ade95dca", "d0f0609d1613138d354f7e95f19fb556bf52d751947241e8c7118df5ef0ae175"}
    };

    static byte[] hex(String text) { return Spake2.fromHex(text); }

    /** One of the RFC's vectors as a check: both parties' messages, the transcript (it holds K), Ke, KcA, KcB and both confirmations. */
    static Body vector(final int index) {
        return new Body() { @Override public void run() throws Exception {
            final String[] v = VECTORS[index];
            BigInteger w = new BigInteger(v[2], 16);
            byte[] a = v[0].getBytes(StandardCharsets.US_ASCII), b = v[1].getBytes(StandardCharsets.US_ASCII);
            Spake2.Party phone = new Spake2.Party(true, w, a, b, new BigInteger(v[3], 16));
            Spake2.Party device = new Spake2.Party(false, w, a, b, new BigInteger(v[5], 16));
            expect(Spake2.toHex(phone.message()).equals(v[4]), "pA");
            expect(Spake2.toHex(device.message()).equals(v[6]), "pB");
            Spake2.Keys fromA = phone.finish(hex(v[6]), null), fromB = device.finish(hex(v[4]), null);
            for (Spake2.Keys k : new Spake2.Keys[] {fromA, fromB}) {
                expect(Spake2.toHex(k.transcript).equals(v[8]), "TT (it holds K)");
                expect(Spake2.toHex(k.ke).equals(v[9]), "Ke");
                expect(Spake2.toHex(k.kcA).equals(v[10]) && Spake2.toHex(k.kcB).equals(v[11]), "KcA, KcB");
                expect(Spake2.toHex(k.confirmA).equals(v[12]) && Spake2.toHex(k.confirmB).equals(v[13]), "confirmations");
            }
        } };
    }



    // --- helpers -----------------------------------------------------------------------------------------------

    static final String DEVICE_PIN = pin('D'), PHONE_PIN = pin('P');

    static String pin(char c) { char[] pin = new char[43]; Arrays.fill(pin, c); return new String(pin); }

    static String wrongCodeFor(String code) { return code.charAt(0) == '2' ? "3" + code.substring(1) : "2" + code.substring(1); }

    /** One phone-side run against a store: the first request's body fields, as the phone makes them. */
    static final class Phone {
        final Spake2.Party party;
        Spake2.Keys keys;

        Phone(String code) { party = new Spake2.Party(true, Spake2.passwordScalar(code), ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom()); }

        /** Checks the device's answer; true if its confirmation is the right one for these pins. */
        boolean accepts(PairingStore.Begin begun, String devicePin, String phonePin) throws Exception {
            keys = party.finish(begun.message, ShortCode.aad(devicePin, phonePin));
            return Spake2.same(keys.confirmB, begun.confirm);
        }
    }

    static PairingStore store(long[] now) throws IOException {
        return new PairingStore(Files.createTempDirectory("shortpair").toFile(), new PairingStore.Clock() { @Override public long now() { return now[0]; } }, new SecureRandom());
    }

    /** A TLS server on a free port that answers each connection with {@link #answer}; counts what arrives. Stands in for a device (a rogue one, a man in the middle). */
    abstract static class Server implements Runnable, AutoCloseable {
        final SSLServerSocket socket;
        final List<String> requests = Collections.synchronizedList(new ArrayList<String>());

        Server(TestIdentity identity) throws Exception {
            socket = (SSLServerSocket) Tls.server(identity).getServerSocketFactory().createServerSocket(0, 50, java.net.InetAddress.getByName("127.0.0.1"));
            socket.setWantClientAuth(true);
            Thread thread = new Thread(this, "short-pair-server");
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return socket.getLocalPort(); }

        abstract String answer(String request, String clientPin) throws Exception;

        @Override public void run() {
            while (!socket.isClosed()) {
                try {
                    final SSLSocket client = (SSLSocket) socket.accept();
                    Thread handler = new Thread(new Runnable() { @Override public void run() {
                        try (SSLSocket c = client) {
                            c.setSoTimeout(5000);
                            c.startHandshake();
                            String request = readRequest(c.getInputStream());
                            requests.add(request);
                            String reply = answer(request, Tls.peerPin(c.getSession()));
                            c.getOutputStream().write(reply.getBytes(StandardCharsets.ISO_8859_1));
                            c.getOutputStream().flush();
                        } catch (Exception ignored) { }
                    } });
                    handler.setDaemon(true);
                    handler.start();
                } catch (IOException closed) { return; }
            }
        }

        @Override public void close() { try { socket.close(); } catch (IOException ignored) { } }
    }

    static String readRequest(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        int length = -1, headEnd = -1;
        byte[] one = new byte[1];
        while (in.read(one) == 1) {
            out.write(one[0]);
            if (headEnd < 0) {
                String text = out.toString("ISO-8859-1");
                int end = text.indexOf("\r\n\r\n");
                if (end >= 0) {
                    headEnd = end + 4;
                    java.util.regex.Matcher m = java.util.regex.Pattern.compile("(?i)content-length: *([0-9]+)").matcher(text);
                    length = m.find() ? Integer.parseInt(m.group(1)) : 0;
                }
            }
            if (headEnd >= 0 && out.size() >= headEnd + length) break;
        }
        return out.toString("ISO-8859-1");
    }

    static String json(int status, String body) {
        return "HTTP/1.0 " + status + " X\r\nContent-Type: application/json\r\nContent-Length: " + body.getBytes(StandardCharsets.UTF_8).length + "\r\nConnection: close\r\n\r\n" + body;
    }

    static String bodyOf(String request) { return request.substring(request.indexOf("\r\n\r\n") + 4); }

    /** A place that takes the TLS connection and the first request and then never answers (a stale advertisement, a wedged device). */
    static final class Staller extends Server {
        Staller(TestIdentity identity) throws Exception { super(identity); }

        @Override String answer(String request, String clientPin) throws Exception {
            Thread.sleep(60_000);
            return "";
        }
    }

    /** A device that does not know the code: it answers a first request with a message of its own and a confirmation made up. */
    static final class Rogue extends Server {
        Rogue(TestIdentity identity) throws Exception { super(identity); }

        @Override String answer(String request, String clientPin) throws Exception {
            Spake2.Party fake = new Spake2.Party(false, Spake2.passwordScalar("22222222"), ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom());
            byte[] confirm = new byte[32];
            new SecureRandom().nextBytes(confirm);
            return json(200, "{\"session\":\"" + Spake2.toHex(new byte[16]) + "\",\"y\":\"" + Spake2.toHex(fake.message()) + "\",\"confirm\":\"" + Spake2.toHex(confirm) + "\"}");
        }
    }

    /** A man in the middle: ends the phone's TLS with its own key and passes each request on to the real device with another key of its own. */
    static final class Relay extends Server {
        final TestIdentity attacker;
        final int devicePort;

        Relay(TestIdentity attacker, int devicePort) throws Exception { super(attacker); this.attacker = attacker; this.devicePort = devicePort; }

        @Override String answer(String request, String clientPin) throws Exception {
            try (SSLSocket up = (SSLSocket) Tls.clientTrustingAnyServer(attacker).getSocketFactory().createSocket()) {
                up.connect(new InetSocketAddress("127.0.0.1", devicePort), 5000);
                up.setSoTimeout(5000);
                up.startHandshake();
                up.getOutputStream().write(request.getBytes(StandardCharsets.ISO_8859_1));
                up.getOutputStream().flush();
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                int n;
                try { while ((n = up.getInputStream().read(buffer)) > 0) out.write(buffer, 0, n); } catch (IOException ended) { }
                return out.toString("ISO-8859-1");
            }
        }
    }

    static List<PhoneLink.Target> at(int... ports) {
        List<PhoneLink.Target> targets = new ArrayList<>();
        for (int port : ports) targets.add(new PhoneLink.Target("127.0.0.1", port));
        return targets;
    }

    static void failsWith(PhoneLink link, String code, List<PhoneLink.Target> targets, String part) {
        try {
            link.pairWithCode(code, targets, "Pixel 9");
        } catch (IOException expected) {
            expect(expected.getMessage().contains(part), "expected a message with \"" + part + "\", got: " + expected.getMessage());
            return;
        }
        throw new AssertionError("must fail with \"" + part + "\"");
    }

    public static void main(String[] args) throws Exception {
        check("SPAKE2 matches RFC 9382 test vector 1 (A='server', B='client'): messages, transcript, keys and both confirmations", vector(0));
        check("SPAKE2 matches RFC 9382 test vector 2 (A='', B='client'): messages, transcript, keys and both confirmations", vector(1));
        check("SPAKE2 matches RFC 9382 test vector 3 (A='server', B=''): messages, transcript, keys and both confirmations", vector(2));
        check("SPAKE2 matches RFC 9382 test vector 4 (A='', B=''): messages, transcript, keys and both confirmations", vector(3));

        check("SPAKE2: the same code gives both sides the same confirmations; another code, another pin, or a changed message does not", new Body() { @Override public void run() throws Exception {
            BigInteger w = Spake2.passwordScalar("K7QMX4RB");
            Spake2.Party a = new Spake2.Party(true, w, ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom());
            Spake2.Party b = new Spake2.Party(false, w, ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom());
            byte[] aad = ShortCode.aad(DEVICE_PIN, PHONE_PIN);
            Spake2.Keys ka = a.finish(b.message(), aad), kb = b.finish(a.message(), aad);
            expect(Spake2.same(ka.confirmA, kb.confirmA) && Spake2.same(ka.confirmB, kb.confirmB), "same code, same pins: the confirmations agree");
            expect(!Spake2.same(ka.confirmA, ka.confirmB), "the two sides' confirmations differ from each other (no reflection)");
            Spake2.Party c = new Spake2.Party(false, Spake2.passwordScalar("K7QMX4RC"), ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom());
            expect(!Spake2.same(a.finish(c.message(), aad).confirmB, c.finish(a.message(), aad).confirmB), "another code: the confirmations differ");
            byte[] other = ShortCode.aad(pin('E'), PHONE_PIN); // a man in the middle: the phone saw one device key, the device another
            expect(!Spake2.same(a.finish(b.message(), other).confirmB, kb.confirmB), "another device pin in the additional data: the confirmations differ");
            expect(!Spake2.same(a.finish(b.message(), ShortCode.aad(DEVICE_PIN, pin('E'))).confirmA, kb.confirmA), "another phone pin: the confirmations differ");
        } });

        check("SPAKE2: a point that is not on the curve, the point at infinity, a wrong length or an out-of-range coordinate is refused", new Body() { @Override public void run() throws Exception {
            Spake2.Party party = new Spake2.Party(false, Spake2.passwordScalar("K7QMX4RB"), ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom());
            byte[] good = new Spake2.Party(true, Spake2.passwordScalar("K7QMX4RB"), ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, new SecureRandom()).message();
            List<byte[]> bad = new ArrayList<>();
            byte[] offCurve = good.clone(); offCurve[64] ^= 1; bad.add(offCurve);
            bad.add(new byte[65]);                                  // all zero: not a 0x04 point
            bad.add(new byte[] {0});                                // the encoding of infinity
            bad.add(Arrays.copyOf(good, 64));                       // too short
            bad.add(Arrays.copyOf(good, 66));                       // too long
            byte[] compressed = good.clone(); compressed[0] = 2; bad.add(compressed);
            byte[] range = new byte[65]; range[0] = 4; Arrays.fill(range, 1, 65, (byte) 0xff); bad.add(range); // x and y above p
            for (byte[] message : bad) {
                try { party.finish(message, null); throw new AssertionError("must refuse " + Spake2.toHex(message)); } catch (java.security.GeneralSecurityException expected) { }
            }
            party.finish(good, null);
        } });

        check("a code is 6 digits (owner, 24 November 2026, D75), each uniform, shown as 482 913", new Body() { @Override public void run() throws Exception {
            expect(ShortCode.LENGTH == 6 && ShortCode.DIGITS.equals("0123456789"), "6 of the 10 digits");
            SecureRandom random = new SecureRandom();
            int[][] seen = new int[ShortCode.LENGTH][10];
            int samples = 20000;
            for (int i = 0; i < samples; i++) {
                String code = ShortCode.generate(random);
                expect(code.matches("[0-9]{6}"), "6 digits");
                for (int at = 0; at < code.length(); at++) seen[at][code.charAt(at) - '0']++;
                expect(ShortCode.display(code).equals(code.substring(0, 3) + " " + code.substring(3)), "display: two groups of three");
            }
            double expected = samples / 10.0;
            for (int at = 0; at < ShortCode.LENGTH; at++) for (int d = 0; d < 10; d++) // each place on its own: a leading zero as often as any digit
                expect(Math.abs(seen[at][d] - expected) < expected * 0.15, "digit " + d + " at " + at + " seen " + seen[at][d] + " times, expected about " + (int) expected); // 15 % is about 7 sigma
        } });

        check("a typed code ignores spaces and hyphens; letters, other symbols, other scripts' digits and the wrong length get a plain sentence and are never corrected", new Body() { @Override public void run() throws Exception {
            expect(ShortCode.normalise("482913").equals("482913"), "as shown, without the space");
            expect(ShortCode.normalise(" 482 913\n").equals("482913"), "spaces");
            expect(ShortCode.normalise("482-913").equals("482913"), "a hyphen");
            expect(ShortCode.normalise("482\u2013913").equals("482913"), "an en dash from a keyboard");
            expect(ShortCode.normalise("048 291").equals("048291"), "a leading zero stays");
            for (String bad : new String[] {"48291O", "482 9l3", "ABC 913", "482 91x", "482\u0669913"}) {
                try { ShortCode.normalise(bad); throw new AssertionError("must refuse " + bad); } catch (IOException e) { expect(e.getMessage().contains("only digits"), e.getMessage()); }
            }
            for (String bad : new String[] {"", "48291", "4829130", "482 9131"}) {
                try { ShortCode.normalise(bad); throw new AssertionError("must refuse " + bad); } catch (IOException e) { expect(e.getMessage().contains("6 digits"), e.getMessage()); }
            }
            try { ShortCode.normalise(null); throw new AssertionError("must refuse null"); } catch (IOException e) { expect(!e.getMessage().isEmpty(), "a sentence"); }
        } });

        check("an offer carries a short code beside the QR code; both are new every time and the short code is not written to disk", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            File dir = Files.createTempDirectory("shortpair").toFile();
            PairingStore s = new PairingStore(dir, new PairingStore.Clock() { @Override public long now() { return now[0]; } }, new SecureRandom());
            PairingStore.Offer first = s.open(), second = s.open();
            expect(first.shortCode.length() == ShortCode.LENGTH && !first.code.equals(second.code), "fresh codes"); // two 6-digit codes may be equal (1 in a million): not checked
            expect(s.shortCodeLive() && s.offerOpen(), "open");
            s.setLastPort(8771); // forces a write of the store file
            for (File file : dir.listFiles()) expect(!new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).contains(second.shortCode), "the short code must not be in " + file.getName());
        } });

        check("store: a run pairs the phone once; the offer is then over for the short code and the QR code alike", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            Phone phone = new Phone(offer.shortCode);
            PairingStore.Begin begun = s.beginShort(DEVICE_PIN, PHONE_PIN, phone.party.message());
            expect(begun.result == PairingStore.Result.BEGUN, "begun: " + begun.result);
            expect(phone.accepts(begun, DEVICE_PIN, PHONE_PIN), "the phone accepts the device's confirmation");
            expect(s.finishShort(begun.session, PHONE_PIN, phone.keys.confirmA, "Pixel 9") == PairingStore.Result.PAIRED, "paired");
            expect(s.isPaired(PHONE_PIN) && s.pairings() == 1 && s.phones().get(0).name.equals("Pixel 9"), "stored");
            expect(!s.offerOpen() && !s.shortCodeLive(), "the offer is over");
            expect(s.finishShort(begun.session, PHONE_PIN, phone.keys.confirmA, "Pixel 9") == PairingStore.Result.NO_OFFER, "the same run again is refused");
            Phone again = new Phone(offer.shortCode);
            expect(s.beginShort(DEVICE_PIN, pin('Q'), again.party.message()).result == PairingStore.Result.NO_OFFER, "the same code again is refused");
            expect(s.pair(offer.code, "Other", pin('Q')) == PairingStore.Result.NO_OFFER, "and so is the QR code of the same offer");
            expect(!s.isPaired(pin('Q')), "nobody else was paired");
        } });

        check("store: the short code and a run both expire (the offer's five minutes, a run's 30 seconds)", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            Phone slow = new Phone(offer.shortCode);
            PairingStore.Begin begun = s.beginShort(DEVICE_PIN, PHONE_PIN, slow.party.message());
            expect(slow.accepts(begun, DEVICE_PIN, PHONE_PIN), "accepted");
            now[0] += PairingStore.SESSION_MILLIS + 1;
            expect(s.finishShort(begun.session, PHONE_PIN, slow.keys.confirmA, "P") == PairingStore.Result.NO_OFFER, "a run older than 30 s is refused");
            expect(!s.isPaired(PHONE_PIN), "not paired");
            Phone late = new Phone(offer.shortCode);
            now[0] = 1000 + PairingStore.OFFER_MILLIS - 1;
            PairingStore.Begin last = s.beginShort(DEVICE_PIN, PHONE_PIN, late.party.message());
            expect(last.result == PairingStore.Result.BEGUN, "one millisecond before the end it still begins");
            now[0] = 1000 + PairingStore.OFFER_MILLIS;
            expect(s.finishShort(last.session, PHONE_PIN, new byte[32], "P") == PairingStore.Result.NO_OFFER, "at five minutes the run is gone with the offer");
            expect(!s.shortCodeLive() && !s.offerOpen(), "closed");
            expect(s.beginShort(DEVICE_PIN, PHONE_PIN, new Phone(offer.shortCode).party.message()).result == PairingStore.Result.NO_OFFER, "an expired code starts no run");
        } });

        check("store: five runs are allowed, the sixth is refused as used up; the QR code is not touched and a fifth run can still finish", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            PairingStore.Begin fifth = null;
            Phone fifthPhone = null;
            for (int i = 1; i <= PairingStore.MAX_SHORT_ATTEMPTS; i++) {
                Phone p = new Phone(i == PairingStore.MAX_SHORT_ATTEMPTS ? offer.shortCode : wrongCodeFor(offer.shortCode));
                PairingStore.Begin b = s.beginShort(DEVICE_PIN, PHONE_PIN, p.party.message());
                expect(b.result == PairingStore.Result.BEGUN, "run " + i + ": " + b.result);
                if (i < PairingStore.MAX_SHORT_ATTEMPTS) expect(!p.accepts(b, DEVICE_PIN, PHONE_PIN), "run " + i + " used a wrong code: the phone must refuse");
                else { fifth = b; fifthPhone = p; }
            }
            expect(!s.shortCodeLive(), "the short code is used up after the fifth run");
            expect(s.beginShort(DEVICE_PIN, PHONE_PIN, new Phone(offer.shortCode).party.message()).result == PairingStore.Result.USED_UP, "the sixth run is refused, even with the right code");
            expect(fifthPhone.accepts(fifth, DEVICE_PIN, PHONE_PIN), "the fifth run, with the right code, is still good");
            expect(s.offerOpen(), "the offer is open: the QR code works");
            expect(s.finishShort(fifth.session, PHONE_PIN, fifthPhone.keys.confirmA, "P") == PairingStore.Result.PAIRED, "the fifth run finishes");
        } });

        check("store: the two counters are apart: five wrong QR codes leave the short code alone, and a used-up short code leaves the QR alone", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            for (int i = 0; i < PairingStore.MAX_WRONG_CODES; i++) expect(s.pair("wrong" + i, "P", PHONE_PIN) == PairingStore.Result.BAD_CODE, "wrong QR code " + i);
            expect(s.pair(offer.code, "P", PHONE_PIN) == PairingStore.Result.NO_OFFER, "the QR code is voided");
            expect(s.shortCodeLive() && s.offerOpen(), "the short code lives");
            Phone p = new Phone(offer.shortCode);
            PairingStore.Begin b = s.beginShort(DEVICE_PIN, PHONE_PIN, p.party.message());
            expect(p.accepts(b, DEVICE_PIN, PHONE_PIN) && s.finishShort(b.session, PHONE_PIN, p.keys.confirmA, "P") == PairingStore.Result.PAIRED, "and pairs");
            PairingStore.Offer next = s.open();
            for (int i = 0; i < PairingStore.MAX_SHORT_ATTEMPTS; i++) s.beginShort(DEVICE_PIN, PHONE_PIN, new Phone(wrongCodeFor(next.shortCode)).party.message());
            expect(!s.shortCodeLive(), "used up");
            expect(s.pair(next.code, "Q", pin('Q')) == PairingStore.Result.PAIRED, "the QR code still pairs");
        } });

        check("store: a wrong confirmation pairs nothing and uses the run up; a run cannot be finished by another phone's key or by guessing its id", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            Phone p = new Phone(offer.shortCode);
            PairingStore.Begin b = s.beginShort(DEVICE_PIN, PHONE_PIN, p.party.message());
            expect(p.accepts(b, DEVICE_PIN, PHONE_PIN), "accepted");
            expect(s.finishShort(b.session, pin('Q'), p.keys.confirmA, "Evil") == PairingStore.Result.BAD_CODE, "another phone's key");
            expect(!s.isPaired(pin('Q')) && !s.isPaired(PHONE_PIN), "nobody paired");
            expect(s.finishShort(b.session, PHONE_PIN, p.keys.confirmA, "P") == PairingStore.Result.NO_OFFER, "the run is used up by the wrong try");
            PairingStore.Begin c = s.beginShort(DEVICE_PIN, PHONE_PIN, new Phone(offer.shortCode).party.message());
            byte[] flipped = new byte[32];
            expect(s.finishShort(c.session, PHONE_PIN, flipped, "P") == PairingStore.Result.BAD_CODE, "a made-up confirmation");
            expect(s.finishShort(Spake2.toHex(new byte[16]), PHONE_PIN, flipped, "P") == PairingStore.Result.NO_OFFER, "a made-up session id");
            expect(s.finishShort(null, PHONE_PIN, flipped, "P") == PairingStore.Result.NO_OFFER && s.finishShort("zz", PHONE_PIN, null, "P") == PairingStore.Result.NO_OFFER, "no id");
            expect(s.pairings() == 0, "never paired");
        } });

        check("store: a begin with a pin the TLS did not give, or a message that is not a point, is refused", new Body() { @Override public void run() throws Exception {
            long[] now = {1000};
            PairingStore s = store(now);
            PairingStore.Offer offer = s.open();
            byte[] message = new Phone(offer.shortCode).party.message();
            expect(s.beginShort(DEVICE_PIN, null, message).result == PairingStore.Result.BAD_REQUEST, "no client key");
            expect(s.beginShort(DEVICE_PIN, "short", message).result == PairingStore.Result.BAD_REQUEST, "a bad pin");
            expect(s.beginShort(DEVICE_PIN, PHONE_PIN, new byte[65]).result == PairingStore.Result.BAD_REQUEST, "not a point");
            expect(s.beginShort(DEVICE_PIN, PHONE_PIN, message).result == PairingStore.Result.BEGUN, "a good one after them still begins");
        } });

        // --- the whole exchange over the real pairing port ---
        check("a phone that types the code pairs over TLS: the device lists it, the phone stores the device's real key and addresses, and the offer is over", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                PhoneLink.Pairing made = r.link.pairWithCode(ShortCode.display(offer.offer.shortCode).toLowerCase(), at(offer.codePort), "Pixel 9");
                expect(made.devicePin.equals(r.device.pin()), "the phone stored the device's own key as the pin");
                expect(made.addresses.contains("127.0.0.1"), "the device's addresses: " + made.addresses);
                expect(r.store.phones().size() == 1 && r.store.phones().get(0).name.equals("Pixel 9") && r.store.isPaired(r.phoneKey.pin()), "the device lists the phone by its own key");
                expect(r.link.paired() != null && r.link.connection().state == PhoneLink.State.CONNECTED, "connected");
                PhoneLinkCheck.awaitPorts("pairing", 0);
                PhoneLinkCheck.awaitPorts("code", 0);
                failsWith(r.link, offer.offer.shortCode, at(offer.codePort), "");
                expect(r.store.phones().size() == 1, "still one phone");
                PhoneLink.Reply info = r.link.call("GET", "/gw/v1/info", null, null);
                expect(info.status == 200, "the stored pairing works on the main port: " + info.status);
            } finally { r.close(); }
        } });

        check("a typo: the phone says the code did not match, stores nothing, and the right code then still works (it cost one of five tries)", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                failsWith(r.link, wrongCodeFor(offer.offer.shortCode), at(offer.codePort), "did not match");
                expect(r.link.paired() == null && r.store.phones().isEmpty(), "nothing stored on either side");
                PhoneLink.Pairing made = r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9");
                expect(made.devicePin.equals(r.device.pin()) && r.store.phones().size() == 1, "paired with the right code");
            } finally { r.close(); }
        } });

        check("five wrong codes use the short code up: the sixth try, even with the right code, is refused with a plain sentence; the QR still pairs", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                for (int i = 0; i < PairingStore.MAX_SHORT_ATTEMPTS; i++) failsWith(r.link, wrongCodeFor(offer.offer.shortCode), at(offer.codePort), "did not match");
                failsWith(r.link, offer.offer.shortCode, at(offer.codePort), "all its tries");
                expect(r.store.phones().isEmpty() && r.link.paired() == null, "nothing paired");
                PhoneLink.Offer qr = new PhoneLink.Offer(Arrays.asList("127.0.0.1"), r.listener.port(), offer.port, r.device.pin(), offer.offer.code, "Test Tablet");
                r.link.pair(qr, "Pixel 9");
                expect(r.store.phones().size() == 1, "the QR path paired");
            } finally { r.close(); }
        } });

        check("a man in the middle with keys of his own, passing every request on to the real device, cannot pair the phone, and the device stores nothing", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                TestIdentity attacker = TestIdentity.make(r.dir, "attacker");
                PhoneListener.Pairing offer = r.listener.openOffer();
                try (Relay relay = new Relay(attacker, offer.codePort)) {
                    failsWith(r.link, offer.offer.shortCode, at(relay.port()), "did not match");
                    expect(relay.requests.size() == 1, "the phone sent one request and stopped: " + relay.requests.size());
                    expect(!relay.requests.get(0).contains("Pixel"), "no name went to the man in the middle");
                    expect(r.store.phones().isEmpty() && r.link.paired() == null, "nothing stored");
                }
                expect(r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9").devicePin.equals(r.device.pin()), "directly, the same offer still pairs (the relay cost one try)");
            } finally { r.close(); }
        } });

        check("a device that does not know the code gets one request with no name in it, and the phone does not go on; at most 4 places are tried", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try (Rogue rogue = new Rogue(TestIdentity.make(r.dir, "rogue"))) {
                failsWith(r.link, "482913", at(rogue.port(), rogue.port(), rogue.port(), rogue.port(), rogue.port(), rogue.port()), "");
                expect(rogue.requests.size() == PhoneLink.MAX_TARGETS, "exactly " + PhoneLink.MAX_TARGETS + " runs, got " + rogue.requests.size());
                for (String request : rogue.requests) {
                    expect(request.contains("/gw/v1/pair/code/begin") && !request.contains("Pixel") && !request.contains("confirm"), "only the first message goes out");
                }
                expect(r.link.paired() == null, "nothing stored");
            } finally { r.close(); }
        } });

        check("a place with nothing listening is skipped: the next one is tried", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                int dead;
                try (java.net.ServerSocket probe = new java.net.ServerSocket(0)) { dead = probe.getLocalPort(); }
                PhoneLink.Pairing made = r.link.pairWithCode(offer.offer.shortCode, at(dead, offer.codePort), "Pixel 9");
                expect(made.devicePin.equals(r.device.pin()), "paired through the second place");
            } finally { r.close(); }
        } });

        check("review of #162: the advertised code port serves no QR route and the QR's port no short-code route, so the code port cannot void the QR", new Body() { @Override public void run() throws Exception {
            PhoneLinkCheck.Fixture f = new PhoneLinkCheck.Fixture(new int[] {0});
            try {
                PhoneListener.Pairing offer = f.listener.openOffer();
                expect(offer.port != offer.codePort, "two ports");
                for (int i = 0; i < PairingStore.MAX_WRONG_CODES + 1; i++) {
                    String reply = f.call(f.stranger, PhoneLinkCheck.post(Wire.PAIR_PATH, "{\"code\":\"wrong" + i + "\",\"name\":\"X\"}"), offer.codePort, f.device.pin());
                    expect(PhoneLinkCheck.status(reply).equals("404"), "a QR code on the code port is 404: " + reply);
                }
                String message = Spake2.toHex(new Phone(offer.offer.shortCode).party.message());
                expect(PhoneLinkCheck.status(f.call(f.stranger, PhoneLinkCheck.post(Wire.BEGIN_PATH, "{\"x\":\"" + message + "\"}"), offer.port, f.device.pin())).equals("404"), "a begin on the QR's port is 404");
                String qr = f.call(f.phone, PhoneLinkCheck.post(Wire.PAIR_PATH, "{\"code\":\"" + offer.offer.code + "\",\"name\":\"Pixel\"}"), offer.port, f.device.pin());
                expect(qr.startsWith("HTTP/1.0 200") && f.store.isPaired(f.phone.pin()), "the QR still pairs: " + qr);
            } finally { f.close(); }
        } });

        check("review of #162: a connection accepted before Get a new code is answered as no offer and spends none of the new code's tries", new Body() { @Override public void run() throws Exception {
            PhoneLinkCheck.Fixture f = new PhoneLinkCheck.Fixture(new int[] {0});
            try {
                PhoneListener.Pairing first = f.listener.openOffer();
                javax.net.ssl.SSLSocket old = (javax.net.ssl.SSLSocket) Tls.client(f.stranger, f.device.pin()).getSocketFactory().createSocket();
                try {
                    old.connect(new InetSocketAddress("127.0.0.1", first.codePort), 5000);
                    old.setSoTimeout(5000);
                    old.startHandshake(); // accepted by the first offer's port; nothing sent yet
                    PhoneListener.Pairing second = f.listener.openOffer();
                    String message = Spake2.toHex(new Phone(second.offer.shortCode).party.message());
                    old.getOutputStream().write(PhoneLinkCheck.post(Wire.BEGIN_PATH, "{\"x\":\"" + message + "\"}").getBytes(StandardCharsets.UTF_8));
                    old.getOutputStream().flush();
                    ByteArrayOutputStream got = new ByteArrayOutputStream();
                    byte[] buffer = new byte[4096];
                    int n;
                    try { while ((n = old.getInputStream().read(buffer)) > 0) got.write(buffer, 0, n); } catch (IOException ended) { }
                    expect(PhoneLinkCheck.status(got.toString("ISO-8859-1")).equals("401"), "the old connection: " + got.toString("ISO-8859-1"));
                    for (int i = 1; i <= PairingStore.MAX_SHORT_ATTEMPTS; i++) {
                        expect(f.store.beginShort(second.offer.generation, f.device.pin(), pin('Q'), new Phone(second.offer.shortCode).party.message()).result == PairingStore.Result.BEGUN, "the new code's run " + i + " of 5");
                    }
                } finally { old.close(); }
            } finally { f.close(); }
        } });

        check("review of #162: a place whose code is used up (429) is passed over, and the next place, the right device, pairs", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            PhoneLinkCheck.Fixture other = new PhoneLinkCheck.Fixture(new int[] {0});
            try {
                PhoneListener.Pairing stale = other.listener.openOffer();
                for (int i = 0; i < PairingStore.MAX_SHORT_ATTEMPTS; i++) other.store.beginShort(stale.offer.generation, other.device.pin(), pin('Q'), new Phone(stale.offer.shortCode).party.message());
                PhoneListener.Pairing offer = r.listener.openOffer();
                PhoneLink.Pairing made = r.link.pairWithCode(offer.offer.shortCode, at(stale.codePort, offer.codePort), "Pixel 9");
                expect(made.devicePin.equals(r.device.pin()), "paired with the second place");
            } finally { other.close(); r.close(); }
        } });

        check("review of #162: when the device stores the phone and its answer is lost, the phone asks the device's main port and stores the pairing too", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = PhoneLinkClientCheck.Rig.restartable();
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                r.listener.dropNextPairedReply = true;
                PhoneLink.Pairing made = r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9");
                expect(!r.listener.dropNextPairedReply, "the device did drop the answer");
                expect(r.store.isPaired(r.phoneKey.pin()), "the device stored the phone");
                expect(made.devicePin.equals(r.device.pin()) && r.link.paired() != null && made.lastPort == r.listener.port(), "the phone stored it too, with the main port");
                expect(r.link.call("GET", "/gw/v1/info", null, null).status == 200, "and it works");
            } finally { r.close(); }
        } });

        check("critical fix check of #162: a typed pairing stalled before its finish holds nothing up: a QR pairing goes through, then leaving the screen stops it", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try (Staller stalled = new Staller(TestIdentity.make(r.dir, "stalled"))) {
                final PhoneLink link = r.link;
                final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                final Throwable[] ended = {null};
                Thread abandoned = new Thread(new Runnable() { @Override public void run() {
                    try { link.pairWithCode("482913", at(stalled.port()), "Pixel 9", cancel); } catch (Throwable error) { ended[0] = error; }
                } });
                abandoned.start();
                long deadline = System.currentTimeMillis() + 5000;
                while (stalled.requests.isEmpty() && System.currentTimeMillis() < deadline) Thread.sleep(20);
                expect(stalled.requests.size() == 1, "the typed pairing's begin is waiting for an answer");
                PhoneListener.Pairing offer = r.listener.openOffer();
                long started = System.currentTimeMillis();
                r.link.pair(new PhoneLink.Offer(Arrays.asList("127.0.0.1"), r.listener.port(), offer.port, r.device.pin(), offer.offer.code, "Test Tablet"), "Pixel 9");
                long took = System.currentTimeMillis() - started;
                expect(took < 5000 && r.link.paired().devicePin.equals(r.device.pin()), "the QR pairing went through at once (" + took + " ms)");
                expect(abandoned.isAlive(), "the typed pairing is still waiting");
                cancel.cancel(); // the user left the scan screen
                abandoned.join(3000);
                expect(!abandoned.isAlive() && ended[0] instanceof PhoneLink.CancelledException, "the typed pairing stopped as cancelled: " + ended[0]);
                expect(stalled.requests.size() == 1, "nothing more was sent to the stalled place");
                expect(r.link.paired().devicePin.equals(r.device.pin()), "the QR pairing stays");
            } finally { r.close(); }
        } });

        check("critical fix check of #162: a typed pairing cancelled before its finish sends no finish and nothing is stored on either side", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                cancel.cancel();
                try {
                    r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9", cancel);
                    throw new AssertionError("must not pair");
                } catch (PhoneLink.CancelledException expected) { }
                expect(r.store.phones().isEmpty() && r.link.paired() == null, "nothing stored");
                expect(r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9").devicePin.equals(r.device.pin()), "the code is still good afterwards");
            } finally { r.close(); }
        } });

        check("second critical fix check of #162: Back at the last moment before the finish (its socket open, nothing written) sends nothing and stores nothing", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                cancel.beforeFinishGate = new Runnable() { @Override public void run() { cancel.cancel(); } }; // the screen is left right here
                try {
                    r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9", cancel);
                    throw new AssertionError("must not pair");
                } catch (PhoneLink.CancelledException expected) { }
                expect(r.store.pairings() == 0 && r.store.phones().isEmpty() && r.link.paired() == null, "nothing stored on either side");
                expect(r.store.offerOpen(), "the device never saw a finish: its offer is still open");
            } finally { r.close(); }
        } });

        check("second critical fix check of #162: Back after the finish was sent does not stop it: the run ends, stored on both sides", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                PhoneListener.Pairing offer = r.listener.openOffer();
                final CountDownLatch acted = new CountDownLatch(1), backPressed = new CountDownLatch(1);
                r.listener.beforePairedReply = new Runnable() { @Override public void run() { // the finish is out and acted on; the answer is held until Back has been pressed
                    acted.countDown();
                    try { backPressed.await(30, TimeUnit.SECONDS); } catch (InterruptedException stop) { Thread.currentThread().interrupt(); }
                } };
                final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                Thread back = new Thread(new Runnable() { @Override public void run() {
                    try { if (acted.await(30, TimeUnit.SECONDS)) cancel.cancel(); } catch (InterruptedException stop) { return; } finally { backPressed.countDown(); }
                } });
                back.start();
                PhoneLink.Pairing made = r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9", cancel);
                back.join(3000);
                expect(cancel.cancelled(), "Back was pressed while the device held the answer");
                expect(made.devicePin.equals(r.device.pin()) && r.store.isPaired(r.phoneKey.pin()) && r.link.paired() != null, "both sides stored it");
            } finally { r.close(); }
        } });

        check("last critical fix check of #162: Back while the finish is out, and that finish then fails: no other place is tried", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0}); // its main port is not on the link's list: a lost answer cannot be recovered
            try (Staller next = new Staller(TestIdentity.make(r.dir, "next"))) {
                PhoneListener.Pairing offer = r.listener.openOffer();
                final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                cancel.afterFinishGate = new Runnable() { @Override public void run() { cancel.cancel(); } }; // Back just after the send-time gate
                r.listener.dropNextPairedReply = true; // the finish is acted on, and its answer never comes
                try {
                    r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort, next.port()), "Pixel 9", cancel);
                    throw new AssertionError("must not report a pairing");
                } catch (PhoneLink.CancelledException expected) { }
                Thread.sleep(300);
                expect(next.requests.isEmpty(), "the second place was never contacted: " + next.requests.size());
            } finally { r.close(); }
        } });

        check("critical fix check of #162 at e3603a8: a finish fails, the next place stalls in begin, and Back then closes it", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0}); // its main port is not on the link's list: a lost answer cannot be recovered
            try (Staller next = new Staller(TestIdentity.make(r.dir, "next"))) {
                PhoneListener.Pairing offer = r.listener.openOffer();
                final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                r.listener.dropNextPairedReply = true; // the first place's finish fails, with the screen still open
                final Throwable[] ended = {null};
                Thread worker = new Thread(new Runnable() { @Override public void run() {
                    try { r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort, next.port()), "Pixel 9", cancel); } catch (Throwable error) { ended[0] = error; }
                } });
                worker.start();
                long deadline = System.currentTimeMillis() + 20_000;
                while (next.requests.isEmpty() && System.currentTimeMillis() < deadline) Thread.sleep(20);
                expect(!next.requests.isEmpty(), "the second place's begin is out");
                long back = System.currentTimeMillis();
                cancel.cancel(); // Back while the second place stalls
                worker.join(5_000);
                expect(!worker.isAlive(), "Back closed the stalled begin (the worker is still blocked)");
                expect(ended[0] instanceof PhoneLink.CancelledException, "cancelled, got " + ended[0]);
                expect(System.currentTimeMillis() - back < 5_000, "promptly");
            } finally { r.close(); }
        } });

        check("last critical fix check of #162: the short code's begin and finish write the phone's request line (route and status, never the body)", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            java.io.PrintStream before = System.err;
            ByteArrayOutputStream captured = new ByteArrayOutputStream();
            String saved = System.getProperty("pba.debuglog");
            try {
                System.setProperty("pba.debuglog", "1");
                Thread.sleep(1100); // PhoneLink.Debug reads the switch at most once a second
                PhoneListener.Pairing offer = r.listener.openOffer();
                System.setErr(new java.io.PrintStream(captured, true, "UTF-8"));
                r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9");
                System.setErr(before);
                String log = captured.toString("UTF-8");
                expect(log.contains("link POST /gw/v1/pair/code/begin -> 200 ") && log.contains("link POST /gw/v1/pair/code/finish -> 200 "), "both lines: " + log);
                expect(!log.contains("Pixel 9") && !log.contains(offer.offer.shortCode) && !log.contains("confirm"), "no body in them");
            } finally {
                System.setErr(before);
                if (saved == null) System.clearProperty("pba.debuglog"); else System.setProperty("pba.debuglog", saved);
                r.close();
            }
        } });

        check("second critical fix check of #162: Back raced against the pairing 20 times: a cancelled run is never stored by the device, a finished one always by both", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                java.util.Random random = new java.util.Random(162);
                PhoneListener.Pairing first = r.listener.openOffer();
                long started = System.nanoTime();
                r.link.pairWithCode(first.offer.shortCode, at(first.codePort), "Pixel 9"); // how long one pairing takes here: Back lands anywhere in it
                int span = (int) Math.max(5, (System.nanoTime() - started) / 1_000_000L);
                int cancelled = 0, finished = 0;
                for (int i = 0; i < 20; i++) {
                    PhoneListener.Pairing offer = r.listener.openOffer();
                    final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
                    final long wait = random.nextInt(span + span / 4);
                    Thread back = new Thread(new Runnable() { @Override public void run() {
                        try { Thread.sleep(wait); } catch (InterruptedException stop) { return; }
                        cancel.cancel();
                    } });
                    int before = r.store.pairings();
                    back.start();
                    boolean paired;
                    try {
                        r.link.pairWithCode(offer.offer.shortCode, at(offer.codePort), "Pixel 9", cancel);
                        paired = true;
                    } catch (PhoneLink.CancelledException stopped) {
                        paired = false;
                    }
                    back.join(3000);
                    expect(r.store.pairings() == before + (paired ? 1 : 0), "run " + i + " (Back after " + wait + " ms): the device stored " + (r.store.pairings() - before) + ", the phone " + (paired ? "paired" : "was cancelled"));
                    if (paired) finished++; else cancelled++;
                }
                System.out.println("INFO race: " + cancelled + " cancelled, " + finished + " finished, Back within " + span + " ms"); // not a check line
            } finally { r.close(); }
        } });

        check("critical round of #162: two pairings on one link are one after the other, so a late answer of the first never overwrites the second", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            PhoneLinkCheck.Fixture other = new PhoneLinkCheck.Fixture(new int[] {0});
            try {
                final PhoneListener.Pairing first = other.listener.openOffer();
                PhoneListener.Pairing second = r.listener.openOffer();
                final CountDownLatch held = new CountDownLatch(1), release = new CountDownLatch(1);
                other.listener.beforePairedReply = new Runnable() { @Override public void run() { // the first device stores the phone, then holds its answer until the test lets it go
                    held.countDown();
                    try { release.await(30, TimeUnit.SECONDS); } catch (InterruptedException stop) { Thread.currentThread().interrupt(); }
                } };
                final PhoneLink link = r.link;
                final Throwable[] failed = {null}, newerFailed = {null};
                Thread older = new Thread(new Runnable() { @Override public void run() {
                    try { link.pairWithCode(first.offer.shortCode, at(first.codePort), "Pixel 9"); } catch (Throwable error) { failed[0] = error; }
                } });
                older.start();
                expect(held.await(30, TimeUnit.SECONDS), "the first device stored the phone and is holding its answer");
                final PhoneListener.Pairing newerOffer = second;
                Thread newer = new Thread(new Runnable() { @Override public void run() { // the user's newer pairing
                    try { link.pairWithCode(newerOffer.offer.shortCode, at(newerOffer.codePort), "Pixel 9"); } catch (Throwable error) { newerFailed[0] = error; }
                } });
                newer.start();
                // The newer pairing has to wait for the first one's finish: let the first answer come once it is queued behind it (a link with no such order lets it finish first).
                long deadline = System.currentTimeMillis() + 30_000;
                boolean queued = false;
                while (!(queued = queuedInPairing(newer)) && newer.getState() != Thread.State.TERMINATED && System.currentTimeMillis() < deadline) Thread.sleep(5);
                release.countDown();
                expect(queued, "the newer pairing was queued behind the first one's finish while its answer was held");
                older.join(15000);
                newer.join(15000);
                expect(!newer.isAlive() && newerFailed[0] == null, "the newer pairing: " + newerFailed[0]);
                expect(!older.isAlive(), "the first pairing ended");
                expect(failed[0] == null, "the first pairing: " + failed[0]);
                expect(other.store.isPaired(r.phoneKey.pin()) && r.store.isPaired(r.phoneKey.pin()), "both devices list the phone");
                expect(link.paired().devicePin.equals(r.device.pin()), "the phone keeps the newer pairing, not the late one");
            } finally { other.close(); r.close(); }
        } });

        check("review of #162: a completion tells which offer was used, so a Pair screen showing a newer code can ignore an older one's", new Body() { @Override public void run() throws Exception {
            PhoneLinkClientCheck.Rig r = new PhoneLinkClientCheck.Rig(new int[] {0});
            try {
                final List<Long> told = Collections.synchronizedList(new ArrayList<Long>());
                r.listener.setOnPaired(new PhoneListener.Paired() { @Override public void paired(String name, long offer) { told.add(offer); } });
                PhoneListener.Pairing first = r.listener.openOffer();
                PhoneListener.Pairing second = r.listener.openOffer();
                expect(second.offer.generation > first.offer.generation, "a newer offer has a newer generation");
                r.link.pairWithCode(second.offer.shortCode, at(second.codePort), "Pixel 9");
                long deadline = System.currentTimeMillis() + 3000;
                while (told.isEmpty() && System.currentTimeMillis() < deadline) Thread.sleep(20);
                expect(told.size() == 1 && told.get(0) == second.offer.generation, "told the second offer's generation: " + told);
            } finally { r.close(); }
        } });

        check("the pairing port's short-code routes refuse malformed bodies, other methods and a missing client key; no offer, no run", new Body() { @Override public void run() throws Exception {
            PhoneLinkCheck.Fixture f = new PhoneLinkCheck.Fixture(new int[] {0});
            try {
                PhoneListener.Pairing offer = f.listener.openOffer();
                String begin = Wire.BEGIN_PATH, finish = Wire.FINISH_PATH;
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(begin, "{\"x\":\"00\"}"), offer.codePort, f.device.pin())).equals("400"), "short x");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(begin, "{\"x\":5}"), offer.codePort, f.device.pin())).equals("400"), "x not a string");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(begin, "[]"), offer.codePort, f.device.pin())).equals("400"), "not an object");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(begin, "{\"x\":\"" + new String(new char[130]).replace('\0', 'g') + "\"}"), offer.codePort, f.device.pin())).equals("400"), "not hex");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.get(begin), offer.codePort, f.device.pin())).equals("404"), "GET");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(finish, "{\"session\":\"" + Spake2.toHex(new byte[16]) + "\",\"confirm\":\"" + Spake2.toHex(new byte[32]) + "\",\"name\":\"A\"}"), offer.codePort, f.device.pin())).equals("401"), "unknown run");
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(finish, "{\"session\":\"x\"}"), offer.codePort, f.device.pin())).equals("401"), "a finish with a missing confirmation is answered, not served");
                String message = Spake2.toHex(new Phone(offer.offer.shortCode).party.message());
                String noKey = f.call(null, PhoneLinkCheck.post(begin, "{\"x\":\"" + message + "\"}"), offer.codePort, f.device.pin());
                expect(!noKey.startsWith("HTTP/1.0 200"), "a client with no certificate gets no run: " + noKey);
                expect(PhoneLinkCheck.status(f.call(f.phone, PhoneLinkCheck.post(begin, "{\"x\":\"" + message + "\"}"), offer.codePort, f.device.pin())).equals("200"), "a good begin");
                f.listener.closeOffer();
                PhoneLinkCheck.awaitPorts("code", 0);
                expect(f.call(f.phone, PhoneLinkCheck.post(begin, "{\"x\":\"" + message + "\"}"), offer.codePort, f.device.pin()).startsWith("ERR"), "no offer, the port is closed");
            } finally { f.close(); }
        } });

        check("a typed address is an IPv4 address, a colon and a port from 1 to 65535; anything else is refused", new Body() { @Override public void run() throws Exception {
            PhoneLink.Target ok = PhoneLink.Target.parse(" 192.168.1.20:41234 ");
            expect(ok != null && ok.address.equals("192.168.1.20") && ok.port == 41234, "a good one");
            for (String bad : new String[] {null, "", "192.168.1.20", "192.168.1.20:", "192.168.1.20:0", "192.168.1.20:65536", "192.168.1.20:123456", "300.1.1.1:80", "example.org:80", "[::1]:80", "192.168.1.20:80/x", "1.2.3:80"}) {
                expect(PhoneLink.Target.parse(bad) == null, "must refuse " + bad);
            }
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
