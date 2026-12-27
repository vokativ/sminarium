package com.vokativ.phoneagent.authlab;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * The fake {@link Link} of the screen tests (docs/PHONE_CLIENT.md section 7.4: "the screens, with a fake Link ... driven by canned
 * replies"). PhoneActivity uses it only when started with the lab extras {@code link=scripted}, {@code state}, {@code login}, {@code host}
 * and {@code job}, which phone_client_test.py sets over adb; nothing in the app starts it otherwise. TaskActivity then finds it in
 * {@link Link.App}. It answers the routes of PHONE_CLIENT.md section 5, GET /v1/health and the job routes of docs/JOB_API.md from
 * memory, never touches the network, and never keeps a pasted text or a task's words.
 *
 * state: connected | reconnecting | reconnecting_40s (40 seconds into it) | reconnecting_long (6 minutes) | unpaired | not_paired.
 * login: ok (waits for the user) | done (finishes by itself after a few polls) | timeout | failure | expired | busy | lost | slow_start (stays
 *        "starting" for 40 seconds, then fails with the device's "did not start in time" sentence: the still-waiting hint and the end of a stuck sign-in, R2-18).
 *        busy also refuses a status check (409); lost also makes a status check's poll 404.
 *        stale: a sign-in left open by an earlier attempt holds the device: the start is a 409 that names it, and it ends when the phone cancels it (R3-02), after which this one behaves as ok.
 * host:  ok | low | unplugged | off.
 * job:   ok (queued, running, then exited with 0 after about ten polls) | fail (ends failed) | cancel (runs until cancelled) | lost (every
 *        poll of the job is 404, as after a restart of the device).
 * away:  comma-separated, for the away-from-home screens: home (the default: this phone is on the device's Wi-Fi) | away (mobile data, Wi-Fi
 *        off) | nodata (neither) | offline (every network listed lacks Android's validated internet) | noaddr (the device lists no Tailscale address) | unreachable (the Tailscale test finds no answer);
 *        this phone's own Tailscale (Tailscale is on, by default): noapp (not installed) | tsoff (installed, no VPN) | notunnel (on, but Tailscale's resolver is silent) | othertailnet (on, resolves its own name, not the device's); each of these four also makes the test find no answer;
 *        hostoff (the device said, the last time it answered, that its own Tailscale is off: the outage sentence adds it);
 *        dropjob (the connection is lost, 40 seconds ago, right after the answer that shows the task running: a running task that loses the device) | dropqueued (the same, right after the answer that shows it still queued).
 * accounts: some (the default: Codex signed in, Claude signed out, the rest unknown) | none (Codex signed out too: no sign-in has worked
 *        yet, so home shows its setup form, issue #118 R2-07, until a scripted sign-in finishes) | none_linux (the same, and GET /gw/v1/info
 *        offers Linux mode, enrolled: its agents sign in inside Linux mode, so home is task first). Without none_linux, /gw/v1/info is 404.
 *
 * A status check (POST /v1/logins with action status) is done after three polls and leaves Pi and Oh My Pi "signed_out".
 * Sign out (POST /v1/accounts/&lt;agent&gt;/logout, docs/PHONE_CLIENT.md 5.6) answers after about two seconds and leaves that agent "signed_out". With
 * job=signout_task the agent has a task running: without {@code stop_tasks} the answer is 409 busy tasks (the phone's second confirmation); with
 * job=signout_fails every sign-out answers 500 "Could not finish signing out." and the agent's state becomes unknown; with job=signout_missing it
 * answers 404 "not found", as a device whose app is older than the sign-out route does (24 November 2026).
 */
final class ScriptedLink implements Link {
    /** How many polls of a waiting sign-in pass before a scripted ending (a bit more than that many seconds: the screen slows its polls when the answers repeat, {@link PollPace}). */
    private static final int WAIT_POLLS = 6;
    /** ... and at least this long: on the Android 10 and 12 emulator images one screen read takes seconds, and six one-second polls ended
     * a sign-in before the test could see its code (22 November 2026). */
    private static final long WAIT_MILLIS = 15_000;
    private static final String ID = "0123456789abcdef";
    private static final long SLOW_START_MILLIS = 40_000;

    private static final String JOB_ID = "00112233445566ff", STATUS_ID = "fedcba9876543210", STALE_ID = "0badc0de0badc0de";
    /** Polls of a job that answer queued, then running; the next one is the ending. */
    private static final int JOB_QUEUED_POLLS = 2, JOB_RUNNING_POLLS = 8;
    private static final String[] JOB_LOG = {"Starting the task\n", "Reading the files\n", "Writing the answer\n", "All done.\n"};

    private final String login, host, job;
    private final boolean noneYet, linux, many; // accounts=none or none_linux; none_linux; many
    private PhoneLink.Pairing pairing;
    private PhoneLink.Connection connection;
    private volatile PhoneLink.Listener observer;
    private long startedMillis = System.currentTimeMillis();
    private String harness = "codex", provider;
    /** The agents signed out on this link (docs/PHONE_CLIENT.md 5.6), and those whose sign-out failed (state unknown). */
    private final Set<String> signedOut = new HashSet<>(), unproven = new HashSet<>();
    private int polls, pastedAt;
    private boolean cancelled, input, signedInNow;
    private int jobPolls, statusPolls;
    private boolean jobMade, jobCancelled;
    private boolean statusOpen, loginOpen; // the device's one-session gate: a status check or a sign-in holds it until it ends or is cancelled
    private boolean staleOpen; // login=stale: a sign-in an earlier attempt left open holds the gate until the phone cancels it (R3-02)
    private String jobKey, statusHarness, statusProvider, checkedPiProvider;
    private final Set<String> checked = new HashSet<>();

    private final Set<String> away = new HashSet<>();

    ScriptedLink(String state, String login, String host, String job, String awayTokens, String accounts) {
        this.login = login == null ? "ok" : login;
        this.host = host == null ? "ok" : host;
        this.job = job == null ? "ok" : job;
        this.noneYet = "none".equals(accounts) || "none_linux".equals(accounts);
        this.many = "many".equals(accounts);
        this.linux = "none_linux".equals(accounts);
        staleOpen = "stale".equals(this.login);
        if (awayTokens != null) for (String token : awayTokens.split(",")) away.add(token.trim());
        String start = state == null ? "connected" : state;
        if (!"not_paired".equals(start)) pairing = new PhoneLink.Pairing("Tablet", "0000000000000000000000000000000000000000000000000000000000000000",
            Arrays.asList("192.168.1.20", "100.101.2.3"), 8771, null);
        long now = System.currentTimeMillis();
        switch (start) {
            case "reconnecting": connection = new PhoneLink.Connection(PhoneLink.State.RECONNECTING, now, 1); break;
            case "reconnecting_40s": connection = new PhoneLink.Connection(PhoneLink.State.RECONNECTING, now - 40_000L, 3); break;
            case "reconnecting_long": connection = new PhoneLink.Connection(PhoneLink.State.RECONNECTING, now - 6 * 60_000L, 9); break;
            case "unpaired": connection = new PhoneLink.Connection(PhoneLink.State.UNPAIRED, now, 0); break;
            case "not_paired": connection = new PhoneLink.Connection(PhoneLink.State.NOT_PAIRED, now, 0); break;
            default: connection = new PhoneLink.Connection(PhoneLink.State.CONNECTED, now, 0); break;
        }
    }

    @Override public synchronized PhoneLink.Pairing paired() { return pairing; }

    @Override public synchronized PhoneLink.Pairing pair(String offerUri, String phoneName) throws IOException {
        PhoneLink.Offer offer = PhoneLink.Offer.parse(offerUri); // the same rules as the real link: a bad text is refused here too
        pairing = new PhoneLink.Pairing(offer.name, offer.pin, offer.addresses, offer.port, null);
        change(PhoneLink.State.CONNECTED, 0);
        return pairing;
    }

    /** The same rules for what is typed as the real link; a made-up device answers for any well-formed code. */
    @Override public synchronized PhoneLink.Pairing pairWithCode(String typedCode, List<PhoneLink.Target> targets, String phoneName, PhoneLink.Cancel cancel) throws IOException {
        ShortCode.normalise(typedCode);
        if (targets.isEmpty()) throw new IOException("the phone did not find the device");
        pairing = new PhoneLink.Pairing("Scripted device", "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq", Arrays.asList(targets.get(0).address), targets.get(0).port, null);
        change(PhoneLink.State.CONNECTED, 0);
        return pairing;
    }

    @Override public synchronized void forget() { pairing = null; change(PhoneLink.State.NOT_PAIRED, 0); }

    @Override public synchronized PhoneLink.Connection connection() { return connection; }

    /** Answering now while connected; while it is not, the scripted device last answered a minute and a half before the state began (the screens say "Last reached ..."). */
    @Override public synchronized long lastAnsweredMillis() {
        if (pairing == null) return 0;
        return connection.state == PhoneLink.State.CONNECTED ? System.currentTimeMillis() : connection.sinceMillis - 90_000L;
    }

    /** A scripted pairing is never restored from disk: it is live unless there is none or the script says it was unpaired. */
    @Override public synchronized PhoneLink.Revalidation revalidate() {
        return PhoneLink.livePin(pairing, connection) != null ? PhoneLink.Revalidation.LIVE : PhoneLink.Revalidation.REFUSED;
    }

    @Override public void setObserver(PhoneLink.Listener value) { observer = value; }

    /** "Try now" brings a reconnecting scripted device back, as the real loop does when the device answers. */
    @Override public synchronized void reconnectNow() {
        if (connection.state == PhoneLink.State.RECONNECTING) change(PhoneLink.State.CONNECTED, 0);
    }

    @Override public void start() { }

    @Override public void stop() { }

    @Override public boolean opensBrowser() { return false; }

    @Override public boolean hasTailscaleAddress() { return !away.contains("noaddr"); }

    @Override public boolean hostTailscaleOff() { return away.contains("hostoff"); }

    @Override public void learnTailscaleAddresses() throws IOException {
        if (away.contains("noaddr") || away.contains("away") || away.contains("nodata")) throw new IOException("scripted: the device cannot be reached now");
    }

    @Override public String reachViaTailscale() throws IOException {
        if (away.contains("noaddr")) throw new PhoneLink.NoTailscaleAddressException("scripted: no Tailscale address");
        if (away.contains("unreachable") || away.contains("noapp") || away.contains("tsoff") || away.contains("notunnel") || away.contains("othertailnet")) throw new IOException("scripted: no answer");
        return away.contains("viaother") ? "192.168.1.20" : "100.101.2.3"; // viaother: the device answered at its home address, over another Tailscale device's subnet route
    }

    /** The scripted phone's network: {@link #networkOf} over this link's away tokens. */
    @Override public AwaySetup.Network network() { return networkOf(away); }

    /** The comma-separated lab tokens of the {@code away} extra, as a set (empty for null). */
    static Set<String> tokens(String list) {
        Set<String> out = new HashSet<>();
        if (list != null) for (String token : list.split(",")) if (!token.trim().isEmpty()) out.add(token.trim());
        return out;
    }

    /**
     * The scripted phone: on the device's Wi-Fi (the default), on mobile data only (away), or on neither (nodata); the networks never change. The
     * networks are validated by Android unless the token offline is given (a captive portal, or no route out: this phone itself has no internet).
     * The real link takes the same network in a lab run ({@link Link.App#labNetwork}) so its real connection attempts can be judged as "away".
     */
    static AwaySetup.Network networkOf(final Set<String> away) {
        final boolean wifi = !away.contains("away") && !away.contains("nodata");
        final boolean data = !away.contains("nodata");
        final boolean validated = !away.contains("offline");
        final List<AwaySetup.Net> networks = new java.util.ArrayList<>();
        if (wifi) networks.add(new AwaySetup.Net(true, false, true, validated, Arrays.asList(new AwaySetup.Addr("192.168.1.30", 24))));
        if (data) networks.add(new AwaySetup.Net(false, true, true, validated, Arrays.asList(new AwaySetup.Addr("10.20.30.40", 30))));
        return new AwaySetup.Network() {
            @Override public List<AwaySetup.Net> networks() { return networks; }

            @Override public long changes() { return 0; }

            @Override public boolean observing() { return true; }

            @Override public TailscaleState tailscale() {
                if (away.contains("noapp")) return TailscaleState.read(false, new java.util.ArrayList<TailscaleState.Vpn>());
                if (away.contains("tsoff")) return TailscaleState.read(true, new java.util.ArrayList<TailscaleState.Vpn>());
                return TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.9"), Arrays.asList(MagicDns.RESOLVER), "tail1234.ts.net")));
            }

            @Override public MagicDns.Reply reverse(String ipv4) {
                if (away.contains("notunnel")) return MagicDns.Reply.SILENT;
                if ("100.101.2.9".equals(ipv4)) return new MagicDns.Reply(true, "phone.tail1234.ts.net");
                if (away.contains("othertailnet")) return new MagicDns.Reply(true, null, true); // NXDOMAIN: the name is not on this network
                return new MagicDns.Reply(true, "tablet.tail1234.ts.net");
            }
        };
    }

    private void change(PhoneLink.State state, int attempt) {
        connection = new PhoneLink.Connection(state, System.currentTimeMillis(), attempt);
        PhoneLink.Listener current = observer;
        if (current != null) current.onConnection(connection);
    }

    // --- the routes ---------------------------------------------------------------------------------------------------------------

    @Override public synchronized PhoneLink.Reply call(String method, String path, byte[] body) throws IOException { return call(method, path, body, null); }

    @Override public synchronized PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
        if (pairing == null) throw new PhoneLink.NotPairedException("this phone is not paired with a device");
        if (connection.state == PhoneLink.State.RECONNECTING) throw new IOException("the device did not answer");
        if (connection.state == PhoneLink.State.UNPAIRED) throw new PhoneLink.NotPairedException("unpaired");
        try {
            if (method.equals("GET") && path.equals("/v1/accounts")) return reply(200, accounts());
            if (linux && method.equals("GET") && path.equals("/gw/v1/info")) {
                JSONArray backends = new JSONArray().put(new JSONObject().put("id", "app").put("prefix", "/v1"))
                    .put(new JSONObject().put("id", "vm").put("prefix", "/vm/v1").put("supported", true).put("enrolled", true));
                return reply(200, new JSONObject().put("backends", backends));
            }
            if (method.equals("POST") && path.startsWith("/v1/accounts/") && path.endsWith("/logout")) return signOut(path.substring(13, path.length() - 7), new JSONObject(new String(body, StandardCharsets.UTF_8)));
            if (method.equals("POST") && path.equals("/v1/jobs")) return makeJob(new JSONObject(new String(body, StandardCharsets.UTF_8)), idempotencyKey);
            if (method.equals("GET") && path.equals("/v1/jobs/" + JOB_ID)) return jobState();
            if (method.equals("POST") && path.equals("/v1/jobs/" + JOB_ID + "/cancel")) {
                jobCancelled = true;
                return reply(200, new JSONObject().put("id", JOB_ID).put("state", "cancelling"));
            }
            if (method.equals("GET") && path.equals("/v1/logins/" + STATUS_ID)) return statusPoll();
            if (method.equals("GET") && path.equals("/v1/health")) return reply(200, health());
            if (method.equals("POST") && path.equals("/v1/logins")) return start(new JSONObject(new String(body, StandardCharsets.UTF_8)));
            if (path.equals("/v1/logins/" + ID) && method.equals("GET")) return poll();
            if (path.equals("/v1/logins/" + ID + "/input") && method.equals("POST")) return paste(new JSONObject(new String(body, StandardCharsets.UTF_8)));
            if (path.equals("/v1/logins/" + STATUS_ID + "/cancel") && method.equals("POST")) {
                statusOpen = false;
                return reply(200, new JSONObject().put("id", STATUS_ID).put("state", "cancelled"));
            }
            if (path.equals("/v1/logins/" + STALE_ID + "/cancel") && method.equals("POST")) {
                staleOpen = false;
                return reply(200, new JSONObject().put("id", STALE_ID).put("state", "cancelled").put("stopped", true));
            }
            if (path.equals("/v1/logins/" + ID + "/cancel") && method.equals("POST")) {
                cancelled = true;
                loginOpen = false;
                return reply(200, new JSONObject().put("id", ID).put("state", "cancelled"));
            }
            return reply(404, new JSONObject().put("error", "not found"));
        } catch (JSONException bad) {
            throw new IOException("scripted link: " + bad.getMessage());
        }
    }

    /** The job's files: a tar with one small file, the way the device's /files writes it (a header, the data, two zero blocks). */
    @Override public synchronized int download(String path, OutputStream sink) throws IOException {
        if (pairing == null) throw new PhoneLink.NotPairedException("this phone is not paired with a device");
        if (connection.state == PhoneLink.State.RECONNECTING) throw new IOException("the device did not answer");
        if (connection.state == PhoneLink.State.UNPAIRED) throw new PhoneLink.NotPairedException("unpaired");
        if (!path.equals("/v1/jobs/" + JOB_ID + "/files") || "lost".equals(job)) return 404;
        sink.write(tar());
        return 200;
    }

    private static byte[] tar() {
        byte[] content = "hello from the scripted agent\n".getBytes(StandardCharsets.UTF_8);
        byte[] out = new byte[512 + 512 + 1024];
        byte[] head = new byte[512];
        put(head, 0, "./hello.txt");
        put(head, 100, "0000644");
        put(head, 108, "0000000");
        put(head, 116, "0000000");
        put(head, 124, octal(content.length, 11));
        put(head, 136, "00000000000");
        put(head, 148, "        ");
        head[156] = '0';
        put(head, 257, "ustar");
        put(head, 263, "00");
        int sum = 0;
        for (byte each : head) sum += each & 0xff;
        put(head, 148, octal(sum, 6));
        head[154] = 0;
        head[155] = ' ';
        System.arraycopy(head, 0, out, 0, 512);
        System.arraycopy(content, 0, out, 512, content.length);
        return out; // the rest is zeros: the padding of the data block and the two end-of-archive blocks
    }

    private static void put(byte[] block, int offset, String text) {
        byte[] bytes = text.getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(bytes, 0, block, offset, bytes.length);
    }

    private static String octal(long value, int width) {
        StringBuilder digits = new StringBuilder(Long.toOctalString(value));
        while (digits.length() < width) digits.insert(0, '0');
        return digits.toString();
    }

    private static PhoneLink.Reply reply(int status, JSONObject body) { return new PhoneLink.Reply(status, body.toString().getBytes(StandardCharsets.UTF_8)); }

    /** POST /v1/accounts/&lt;agent&gt;/logout, as LoginFlows answers it; waits like the device's one session. */
    private PhoneLink.Reply signOut(String agent, JSONObject request) throws JSONException {
        if (!agent.equals(request.optString("confirm"))) return reply(400, new JSONObject().put("error", "confirm must be the name of the agent in the path"));
        if ("signout_missing".equals(job)) return reply(404, new JSONObject().put("error", "not found")); // the listener of an older app: no such route
        if ("signout_task".equals(job) && !request.optBoolean("stop_tasks")) {
            return reply(409, new JSONObject().put("error", "Codex has a task running. Signing out stops it.").put("busy", "tasks").put("tasks", 1));
        }
        try { Thread.sleep(2000); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
        if ("signout_fails".equals(job)) {
            unproven.add(agent);
            return reply(500, new JSONObject().put("error", "Could not finish signing out."));
        }
        boolean was = !signedOut.contains(agent);
        signedOut.add(agent);
        return reply(200, new JSONObject().put("harness", agent).put("provider", JSONObject.NULL).put("state", "signed_out")
            .put("checked", System.currentTimeMillis() / 1000.0).put("removed", was));
    }

    /** The account list with this link's sign-outs applied. */
    private JSONObject accounts() throws JSONException {
        JSONObject out = listedAccounts();
        JSONArray list = out.getJSONArray("accounts");
        for (int i = 0; i < list.length(); i++) {
            JSONObject entry = list.getJSONObject(i);
            String agent = entry.getString("harness");
            if (signedOut.contains(agent)) entry.put("state", "signed_out").put("checked", System.currentTimeMillis() / 1000.0);
            else if (unproven.contains(agent)) entry.put("state", "unknown").put("checked", System.currentTimeMillis() / 1000.0);
        }
        return out;
    }

    private JSONObject listedAccounts() throws JSONException {
        double now = System.currentTimeMillis() / 1000.0;
        JSONArray list = new JSONArray();
        boolean codex = signedInNow && harness.equals("codex");
        list.put(account("codex", null, codex || !noneYet ? "signed_in" : "signed_out", codex ? now : many ? now - 2220 : now - 7200)); // none: a check said signed out; many: checked 37 minutes ago
        boolean claude = signedInNow && harness.equals("claude");
        list.put(account("claude", null, claude || many ? "signed_in" : "signed_out", claude ? now : many ? now - 600 : now - 60));
        list.put(account("agy", null, "unknown", signedInNow && harness.equals("agy") ? (Object) now : many ? (Object) (now - 900) : JSONObject.NULL)); // many: a sign-in went through, only a task can confirm it
        boolean piLogin = signedInNow && harness.equals("pi"), piChecked = checked.contains("pi") && !piLogin;
        list.put(account("pi", piLogin || many ? (piLogin ? provider : "openai") : piChecked ? checkedPiProvider : null, piLogin || many ? "signed_in" : piChecked ? "signed_out" : "unknown",
            piChecked || many ? (Object) now : JSONObject.NULL));
        if (!HarnessModules.paused("omp")) {
            boolean ompLogin = signedInNow && harness.equals("omp"), ompChecked = checked.contains("omp") && !ompLogin;
            list.put(account("omp", null, ompLogin ? "signed_in" : ompChecked ? "signed_out" : "unknown", ompChecked ? (Object) now : JSONObject.NULL));
        }
        boolean vibeLogin = signedInNow && harness.equals("vibe"), vibeChecked = checked.contains("vibe") && !vibeLogin;
        list.put(account("vibe", null, vibeLogin || many ? "signed_in" : vibeChecked ? "signed_out" : "unknown", vibeChecked || many ? (Object) now : JSONObject.NULL));
        return new JSONObject().put("accounts", list);
    }

    private static JSONObject account(String harness, String provider, String state, Object checked) throws JSONException {
        return new JSONObject().put("harness", harness).put("provider", provider == null ? JSONObject.NULL : provider)
            .put("state", state).put("checked", checked);
    }

    private JSONObject health() throws JSONException {
        JSONObject battery = new JSONObject().put("level", "low".equals(host) ? 9 : 72).put("charging", !"unplugged".equals(host) && !"low".equals(host));
        JSONObject service = new JSONObject().put("always_on", !"off".equals(host)).put("state", "off".equals(host) ? "off" : "ready")
            .put("battery", battery).put("limits", new JSONObject().put("background_restricted", false));
        return new JSONObject().put("ok", true).put("service", service);
    }

    /** POST /v1/jobs: the first request with a key makes the job, the same key again is the replay. */
    private PhoneLink.Reply makeJob(JSONObject request, String key) throws JSONException {
        if (jobMade && key != null && key.equals(jobKey)) return reply(200, new JSONObject().put("id", JOB_ID).put("replayed", true));
        if (request.optString("harness", "").isEmpty() || request.optString("prompt", "").trim().isEmpty() || request.optInt("timeout", 0) <= 0) {
            return reply(400, new JSONObject().put("error", "bad request"));
        }
        jobMade = true; jobKey = key; jobPolls = 0; jobCancelled = false;
        return reply(201, new JSONObject().put("id", JOB_ID));
    }

    private PhoneLink.Reply jobState() throws JSONException {
        if ("lost".equals(job)) return reply(404, new JSONObject().put("error", "unknown job"));
        jobPolls++;
        int running = jobPolls - JOB_QUEUED_POLLS;
        String state;
        if (jobCancelled) state = "cancelled";
        else if (running <= 0) state = "queued";
        else if ("cancel".equals(job) || running <= JOB_RUNNING_POLLS) state = "running";
        else state = "fail".equals(job) ? "failed" : "exited";
        if (connection.state != PhoneLink.State.RECONNECTING && (state.equals("running") && away.contains("dropjob") || state.equals("queued") && away.contains("dropqueued"))) { // this answer is the last one: the connection is lost 40 seconds ago (the running-task warning, D82)
            connection = new PhoneLink.Connection(PhoneLink.State.RECONNECTING, System.currentTimeMillis() - 40_000L, 3);
            PhoneLink.Listener current = observer;
            if (current != null) current.onConnection(connection);
        }
        double now = System.currentTimeMillis() / 1000.0;
        StringBuilder log = new StringBuilder();
        if (!state.equals("queued") && !state.equals("failed")) {
            int lines = state.equals("exited") ? JOB_LOG.length : Math.min(3, 1 + Math.max(0, running - 1) / 2);
            for (int i = 0; i < lines; i++) log.append(JOB_LOG[i]);
        }
        JSONObject out = new JSONObject().put("id", JOB_ID).put("harness", "codex").put("state", state).put("timeout", 1800)
            .put("created", now - jobPolls).put("log_tail", log.toString());
        if (!state.equals("queued")) out.put("started", now - jobPolls + JOB_QUEUED_POLLS);
        if (state.equals("exited")) out.put("exit", 0).put("timed_out", false).put("seconds", (double) JOB_RUNNING_POLLS);
        if (state.equals("failed")) out.put("seconds", 0.0).put("error", "the harness could not be started");
        return reply(200, out);
    }

    /** The 409 of a taken gate, as LoginFlows.busy writes it: who holds it, with the id of a sign-in the phone can cancel (a task has none). */
    private PhoneLink.Reply busyReply() throws JSONException {
        boolean taken = staleOpen || statusOpen || loginOpen;
        JSONObject body = new JSONObject().put("error", "busy").put("busy", taken ? "login" : "job");
        if (taken) body.put("login", staleOpen ? STALE_ID : statusOpen ? STATUS_ID : ID).put("harness", staleOpen ? "pi" : statusOpen ? statusHarness : harness);
        return reply(409, body);
    }

    /** POST /v1/logins with action status: nothing is signed in or out; the answer is the account state. */
    private PhoneLink.Reply startStatus(JSONObject request) throws JSONException {
        if ("busy".equals(login) || staleOpen || statusOpen || loginOpen) return busyReply();
        if (request.optString("harness", "").equals("agy")) return reply(400, new JSONObject().put("error", "this harness has no status command"));
        statusHarness = request.optString("harness", "codex");
        statusProvider = request.isNull("provider") ? null : request.optString("provider", null);
        statusPolls = 0;
        statusOpen = true;
        return reply(201, new JSONObject().put("id", STATUS_ID));
    }

    private PhoneLink.Reply statusPoll() throws JSONException {
        if ("lost".equals(login)) { statusOpen = false; return reply(404, new JSONObject().put("error", "unknown sign-in")); }
        statusPolls++;
        boolean over = statusPolls >= 3;
        if (over) { statusOpen = false; checked.add(statusHarness); if (statusHarness.equals("pi")) checkedPiProvider = statusProvider; }
        double now = System.currentTimeMillis() / 1000.0;
        return reply(200, new JSONObject().put("id", STATUS_ID).put("harness", statusHarness).put("provider", statusProvider == null ? JSONObject.NULL : statusProvider)
            .put("action", "status").put("state", over ? "done" : "starting").put("mode", "device_code").put("link", JSONObject.NULL).put("links", new JSONArray())
            .put("code", JSONObject.NULL).put("needs_input", false).put("message", over ? statusSentence() : "").put("started", now - statusPolls).put("expires", now + 120));
    }

    /** The finished check's own sentence, as LoginFlows.finishStatus writes it: from the account state the script now reports for that agent. */
    private String statusSentence() throws JSONException {
        JSONArray list = accounts().getJSONArray("accounts");
        for (int i = 0; i < list.length(); i++) {
            JSONObject entry = list.getJSONObject(i);
            if (entry.getString("harness").equals(statusHarness)) return "signed_in".equals(entry.getString("state")) ? LoginFlows.SIGNED_IN : LoginFlows.SIGNED_OUT;
        }
        return LoginFlows.SIGNED_OUT;
    }

    private PhoneLink.Reply start(JSONObject request) throws JSONException {
        if ("status".equals(request.optString("action", "login"))) return startStatus(request);
        if ("busy".equals(login) || staleOpen || statusOpen || loginOpen) return busyReply();
        harness = request.optString("harness", "codex");
        provider = request.isNull("provider") ? null : request.optString("provider", null);
        polls = 0; pastedAt = 0; cancelled = false; input = false; signedInNow = false; startedMillis = System.currentTimeMillis();
        loginOpen = true;
        return reply(201, new JSONObject().put("id", ID));
    }

    /** A device code and an open link end without a paste. */
    private boolean selfEnding() { return mode().equals("device_code") || mode().equals("open_link"); }

    private String mode() {
        if (harness.equals("codex")) return "device_code";
        if (harness.equals("vibe")) return "open_link";
        return harness.equals("omp") || harness.equals("pi") ? "paste_url" : "paste_code"; // Pi (ChatGPT) asks for the address the browser ends on, as Oh My Pi does (R2-20)
    }

    private PhoneLink.Reply poll() throws JSONException {
        if ("lost".equals(login)) { loginOpen = false; return reply(404, new JSONObject().put("error", "unknown sign-in")); }
        polls++;
        String state;
        String message = "";
        if (cancelled) { state = "cancelled"; }
        else if (polls == 1) { state = "starting"; }
        else if ("slow_start".equals(login)) {
            boolean late = System.currentTimeMillis() - startedMillis > SLOW_START_MILLIS;
            state = late ? "failed" : "starting";
            if (late) message = LoginFlows.START_FAILED;
        }
        else if (input) { state = polls > pastedAt + 2 ? "done" : "finishing"; }
        else if (polls > WAIT_POLLS && System.currentTimeMillis() - startedMillis >= WAIT_MILLIS && !"ok".equals(login) && !"stale".equals(login)) {
            switch (login) {
                case "timeout": state = "timed_out"; break;
                case "failure": state = "failed"; message = "Sign-in did not finish. Try again."; break;
                case "expired": state = "failed"; message = "The code expired. Start again."; break;
                default: state = selfEnding() ? "done" : "waiting"; break; // login=done: a device code or an open link ends by itself; a paste waits for the paste
            }
        } else { state = "waiting"; }
        if ("done".equals(state)) signedInNow = true;
        boolean live = state.equals("starting") || state.equals("waiting") || state.equals("finishing");
        if (!live) loginOpen = false;
        boolean waiting = state.equals("waiting");
        double started = startedMillis / 1000.0;
        JSONObject out = new JSONObject().put("id", ID).put("harness", harness).put("provider", provider == null ? JSONObject.NULL : provider)
            .put("action", "login").put("state", state).put("mode", mode());
        boolean linked = live && polls > 1 && !state.equals("starting");
        out.put("link", linked ? "https://example.invalid/sign-in" : JSONObject.NULL);
        out.put("links", linked ? new JSONArray().put("https://example.invalid/sign-in") : new JSONArray());
        out.put("code", waiting && mode().equals("device_code") ? "ABCD-EFGH" : JSONObject.NULL);
        out.put("needs_input", waiting && !selfEnding());
        out.put("message", message);
        out.put("started", started).put("expires", started + Wire.LOGIN_SECONDS);
        return reply(200, out);
    }

    private PhoneLink.Reply paste(JSONObject request) throws JSONException {
        if (input || polls < 2 || selfEnding()) return reply(409, new JSONObject().put("error", "not waiting for input"));
        String text = request.optString("text", "");
        if (text.isEmpty() || text.length() > (mode().equals("paste_url") ? Wire.ADDRESS_LIMIT : Wire.INPUT_LIMIT)) return reply(400, new JSONObject().put("error", "bad text"));
        input = true;
        pastedAt = polls; // "finishing" then lasts two polls whatever the timing
        return reply(200, new JSONObject().put("id", ID).put("state", "finishing"));
    }
}
