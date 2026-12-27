package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * The sign-in API of docs/PHONE_CLIENT.md section 5 (GET /v1/accounts, POST /v1/logins and the routes under it), behind
 * JobServer.Logins. Plain Java, no Android classes: the app runs it over SessionRunner (JobSessions), the workstation
 * test over a scripted fake harness (tests/StubLogins.java); both through the small Launcher and Session interfaces below.
 *
 * One sign-in is one record in memory (it is gone after a restart, so the phone gets 404 and starts again) and one driver
 * thread. The driver watches the session and moves the state:
 *
 *     starting -> waiting -> finishing -> done | failed | cancelled | timed_out
 *
 * starting   the session exists; no link or code yet.
 * waiting    a link or a device code is ready for the user. needs_input is true for paste_code and paste_url.
 * finishing  the pasted text was passed on, or the harness ended with exit 0 and the status check that confirms a login runs.
 * done       a login: the harness exited 0 and the status check says signed in (a harness with no status command: the
 *            exit alone, and its account stays "unknown"). A status: the check ran.
 *
 * What a reply may hold (section 5.1, 5.4): link and code come from the harness, after a filter; every other word is a
 * sentence written here. The harness's own text (its screen, its errors) is never read into a reply, and the text the
 * user pastes is never stored in this class beyond the call that hands it to the session: not in a reply, a message, an
 * error or a log line. After the paste the link and code stop updating, so an echo of the paste cannot come back as a
 * "link" or a "code". The sign-in state of an account comes from the status check's exit code, never from its text.
 *
 * The accounts cache (GET /v1/accounts) is the one thing that survives a restart: when LoginFlows is given a file, the
 * harness, provider, state and checked time of each account are saved there after every change (written whole, then
 * renamed) and read back by the constructor. Nothing else is saved: no link, code, pasted text or harness output. A file
 * that is missing, unreadable or damaged leaves the accounts unknown. A real job that ends well also marks its harness
 * signed in (jobSucceeded), which is the only way an account of a harness with no status command leaves "unknown".
 */
final class LoginFlows implements JobServer.Logins {
    /** The status check that confirms a login, and a status the user asked for. */
    static final int STATUS_SECONDS = 120;
    /** How long a login may stay in "starting" (no link, no code yet) before it fails with {@link #START_FAILED}. Antigravity stuck on a menu for 40 s and more (R2-18). */
    static final int START_SECONDS = 90;
    private static final int MAX_LINKS = 8, MAX_LINK = 2048, KEEP_LOGINS = 32, MAX_FILE = 65536;
    private static final long BUSY_WAIT_MILLIS = 30_000, CANCEL_WAIT_MILLIS = 5_000, POLL_MILLIS = 200;
    /** The only host an Antigravity sign-in link may have. */
    static final String AGY_LINK = "https://accounts.google.com/";
    private static final Pattern LINK = Pattern.compile("https://[^\\s\\x00-\\x1f\\x7f]{1,2040}");
    private static final Pattern CODE = Pattern.compile("[A-Z0-9]{4}-[A-Z0-9]{4,5}");
    private static final Pattern PROVIDER = Pattern.compile("[a-z0-9-]{1,64}");
    private static final Pattern ID = Pattern.compile("[0-9a-f]{16}");

    // The sentences. Every message and error text of the API is one of these (plus the harness's display name).
    static final String FAILED = "Sign-in did not finish. Try again.";
    static final String EXPIRED = "The code expired. Start again.";
    static final String STORE = "The spare phone or tablet could not open its sign-in store, so nothing was changed.";
    static final String UNCHECKED = "The sign-in finished, but the spare phone or tablet could not check it. Check again from the account list.";
    static final String CANCELLED = "Sign-in cancelled.";
    static final String TIMED_OUT = "The time ran out. Start again.";
    /** A login that showed no link and no code within {@link #START_SECONDS}: stopped here, not left for the whole time limit (issue #118, R2-18). */
    static final String START_FAILED = "The sign-in did not start in time, so it was stopped. Start again.";
    static final String SIGNED_IN = "Signed in.";
    static final String SIGNED_OUT = "Not signed in.";
    static final String NO_STATUS = "Signed in. This app cannot check this sign-in yet, so its state shows as unknown until a task has run.";
    static final String CHECKING = "Checking that the sign-in worked.";
    /** POST /v1/accounts/&lt;agent&gt;/logout: the sign-out could not be finished or proven; the account is then "unknown", never "signed_in" again. */
    static final String LOGOUT_FAILED = "Could not finish signing out.";
    /** The time a sign-out session may take (one process, or one file delete, and the vault's seal). */
    /** The only provider the phone signs Pi in with (R2-11), and so the only entry its sign-out removes (SignOutFiles.PI_PROVIDER says the same). */
    static final String PI_SIGN_OUT_PROVIDER = "openai";
    static final int LOGOUT_SECONDS = 60; // with the 45 s a task may take to stop, inside the 180 s every layer allows the route (JobServer.LONG_OPERATION_SECONDS)

    /** One row of the per-harness table of section 5.2. */
    static final class Flow {
        final String harness, name, mode;
        /** The harness has a status command (agy has none), so a login can be confirmed. */
        final boolean hasStatus;
        /** A login needs a provider id (pi and omp). */
        final boolean needsProvider;
        /**
         * What ends a pasted line for this harness. The default is a newline: Claude Code's `auth login`, Pi's and Oh My Pi's login scripts read a
         * line (their paste worked on the tablet on 26 October and 11 November 2026). Antigravity's sign-in is a TUI that puts its terminal in raw
         * mode, where Enter is a carriage return and a newline is only Ctrl-J: the code stood in its box unsent (issue #118, R3-01).
         */
        final String submit;

        Flow(String harness, String name, String mode, boolean hasStatus, boolean needsProvider) { this(harness, name, mode, hasStatus, needsProvider, "\n"); }

        Flow(String harness, String name, String mode, boolean hasStatus, boolean needsProvider, String submit) {
            this.harness = harness; this.name = name; this.mode = mode; this.hasStatus = hasStatus; this.needsProvider = needsProvider; this.submit = submit;
        }

        /** Nothing is pasted back: a device code shows a code, an open link only a link (Mistral Vibe); the harness ends by itself. */
        boolean pastes() { return !"device_code".equals(mode) && !"open_link".equals(mode); }
    }

    /**
     * Codex shows a code; Claude Code and Antigravity want a pasted code; Pi (ChatGPT) and Oh My Pi want the address the browser
     * ends on (Pi 1.4.0 listens on 127.0.0.1:1455 on the device and also asks for that final address; issue #118, R2-20); Mistral Vibe shows a link only (open_link): the user signs in to Mistral on any device and the host's wait ends by itself.
     */
    static final Flow[] TABLE = offered(

        new Flow("codex", "Codex", "device_code", true, false),
        new Flow("claude", "Claude Code", "paste_code", true, false),
        new Flow("agy", "Antigravity", "paste_code", false, false, "\r"),
        new Flow("pi", "Pi", "paste_url", true, true),
        new Flow("omp", "Oh My Pi", "paste_url", true, true),
        new Flow("vibe", "Mistral Vibe", "open_link", true, false));

    /** The rows without the paused harnesses (HarnessModules.PAUSED). */
    private static Flow[] offered(Flow... all) {
        List<Flow> out = new ArrayList<>();
        for (Flow flow : all) if (!HarnessModules.paused(flow.harness)) out.add(flow);
        return out.toArray(new Flow[0]);
    }

    /** A running sign-in session as this class sees it; the implementations never throw from these methods. */
    interface Session {
        /** Every https link the harness has printed so far, unfiltered (SessionRunner's status.json "links"). */
        List<String> links();
        /** Every device code it has printed (status.json "device_codes"). */
        List<String> codes();
        /** True once the session is over and its process tree is gone: the device is free again. */
        boolean ended();
        /** The harness's exit code, or null when there was none. */
        Integer exit();
        boolean timedOut();
        /** The session was cancelled. */
        boolean cancelled();
        /** The session could not run (a vault error, a setup error): nothing was changed. */
        boolean storeFailed();
        /** Asks the session to stop everything; must not block. */
        void cancel();
        /** Appends exactly these characters to the session's input, which the session forwards to the harness's stdin (the caller adds the flow's submit key). */
        void send(String text) throws IOException;
        /** The harness signed in and the session ended it on purpose (Antigravity stays open after its sign-in): a non-zero exit then still counts as signed in. */
        boolean signedIn();
        /** A sign-out session only: a sign-in was there before it was removed (false: nothing was there). */
        boolean removed();
        /** A sign-out session only: the removal began (something may have changed), so a failure must never restore the old state. */
        boolean started();
        /** A sign-out session only: the sign-in is not proven absent (on disk, in the newest sealed copy), a process survived, or the removal failed after it started. */
        boolean leftover();
    }

    /** The device is busy with something that is not a sign-in of this class (a job, a lab session). */
    static final class Busy extends Exception {
        Busy() { super("busy", null, false, false); }
    }

    interface Launcher {
        /**
         * Starts a sign-in session (action login or status) under the app's one-session gate, or throws Busy while the
         * gate is taken. An IOException means the session could not be made; its text is never shown to the user.
         */
        Session launch(String harness, String provider, String action, int timeoutSeconds) throws IOException, Busy;

        /** Null when the agent is on this device. Otherwise the sentence that says it was not downloaded (the Google Play build only). */
        default String missing(String harness) { return null; }

        /** Tasks of this agent that run or wait for an answer or for the device (a conversation turn that is starting, running, waiting or queued). */
        int tasks(String harness);

        /**
         * Stops those tasks of this agent the way the phone's Stop does (the running turn and everything queued behind it is cancelled cleanly)
         * and waits until they are gone. Never touches another agent's tasks. True when none is left.
         */
        boolean stopTasks(String harness);
    }

    private static final class Account {
        String provider, state = "unknown";
        Double checked;
    }

    private final class Login {
        final String id, provider, action;
        final Flow flow;
        final double started, expires;
        /** note: a sentence written here that replaces the state's default message (a result, a failure). */
        String state = "starting", note;
        List<String> links = Collections.emptyList();
        String code;
        /** The pasted text was passed on: link and code stop updating. */
        boolean frozen, cancelRequested, over;
        Session session;

        Login(String id, Flow flow, String provider, String action, double started, int seconds) {
            this.id = id; this.flow = flow; this.provider = provider; this.action = action;
            this.started = started; this.expires = started + seconds;
        }
    }

    private final Launcher launcher;
    private final int loginSeconds, startSeconds;
    private final SecureRandom random = new SecureRandom();
    private final Map<String, Login> logins = new LinkedHashMap<>();
    private final Map<String, Account> accounts = new HashMap<>();
    /** Serialises start(): the launcher may wait for the device, and other calls must not wait behind it. */
    private final Object startGate = new Object();
    private Login current;
    /** A sign-out is under way (its tasks are being stopped or its session runs): another one is refused at once. */
    private boolean signingOut;
    /** The agent being signed out now, and when each agent's last sign-out began (System.currentTimeMillis). */
    private String signingOutHarness;
    private final Map<String, Long> signOutStarted = new HashMap<>();

    private final File file;

    /** file: where the accounts cache is saved and read back; null keeps it in memory only. */
    LoginFlows(Launcher launcher, int loginSeconds, File file) { this(launcher, loginSeconds, START_SECONDS, file); }

    /** startSeconds: how long a login may show neither link nor code (the workstation test shortens it). */
    LoginFlows(Launcher launcher, int loginSeconds, int startSeconds, File file) {
        this.launcher = launcher; this.loginSeconds = loginSeconds; this.startSeconds = startSeconds; this.file = file;
        for (Flow flow : TABLE) accounts.put(flow.harness, new Account());
        load();
    }

    // --- the routes ---------------------------------------------------------------------------------------------

    /** GET /v1/accounts: the cache only; nothing is started. */
    @Override public Object accounts() {
        List<Object> list = new ArrayList<>();
        synchronized (this) {
            for (Flow flow : TABLE) {
                Account account = accounts.get(flow.harness);
                Map<String, Object> entry = new LinkedHashMap<>();
                entry.put("harness", flow.harness); entry.put("provider", account.provider);
                entry.put("state", account.state); entry.put("checked", account.checked);
                if (launcher.missing(flow.harness) != null) entry.put("installed", Boolean.FALSE); // absent: it is there (docs/JOB_API.md)
                list.add(entry);
            }
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("accounts", list);
        return out;
    }

    /** POST /v1/logins {"harness", "provider", "action"}. */
    @Override public Object start(Map<?, ?> request, int[] status) {
        Object harness = request.get("harness"), provider = request.get("provider"), action = request.get("action");
        Flow flow = null;
        if (harness instanceof String) for (Flow row : TABLE) if (row.harness.equals(harness)) flow = row;
        if (flow == null) return error(harness instanceof String && HarnessModules.paused((String) harness) ? HarnessModules.pausedMessage((String) harness) : "unknown harness");
        String missing = launcher.missing(flow.harness);
        if (missing != null) return error(missing);
        if (action == null) action = "login";
        if (!"login".equals(action) && !"status".equals(action)) return error("action must be login or status");
        if (provider != null && !(provider instanceof String && PROVIDER.matcher((String) provider).matches()))
            return error("provider must be a short id of letters, digits and dashes, or null");
        if ("pi".equals(harness) && "anthropic".equals(provider)) flow = new Flow("pi", "Pi", "paste_code", true, true);
        boolean login = "login".equals(action);
        if (login && flow.needsProvider && provider == null) return error("this harness needs a provider");
        if (!login && !flow.hasStatus) return error("this harness has no status command");
        String chosen = flow.needsProvider ? (String) provider : null; // the other harnesses take none
        int seconds = login ? loginSeconds : STATUS_SECONDS;
        synchronized (startGate) {
            synchronized (this) {
                prune();
                if (current != null && holding(current)) return busy("login", current.id, current.flow.harness, status);
            }
            Session session;
            try {
                session = launcher.launch(flow.harness, chosen, (String) action, seconds);
            } catch (Busy busy) {
                return busy("job", null, null, status);
            } catch (IOException | RuntimeException failed) {
                status[0] = 503;
                return error("this device could not start the sign-in");
            }
            String id;
            Login created;
            synchronized (this) {
                do id = hex(8); while (logins.containsKey(id));
                created = new Login(id, flow, chosen, (String) action, now(), seconds);
                created.session = session;
                logins.put(id, created);
                current = created;
            }
            final Login driven = created;
            Thread thread = new Thread(new Runnable() { @Override public void run() { drive(driven); } }, "login-" + id);
            thread.setDaemon(true);
            thread.start();
            status[0] = 201;
            Map<String, Object> reply = new LinkedHashMap<>();
            reply.put("id", id);
            return reply;
        }
    }

    /** GET /v1/logins/<id>. */
    @Override public Object get(String id, int[] status) {
        Login login = find(id);
        if (login == null) return missing(status);
        return json(login);
    }

    /**
     * POST /v1/logins/<id>/input {"text"}: one pasted code or address, only while waiting and only for the paste modes.
     * No reply or error holds the text; the text goes to the session's input and nowhere else.
     */
    @Override public Object input(String id, Map<?, ?> request, int[] status) {
        Login login = find(id);
        if (login == null) return missing(status);
        Object given = request.get("text");
        synchronized (login) {
            if (!"waiting".equals(login.state) || !login.flow.pastes() || login.session.ended()) {
                status[0] = 409;
                Map<String, Object> reply = error("this sign-in is not waiting for a code");
                reply.put("state", login.state);
                return reply;
            }
            if (!(given instanceof String)) return error("text must be a string");
            String text = ((String) given).trim();
            String refused = null;
            int limit = "paste_url".equals(login.flow.mode) ? Wire.ADDRESS_LIMIT : Wire.INPUT_LIMIT; // an address has only a safety limit (owner, 12 November 2026)
            if (text.isEmpty()) refused = "text must not be empty";
            else if (text.length() > limit) refused = "text is too long (limit " + limit + " characters)";
            else for (int i = 0; i < text.length() && refused == null; i++) {
                char c = text.charAt(i);
                if (c < 0x20 || c == 0x7f) refused = "text must be one line without control characters";
            }
            // The review's debug log (owner, 12 November 2026, item 3): what was pasted, by shape only, also when it is refused.
            PasteShape.log("host", refused == null ? "accepted" : "refused", text);
            if (refused != null) return error(refused);
            login.frozen = true; // freeze extraction before writing so an echo cannot leak via links or code (review F2)
            try {
                login.session.send(text + login.flow.submit);
            } catch (IOException failed) { // the text is not in the exception's reach of any reply
                status[0] = 503;
                return error("this device could not pass the text on");
            }
            login.state = "finishing";
            Map<String, Object> reply = new LinkedHashMap<>();
            reply.put("id", login.id); reply.put("state", login.state);
            return reply;
        }
    }

    /** POST /v1/logins/<id>/cancel: a running sign-in becomes cancelled at once; a finished one keeps its final state. */
    @Override public Object cancel(String id, int[] status) {
        Login login = find(id);
        if (login == null) return missing(status);
        Session session;
        synchronized (login) {
            if (!isFinal(login.state)) {
                login.cancelRequested = true;
                login.state = "cancelled";
                login.note = null;
            }
            session = login.session;
            if (!login.cancelRequested) return cancelReply(login);
        }
        session.cancel();
        // The device is free for the next sign-in only when the processes are gone; the session needs a moment for that.
        long until = System.currentTimeMillis() + CANCEL_WAIT_MILLIS;
        synchronized (login) {
            while (!login.over && System.currentTimeMillis() < until) {
                try { login.wait(100); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
            }
            return cancelReply(login);
        }
    }

    /**
     * The cancel's answer: the state, and {@code stopped}, whether the sign-in's processes are gone, so the device is free for the next one. A
     * cancel answers after at most CANCEL_WAIT_MILLIS whether or not they are; a phone that is about to start another sign-in asks again until
     * {@code stopped} is true (PR #126's review round, P2: "Stopped. Starting…" was said while the old sign-in still held the device).
     * Caller holds the login's lock.
     */
    private Object cancelReply(Login login) {
        @SuppressWarnings("unchecked") Map<String, Object> reply = (Map<String, Object>) stateReply(login);
        reply.put("stopped", login.over);
        return reply;
    }

    /**
     * POST /v1/accounts/&lt;agent&gt;/logout {"confirm": "&lt;agent&gt;", "stop_tasks": true|false}. Removes this agent's sign-in from this device (not at the
     * provider) and proves it, in the fail-safe order of docs/PHONE_CLIENT.md section 5.5: the cache says signed_out first, then the session removes the
     * sign-in (one SessionRunner session with action signout, so the vault, when on, opens this agent's sign-in first and seals the result after), then
     * the session proves the sign-in absent on disk and in the newest sealed copy, with no process left (a status command's "not signed in" is no proof: a crash says it too). A repeat is harmless (200, removed false).
     * Tasks of this agent: refused with 409 busy=tasks unless stop_tasks is true, which stops them (Stop's way) first. Any other holder of the device: 409.
     */
    @Override public Object logout(String harness, Map<?, ?> request, int[] status) {
        Flow flow = null;
        for (Flow row : TABLE) if (row.harness.equals(harness)) flow = row;
        if (flow == null) return error(HarnessModules.paused(harness) ? HarnessModules.pausedMessage(harness) : "unknown harness");
        if (!harness.equals(request.get("confirm"))) return error("confirm must be the name of the agent in the path");
        Object stop = request.get("stop_tasks");
        if (stop != null && !(stop instanceof Boolean)) return error("stop_tasks must be true or false");
        synchronized (this) {
            if (signingOut) return busy("job", null, null, status);
            signingOut = true;
            signingOutHarness = harness;
        }
        try {
            return signOut(flow, Boolean.TRUE.equals(stop), status);
        } finally {
            synchronized (this) { signingOut = false; signingOutHarness = null; }
        }
    }

    private Object signOut(Flow flow, boolean stop, int[] status) {
        synchronized (this) {
            prune();
            if (current != null && holding(current)) return busy("login", current.id, current.flow.harness, status);
        }
        int tasks = launcher.tasks(flow.harness);
        if (tasks > 0 && (!stop || !launcher.stopTasks(flow.harness))) {
            status[0] = 409;
            Map<String, Object> reply = error(flow.name + " has a task running. Signing out stops it.");
            reply.put("busy", "tasks"); reply.put("tasks", Integer.valueOf(Math.max(tasks, launcher.tasks(flow.harness))));
            return reply;
        }
        String provider = flow.needsProvider ? PI_SIGN_OUT_PROVIDER : null; // the phone signs Pi in with ChatGPT only (R2-11): its sign-out removes that entry and no other
        String before, beforeProvider;
        Double beforeChecked;
        boolean ownRow;
        Session session;
        synchronized (startGate) {
            synchronized (this) {
                if (current != null && holding(current)) return busy("login", current.id, current.flow.harness, status);
                Account account = accounts.get(flow.harness);
                before = account.state; beforeProvider = account.provider; beforeChecked = account.checked;
                // Pi's row may belong to another provider (an Anthropic sign-in through the API): the openai sign-out then leaves that row alone.
                ownRow = provider == null || account.provider == null || provider.equals(account.provider);
                // Cache first, durably, before anything can be removed: if the device dies halfway the phone says "Not signed in", the safe side.
                if (ownRow) { account.state = "signed_out"; account.checked = Double.valueOf(now()); }
                if (ownRow && !save()) {
                    account.state = before; account.checked = beforeChecked;
                    status[0] = 503;
                    return error(STORE);
                }
            }
            try {
                session = launcher.launch(flow.harness, provider, "signout", LOGOUT_SECONDS);
                synchronized (this) { signOutStarted.put(flow.harness, Long.valueOf(System.currentTimeMillis())); } // only once the device is ours
            } catch (Busy busy) {
                if (ownRow) restoreAccount(flow, before, beforeProvider, beforeChecked);
                return busy("job", null, null, status);
            } catch (IOException | RuntimeException failed) {
                if (ownRow) restoreAccount(flow, before, beforeProvider, beforeChecked);
                status[0] = 503;
                return error("this device could not start the sign-out");
            }
        }
        long until = System.currentTimeMillis() + LOGOUT_SECONDS * 1000L;
        boolean late = false;
        while (!session.ended()) {
            if (!late && System.currentTimeMillis() > until) { late = true; session.cancel(); }
            if (System.currentTimeMillis() > until + 25_000) break; // the session cannot be ended: nothing more to wait for
            try { Thread.sleep(POLL_MILLIS); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
        }
        if (session.ended() && session.storeFailed() && !session.started() && !session.leftover()) { // failed before anything was removed (the vault could not open): as it was
            if (ownRow) restoreAccount(flow, before, beforeProvider, beforeChecked);
            status[0] = 503;
            return error(STORE);
        }
        Integer exit = session.exit();
        // The proof is the session's own: the sign-in absent on disk and in the newest sealed copy, no process left (SessionRunner.checkSignOut).
        boolean removed = session.ended() && !session.cancelled() && !session.timedOut() && !session.storeFailed() && exit != null && exit == 0 && !session.leftover();
        if (!removed) {
            if (ownRow) setAccount(flow, "unknown", Double.valueOf(now())); // never back to signed_in: the sign-in may be half gone
            status[0] = 500;
            return error(LOGOUT_FAILED);
        }
        // Again after the removal: a job of this agent that ended just before the session took the device may have marked it signed in meanwhile.
        Double checkedNow = Double.valueOf(now());
        synchronized (this) { // the row decides again now: a Pi job that ended meanwhile may have made it the openai row
            Account account = accounts.get(flow.harness);
            if (provider == null || account.provider == null || provider.equals(account.provider)) { account.state = "signed_out"; account.checked = checkedNow; save(); }
        }
        Map<String, Object> reply = new LinkedHashMap<>();
        synchronized (this) {
            Account account = accounts.get(flow.harness);
            reply.put("harness", flow.harness); reply.put("provider", provider != null ? provider : account.provider); reply.put("state", "signed_out");
            reply.put("checked", checkedNow); reply.put("removed", Boolean.valueOf(session.removed()));
        }
        return reply;
    }

    private void setAccount(Flow flow, String state, Double checked) {
        synchronized (this) {
            Account account = accounts.get(flow.harness);
            account.state = state; account.checked = checked;
            save();
        }
    }

    private void restoreAccount(Flow flow, String state, String provider, Double checked) {
        synchronized (this) {
            Account account = accounts.get(flow.harness);
            account.state = state; account.provider = provider; account.checked = checked;
            save();
        }
    }

    // --- the driver ---------------------------------------------------------------------------------------------

    /** Runs on the login's own thread until the sign-in (and, for a login, its status check) is over. */
    private void drive(Login login) {
        try {
            Session first;
            synchronized (login) { first = login.session; }
            watch(login, first, true);
            synchronized (login) { login.frozen = true; }
            if (!settle(login, first, false)) return;
            if ("status".equals(login.action)) {
                boolean signedIn = first.exit() != null && first.exit() == 0;
                finishStatus(login, signedIn, signedIn ? SIGNED_IN : SIGNED_OUT);
                return;
            }
            if (!login.flow.hasStatus) { // agy: nothing to ask; the account stays unknown but checked is recorded
                synchronized (login) { if (!isFinal(login.state)) { login.state = "done"; login.note = NO_STATUS; } }
                remember(login, "unknown", System.currentTimeMillis() / 1000.0);
                return;
            }
            synchronized (login) { if (isFinal(login.state)) return; login.state = "finishing"; login.note = CHECKING; }
            Session check = launchCheck(login);
            if (check == null) return; // cancelled, or the device stayed busy
            watch(login, check, false);
            if (!settle(login, check, true)) return;
            if (check.exit() != null && check.exit() == 0) finishStatus(login, true, SIGNED_IN);
            else fail(login, FAILED, "signed_out");
        } catch (Throwable error) {
            fail(login, FAILED, null);
        } finally {
            synchronized (this) { if (current == login) current = null; }
            synchronized (login) { login.over = true; login.notifyAll(); }
        }
    }

    /**
     * Polls the session until it has ended, moving starting to waiting once a link or code shows (only while the paste
     * has not happened). The last look after the end still counts.
     */
    private void watch(Login login, Session session, boolean observe) {
        while (true) {
            boolean ended = session.ended();
            if (observe) look(login, session);
            if (ended) return;
            try { Thread.sleep(POLL_MILLIS); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); return; }
        }
    }

    private void look(Login login, Session session) {
        List<String> links = filterLinks(session.links(), login.flow.harness);
        String code = firstCode(session.codes());
        boolean late;
        synchronized (login) {
            if (login.frozen || login.cancelRequested) return;
            login.links = links;
            login.code = code;
            if ("starting".equals(login.state) && (!links.isEmpty() || code != null)) login.state = "waiting";
            late = "starting".equals(login.state) && "login".equals(login.action) && now() - login.started > startSeconds;
        }
        if (late) { // nothing to show the user: end it now and free the device (the session is stopped; the driver then sees the final state)
            fail(login, START_FAILED, null);
            session.cancel();
        }
    }

    /**
     * After a session has ended: records cancel, timeout, a failed setup or a bad exit, and returns false when the sign-in
     * is now final. True when the caller decides: the exit was 0, or the session was a status command (check: the one
     * after a login), whose exit code is its answer.
     */
    private boolean settle(Login login, Session session, boolean check) {
        synchronized (login) {
            if (isFinal(login.state)) return false; // cancelled by the user: nothing else may change it
            if (session.cancelled()) { login.state = "cancelled"; login.note = null; return false; }
            if (session.timedOut()) { login.state = "timed_out"; login.note = null; return false; }
        }
        if (session.storeFailed()) { fail(login, STORE, null); return false; }
        Integer exit = session.exit();
        if (session.signedIn() || (exit != null && exit == 0)) return true; // signedIn: the session ended agy on purpose after its sign-in, so its exit code is not the answer
        if (check || "status".equals(login.action)) return true; // a status command that exits non-zero says "not signed in"
        boolean expired = false;
        synchronized (login) { expired = "device_code".equals(login.flow.mode) && login.code != null; }
        fail(login, expired ? EXPIRED : FAILED, null);
        return false;
    }

    /** The status check after a login. A busy device (a job took the gate between the two sessions) is retried for a while. */
    private Session launchCheck(Login login) {
        long until = System.currentTimeMillis() + BUSY_WAIT_MILLIS;
        while (true) {
            synchronized (login) { if (login.cancelRequested) return null; }
            try {
                Session check = launcher.launch(login.flow.harness, login.provider, "status", STATUS_SECONDS);
                synchronized (login) {
                    login.session = check;
                    if (login.cancelRequested) check.cancel();
                }
                return check;
            } catch (Busy busy) {
                if (System.currentTimeMillis() > until) { fail(login, UNCHECKED, null); return null; }
                try { Thread.sleep(POLL_MILLIS); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); fail(login, FAILED, null); return null; }
            } catch (IOException | RuntimeException failed) {
                fail(login, UNCHECKED, null);
                return null;
            }
        }
    }

    private void finishStatus(Login login, boolean signedIn, String message) {
        synchronized (login) {
            if (isFinal(login.state)) return;
            login.state = "done"; login.note = message;
        }
        remember(login, signedIn ? "signed_in" : "signed_out", Double.valueOf(now()));
    }

    /** A failed sign-in; accountState (when not null) is what the failing status check said about the account. */
    private void fail(Login login, String sentence, String accountState) {
        synchronized (login) {
            if (isFinal(login.state)) return;
            login.state = "failed"; login.note = sentence;
        }
        if (accountState != null) remember(login, accountState, Double.valueOf(now()));
    }

    private void remember(Login login, String state, Double checked) {
        synchronized (this) {
            Account account = accounts.get(login.flow.harness);
            account.state = state; account.checked = checked;
            if (login.provider != null) account.provider = login.provider;
            save();
        }
    }

    /**
     * A real job of this harness ended exited, exit 0, not timed out: the harness could use its sign-in, so the account is
     * signed in as of now. PROVIDER is the one the job ran with (null for a harness without providers): a null keeps the
     * stored provider; a different one replaces it, because the job proves that provider and never another. A name that
     * is not in TABLE (test-shell) changes nothing; the caller does not call this for any other outcome.
     */
    void jobSucceeded(String harness, String provider) { jobSucceeded(harness, provider, Long.MAX_VALUE); }

    /**
     * As above for a job that started at startedMillis: a job that started before this agent's last sign-out began cannot mark it signed in
     * (its success callback may come after the sign-out's final write, PR #163 review). Without a start time (an ACP turn) it is refused while a
     * sign-out of that agent runs: the sign-out stopped that agent's turns first.
     */
    void jobSucceeded(String harness, String provider, long startedMillis) {
        synchronized (this) {
            Long since = signOutStarted.get(harness);
            if (since != null && (startedMillis == Long.MAX_VALUE ? signingOutHarness != null && signingOutHarness.equals(harness) : startedMillis < since)) return;
            Account account = accounts.get(harness);
            if (account == null) return;
            if (provider != null) account.provider = provider;
            account.state = "signed_in"; account.checked = Double.valueOf(now());
            save();
        }
    }

    /** The cache from the file: an entry with an unknown harness, state or provider, or a bad time, is skipped (that account stays unknown). Never throws. */
    private void load() {
        if (file == null) return;
        try {
            if (!file.isFile() || file.length() > MAX_FILE) return;
            Object parsed = Json.parse(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
            if (!(parsed instanceof Map)) return;
            Object list = ((Map<?, ?>) parsed).get("accounts");
            if (!(list instanceof List)) return;
            for (Object item : (List<?>) list) {
                if (!(item instanceof Map)) continue;
                Map<?, ?> entry = (Map<?, ?>) item;
                Object harness = entry.get("harness"), provider = entry.get("provider"), state = entry.get("state"), checked = entry.get("checked");
                Account account = harness instanceof String ? accounts.get(harness) : null;
                if (account == null) continue;
                if (!"signed_in".equals(state) && !"signed_out".equals(state) && !"unknown".equals(state)) continue;
                if (provider != null && !(provider instanceof String && PROVIDER.matcher((String) provider).matches())) continue;
                if (checked != null && !(checked instanceof Double && !((Double) checked).isNaN() && !((Double) checked).isInfinite())) continue;
                account.provider = (String) provider; account.state = (String) state; account.checked = (Double) checked;
            }
        } catch (IOException | RuntimeException unreadable) {
            // Whatever was read stays; the rest is unknown. The cache is only a convenience, so the server starts anyway.
        }
    }

    /** Writes the four fields of each account whole, then renames the file over the old one. Caller holds the lock. A failure leaves the memory as it is. */
    private boolean save() {
        if (file == null) return true;
        List<Object> list = new ArrayList<>();
        for (Flow flow : TABLE) {
            Account account = accounts.get(flow.harness);
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("harness", flow.harness); entry.put("provider", account.provider);
            entry.put("state", account.state); entry.put("checked", account.checked);
            list.add(entry);
        }
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("version", 1); root.put("accounts", list);
        File temporary = new File(file.getPath() + ".tmp");
        try {
            try (FileOutputStream out = new FileOutputStream(temporary)) {
                out.write((Json.write(root) + "\n").getBytes(StandardCharsets.UTF_8));
                out.getFD().sync();
            }
            Files.move(temporary.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            try (java.nio.channels.FileChannel dir = java.nio.channels.FileChannel.open(file.getAbsoluteFile().getParentFile().toPath(), java.nio.file.StandardOpenOption.READ)) {
                dir.force(true); // the rename itself survives a power loss before a sign-out removes anything
            }
            return true;
        } catch (IOException | RuntimeException failed) {
            temporary.delete();
            return false;
        }
    }

    // --- replies ------------------------------------------------------------------------------------------------

    private Object json(Login login) {
        synchronized (login) {
            boolean live = "starting".equals(login.state) || "waiting".equals(login.state) || "finishing".equals(login.state);
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("id", login.id); out.put("harness", login.flow.harness); out.put("provider", login.provider);
            out.put("action", login.action); out.put("state", login.state); out.put("mode", login.flow.mode);
            List<String> links = live ? login.links : Collections.<String>emptyList();
            out.put("link", links.isEmpty() ? null : links.get(0));
            out.put("links", new ArrayList<>(links));
            out.put("code", live ? login.code : null);
            out.put("needs_input", "waiting".equals(login.state) && login.flow.pastes());
            out.put("message", message(login));
            out.put("started", login.started); out.put("expires", login.expires);
            return out;
        }
    }

    /** A sentence written here for the state and the harness; caller holds the login's lock. */
    private String message(Login login) {
        Flow flow = login.flow;
        switch (login.state) {
            case "starting": return "Starting the sign-in for " + flow.name + ".";
            case "waiting": {
                long left = Math.max(1, (long) Math.ceil((login.expires - now()) / 60.0));
                String time = " Waiting for you, " + left + (left == 1 ? " minute" : " minutes") + " left.";
                if ("device_code".equals(flow.mode)) return "Open the link, enter the code and approve the sign-in." + time;
                if ("open_link".equals(flow.mode)) return "Open the link and sign in to Mistral. Nothing to paste back." + time;
                if ("paste_url".equals(flow.mode))
                    return "Open the link and approve the sign-in. The page then ends on an address that starts with "
                        + ("pi".equals(flow.harness) ? "http://127.0.0.1:1455" : "http://localhost") + ": copy that whole address and paste it here." + time;
                return "Open the link and approve the sign-in. Copy the code the page shows and paste it here." + time;
            }
            case "finishing": return login.note != null ? login.note : "Finishing the sign-in for " + flow.name + ".";
            case "done": return login.note != null ? login.note : SIGNED_IN;
            case "failed": return login.note != null ? login.note : FAILED;
            case "cancelled": return CANCELLED;
            default: return TIMED_OUT;
        }
    }

    private Object stateReply(Login login) {
        Map<String, Object> reply = new LinkedHashMap<>();
        reply.put("id", login.id); reply.put("state", login.state);
        return reply;
    }

    private static Map<String, Object> error(String text) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("error", text);
        return out;
    }

    /** 409. {@code login}: the id of the sign-in that holds the device (the phone can cancel it by that id) and {@code harness} its agent; nothing else of it is in the body; both null for a task. */
    private static Object busy(String by, String login, String harness, int[] status) {
        status[0] = 409;
        Map<String, Object> reply = error(
            "login".equals(by) ? "Another sign-in is running. Try again when it is done." : "Your spare phone or tablet is busy with a task. Try again when it is done.");
        reply.put("busy", by);
        if (login != null) { reply.put("login", login); reply.put("harness", harness); } // which agent's sign-in it is, so the phone can name it (owner, 12 November 2026, 6b)
        return reply;
    }

    private static Object missing(int[] status) {
        status[0] = 404;
        return error("not found");
    }

    // --- helpers ------------------------------------------------------------------------------------------------

    private synchronized Login find(String id) { return ID.matcher(id).matches() ? logins.get(id) : null; }

    /** A sign-in holds the device until it is final and its session has ended (a cancelled one is final at once, its processes are not). */
    private static boolean holding(Login login) {
        synchronized (login) { return !(isFinal(login.state) && login.session.ended()); }
    }

    private static boolean isFinal(String state) {
        return "done".equals(state) || "failed".equals(state) || "cancelled".equals(state) || "timed_out".equals(state);
    }

    /** Keeps the newest KEEP_LOGINS finished records. Caller holds the lock. */
    private void prune() {
        if (logins.size() < KEEP_LOGINS) return;
        List<String> drop = new ArrayList<>();
        for (Map.Entry<String, Login> entry : logins.entrySet()) {
            Login login = entry.getValue();
            if (login != current && logins.size() - drop.size() >= KEEP_LOGINS) drop.add(entry.getKey());
        }
        for (String id : drop) logins.remove(id);
    }

    /** The harness's https links only, capped, without duplicates; anything else it printed is dropped. */
    static List<String> filterLinks(List<String> raw, String harness) {
        List<String> out = new ArrayList<>();
        for (String link : raw) {
            if (link == null || link.length() > MAX_LINK || !LINK.matcher(link).matches() || out.contains(link)) continue;
            // Antigravity's own sign-in link is always Google's (seen in all five sign-ins of 11-12 November 2026); its first-run terms page prints the Terms and Privacy links, which are not a sign-in.
            if ("agy".equals(harness) && !link.startsWith(AGY_LINK)) continue;
            out.add(link);
            if (out.size() == MAX_LINKS) break;
        }
        return out;
    }

    private static String firstCode(List<String> raw) {
        for (String code : raw) if (code != null && CODE.matcher(code).matches()) return code;
        return null;
    }

    private static double now() { return System.currentTimeMillis() / 1000.0; }

    private String hex(int bytes) {
        byte[] value = new byte[bytes];
        random.nextBytes(value);
        StringBuilder out = new StringBuilder();
        for (byte b : value) out.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return out.toString();
    }
}
