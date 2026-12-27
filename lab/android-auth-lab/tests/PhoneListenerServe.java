package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Runs the real PhoneListener for the Python tests of lab/client/phonelink.py, in front of either a stub job server of its own or a
 * real one (the app's JobServer, run by tests/StubJobRunner.java) named by --job-port N --token-file FILE. The Linux-mode backend
 * ("/vm/v1/...") is a stub agentd of its own (PhoneLinkCheck.AgentdStub, with the enrollment route) or a real agentd named by
 * --agentd-port N; in both cases its token is read on each request from the file --agentd-token-file FILE, or from
 * agentd-token in a temporary directory (absent: not enrolled), like the app reads files/linuxmode/agentd-token.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.PhoneListenerServe [--job-port N --token-file FILE]
 *         [--agentd-port N] [--agentd-token-file FILE] [--state-dir DIR] [--port N] [--address A ...]
 *
 * --address A (repeatable) is an address the device tells in its offer and its /gw/v1/info instead of 127.0.0.1: the emulator reaches the workstation at 10.0.2.2.
 *
 * --state-dir DIR keeps the device's key and the pairing store in DIR (made on the first start, loaded after): a second process on
 * the same DIR is the same device with the same paired phones, which is how a test restarts the listener. --port N asks for that
 * listener port instead of a free one, so a restarted listener is found at the address the phones remember.
 *
 * Prints one JSON line when ready, then answers one JSON line per line read from standard input, and exits when it closes:
 *   start:            {"port": N, "pin": "...", "job_port": N, "stub_heads_file": "...", "agentd_port": N, "agentd_token_file": "..."}
 *   offer             {"offer": "pba://...", "pairing_port": N, "short_code": "482 913", "code_port": N}   (secrets for five minutes: the test reads them, nothing logs them)
 *   phones            {"phones": ["<id>", ...]}
 *   unpair <id>       {"unpaired": true|false}
 *   heads             {"heads": N}   and writes what the stub saw to stub_heads_file (only with the stub)
 *   agentd_heads      {"agentd_heads": N}   and writes what the agentd stub saw to agentd_heads.txt next to stub_heads_file (only with the stub)
 *   agentd_offer CODE {"offer_open": true}   opens an enrollment offer for CODE on the agentd stub (only with the stub)
 *   enroll CODE [NAME]  {"enrolled": true, "id": "..."} or {"enrolled": false, "reason": "BAD_CODE|..."}   the app's own AgentdEnrollment
 *                     sends the code to agentd (the stub or --agentd-port) and stores the token next to the agentd token file, which must
 *                     be named agentd-token, where the listener reads it on each request
 *   forget            {"forgotten": true}   removes that token (the app's "forget Linux mode")
 * Not shipped.
 */
public final class PhoneListenerServe {
    public static void main(String[] args) throws Exception {
        int jobPort = 0, agentdPort = 0, listenPort = 0;
        File tokenFile = null, agentdTokenFile = null, stateDir = null;
        final List<String> offered = new ArrayList<String>();
        for (int i = 0; i < args.length; i++) {
            if (args[i].equals("--job-port")) jobPort = Integer.parseInt(args[++i]);
            else if (args[i].equals("--token-file")) tokenFile = new File(args[++i]);
            else if (args[i].equals("--agentd-port")) agentdPort = Integer.parseInt(args[++i]);
            else if (args[i].equals("--agentd-token-file")) agentdTokenFile = new File(args[++i]);
            else if (args[i].equals("--state-dir")) stateDir = new File(args[++i]);
            else if (args[i].equals("--port")) listenPort = Integer.parseInt(args[++i]);
            else if (args[i].equals("--address")) offered.add(args[++i]);
        }
        final File dir = stateDir != null ? stateDir : Files.createTempDirectory("serve").toFile();
        dir.mkdirs();
        final PhoneLinkCheck.Stub stub = jobPort == 0 ? new PhoneLinkCheck.Stub() : null;
        final PhoneLinkCheck.AgentdStub agentd = agentdPort == 0 ? new PhoneLinkCheck.AgentdStub() : null;
        final int upstreamPort = stub != null ? stub.port() : jobPort;
        final int vmPort = agentd != null ? agentd.port() : agentdPort;
        final File tokens = tokenFile;
        final File vmTokens = agentdTokenFile != null ? agentdTokenFile : new File(dir, "agentd-token");
        final TestIdentity device = new File(dir, "device.p12").isFile() ? TestIdentity.load(dir, "device") : TestIdentity.make(dir, "device");
        final PairingStore store = new PairingStore(new File(dir, "pairing"));
        final PhoneListener listener = new PhoneListener(device, store, new PhoneListener.Upstream() {
            @Override public int port() { return upstreamPort; }
            @Override public String token() {
                if (tokens == null) return PhoneLinkCheck.TOKEN;
                try { return new String(Files.readAllBytes(tokens.toPath()), StandardCharsets.UTF_8).trim(); } catch (java.io.IOException unreadable) { return null; }
            }
            @Override public String deviceName() { return "Serve Tablet"; }
            @Override public List<String> addresses() { return new ArrayList<String>(offered.isEmpty() ? Arrays.asList("127.0.0.1") : offered); }
        }, new int[] {listenPort});
        listener.setVmUpstream(new PhoneListener.VmUpstream() {
            @Override public int port() { return vmPort; }
            @Override public String token() {
                try {
                    String token = new String(Files.readAllBytes(vmTokens.toPath()), StandardCharsets.UTF_8).trim();
                    return token.isEmpty() ? null : token;
                } catch (java.io.IOException unreadable) { return null; }
            }
        });
        listener.setLinuxSupported(new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return true; } }); // this fixture stands for a device that supports Linux mode
        int port = listener.start();
        System.out.println("{\"port\":" + port + ",\"pin\":\"" + device.pin() + "\",\"job_port\":" + upstreamPort + ",\"stub_heads_file\":\"" + new File(dir, "heads.txt").getPath()
            + "\",\"agentd_port\":" + vmPort + ",\"agentd_token_file\":\"" + vmTokens.getPath() + "\"}");
        System.out.flush();
        java.io.BufferedReader in = new java.io.BufferedReader(new java.io.InputStreamReader(System.in, StandardCharsets.UTF_8));
        String line;
        while ((line = in.readLine()) != null) {
            if (line.startsWith("offer")) {
                PhoneListener.Pairing pairing = listener.openOffer();
                PhoneLink.Offer offer = new PhoneLink.Offer(offered.isEmpty() ? Arrays.asList("127.0.0.1") : offered, port, pairing.port, device.pin(), pairing.offer.code, "Serve Tablet");
                System.out.println("{\"offer\":\"" + offer.uri() + "\",\"pairing_port\":" + pairing.port + ",\"short_code\":\"" + ShortCode.display(pairing.offer.shortCode) + "\",\"code_port\":" + pairing.codePort + "}");
            } else if (line.startsWith("phones")) {
                StringBuilder ids = new StringBuilder();
                for (PairingStore.Phone phone : store.phones()) { if (ids.length() > 0) ids.append(','); ids.append('"').append(phone.id).append('"'); }
                System.out.println("{\"phones\":[" + ids + "]}");
            } else if (line.startsWith("unpair ")) {
                System.out.println("{\"unpaired\":" + listener.unpair(line.substring(7).trim()) + "}");
            } else if (line.startsWith("heads") && stub != null) {
                StringBuilder all = new StringBuilder();
                synchronized (stub.heads) { for (String head : stub.heads) all.append(head.replace("\r\n", "|")).append('\n'); }
                Files.write(new File(dir, "heads.txt").toPath(), all.toString().getBytes(StandardCharsets.UTF_8));
                System.out.println("{\"heads\":" + stub.heads.size() + "}");
            } else if (line.startsWith("agentd_heads") && agentd != null) {
                StringBuilder all = new StringBuilder();
                synchronized (agentd.heads) { for (String head : agentd.heads) all.append(head.replace("\r\n", "|")).append('\n'); }
                Files.write(new File(dir, "agentd_heads.txt").toPath(), all.toString().getBytes(StandardCharsets.UTF_8));
                System.out.println("{\"agentd_heads\":" + agentd.heads.size() + "}");
            } else if (line.startsWith("agentd_offer ") && agentd != null) {
                agentd.openOffer(line.substring(13).trim(), 300_000);
                System.out.println("{\"offer_open\":true}");
            } else if (line.startsWith("enroll ")) {
                String[] words = line.substring(7).trim().split(" ", 2);
                System.out.println(enrollmentCall(vmTokens, vmPort, "enroll", words[0], words.length > 1 ? words[1] : "Serve phone"));
            } else if (line.equals("forget")) {
                System.out.println(enrollmentCall(vmTokens, vmPort, "forget"));
            } else {
                System.out.println("{\"error\":\"unknown command\"}");
            }
            System.out.flush();
        }
        listener.stop();
        System.exit(0);
    }

    /**
     * The app's own AgentdEnrollment, found by name and called by reflection: tests/test_phonelink.py compiles this class without that
     * source on its list, and the enrollment commands are only used by tests that do compile it (lab/client/tests/acp_e2e_support.py).
     */
    private static String enrollmentCall(File tokenFile, int port, String method, String... arguments) throws Exception {
        if (!tokenFile.getName().equals("agentd-token")) return "{\"enrolled\":false,\"reason\":\"the agentd token file must be named agentd-token\"}";
        Class<?> type;
        try {
            type = Class.forName(PhoneListenerServe.class.getPackage().getName() + ".AgentdEnrollment");
        } catch (ClassNotFoundException missing) {
            return "{\"enrolled\":false,\"reason\":\"AgentdEnrollment is not on the class path\"}";
        }
        java.lang.reflect.Constructor<?> constructor = type.getDeclaredConstructor(File.class, int.class);
        constructor.setAccessible(true);
        Object enrollment = constructor.newInstance(tokenFile.getAbsoluteFile().getParentFile(), port);
        Class<?>[] types = new Class<?>[arguments.length];
        Arrays.fill(types, String.class);
        java.lang.reflect.Method call = type.getDeclaredMethod(method, types);
        call.setAccessible(true);
        try {
            Object result = call.invoke(enrollment, (Object[]) arguments);
            return method.equals("enroll") ? "{\"enrolled\":true,\"id\":\"" + result + "\"}" : "{\"forgotten\":true}";
        } catch (java.lang.reflect.InvocationTargetException refused) {
            Throwable cause = refused.getCause();
            try {
                java.lang.reflect.Field reason = cause.getClass().getDeclaredField("reason"); // EnrollmentException's
                reason.setAccessible(true);
                return "{\"enrolled\":false,\"reason\":\"" + reason.get(cause) + "\"}";
            } catch (NoSuchFieldException other) {
                return "{\"enrolled\":false,\"reason\":\"" + cause.getClass().getSimpleName() + "\"}";
            }
        }
    }
}
