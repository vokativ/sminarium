package com.vokativ.phoneagent.authlab;

/**
 * Two small rules of the sign-in, run on the workstation (issue #118, R3-02 and R3-03; owner's live check of 12 November 2026):
 * src/AgyLogin.java (when Antigravity's sign-in is over and how agy is told to leave) and src/LoginBusy.java (what the phone reads out of the
 * device's 409). Prints PASS or FAIL per check (tests/test_login_rules.py reads them) and ALL PASS at the end.
 */
public final class LoginRulesCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static final long START = 1_000_000L;

    static String times(String one, int count) { StringBuilder out = new StringBuilder(); for (int i = 0; i < count; i++) out.append(one); return out.toString(); }

    public static void main(String[] args) {
        check("no sign-in file yet: wait", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            expect(end.next(START + 5_000, 0) == AgyLogin.Step.WAIT, "a missing file must not end the sign-in");
            expect(!end.done(), "done without a file");
        } });

        check("a sign-in file from an earlier sign-in (older than this session) does not count", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            expect(end.next(START + 60_000, START - 3_600_000) == AgyLogin.Step.WAIT, "an old file ended a new sign-in");
            expect(!AgyLogin.written(START - 1, START, 0), "written() counted an old file");
            expect(AgyLogin.written(START, START, 0), "written() refused a file from this very moment");
            expect(!AgyLogin.written(0, START, 0), "written() counted a missing file");
        } });

        check("a file written in this session must stand still for the settle time before agy is told to leave", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            long written = START + 10_000;
            expect(end.next(written + 100, written) == AgyLogin.Step.WAIT, "told to leave while the file was fresh");
            expect(end.next(written + AgyLogin.SETTLE_MILLIS - 1, written) == AgyLogin.Step.WAIT, "told to leave a moment too early");
            expect(!end.done(), "done too early");
            expect(end.next(written + AgyLogin.SETTLE_MILLIS, written) == AgyLogin.Step.INTERRUPT, "not told to leave once the file stood still");
            expect(end.done(), "not done after the first Ctrl-C");
        } });

        check("a file that keeps changing keeps the sign-in open (the settle time counts from the last change)", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            expect(end.next(START + 11_600, START + 10_000) == AgyLogin.Step.INTERRUPT, "setup: the first file should settle");
            AgyLogin other = new AgyLogin(START, 0);
            expect(other.next(START + 11_000, START + 10_000) == AgyLogin.Step.WAIT, "settled early");
            expect(other.next(START + 11_000, START + 10_900) == AgyLogin.Step.WAIT, "a rewritten file settled from its first write");
            expect(other.next(START + 10_900 + AgyLogin.SETTLE_MILLIS, START + 10_900) == AgyLogin.Step.INTERRUPT, "never settled");
        } });

        check("a sign-in file the vault put back just before agy started (a fresh time, the baseline) does not count; agy's own rewrite does", new Body() { @Override public void run() {
            long restored = START + 200; // after the session's start, so the since test alone would take it
            AgyLogin end = new AgyLogin(START, restored);
            expect(end.next(restored + 60_000, restored) == AgyLogin.Step.WAIT, "the restored file ended the sign-in without a new code");
            expect(!end.done(), "done on the restored file");
            expect(!AgyLogin.written(restored, START, restored), "written() counted the baseline file");
            long rewritten = restored + 30_000;
            expect(end.next(rewritten + AgyLogin.SETTLE_MILLIS, rewritten) == AgyLogin.Step.INTERRUPT, "agy's own rewrite was not seen");
        } });

        check("Ctrl-C twice, then stop: the three answers come once each and in order", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            long written = START + 10_000, first = written + AgyLogin.SETTLE_MILLIS;
            expect(end.next(first, written) == AgyLogin.Step.INTERRUPT, "first Ctrl-C");
            expect(end.next(first + 10, written) == AgyLogin.Step.WAIT, "a second Ctrl-C at once");
            expect(end.next(first + AgyLogin.AGAIN_MILLIS - 1, written) == AgyLogin.Step.WAIT, "second Ctrl-C too early");
            expect(end.next(first + AgyLogin.AGAIN_MILLIS, written) == AgyLogin.Step.INTERRUPT, "second Ctrl-C");
            expect(end.next(first + AgyLogin.AGAIN_MILLIS + 10, written) == AgyLogin.Step.WAIT, "a third Ctrl-C");
            expect(end.next(first + AgyLogin.STOP_MILLIS - 1, written) == AgyLogin.Step.WAIT, "stopped too early");
            expect(end.next(first + AgyLogin.STOP_MILLIS, written) == AgyLogin.Step.STOP, "not stopped when agy stayed");
            expect(end.next(first + AgyLogin.STOP_MILLIS + 5_000, written) == AgyLogin.Step.WAIT, "stopped twice");
            expect(end.done(), "no longer done");
        } });

        check("done() once the file settled, not before", new Body() { @Override public void run() {
            AgyLogin end = new AgyLogin(START, 0);
            long written = START + 10_000, settled = written + AgyLogin.SETTLE_MILLIS;
            expect(end.next(settled - 1, written) == AgyLogin.Step.WAIT && !end.done(), "done before the file settled");
            expect(end.next(settled, written) == AgyLogin.Step.INTERRUPT && end.done(), "not done once the file settled");
        } });

        check("the interrupt is the byte a terminal sends for Ctrl-C", new Body() { @Override public void run() {
            expect(AgyLogin.INTERRUPT.length() == 1 && AgyLogin.INTERRUPT.charAt(0) == 3, "not ETX");
        } });

        check("the sign-in file sits under agy's own home, and its path is relative", new Body() { @Override public void run() {
            expect(AgyLogin.TOKEN.startsWith(".gemini/antigravity-cli/") && !AgyLogin.TOKEN.startsWith("/"), AgyLogin.TOKEN);
        } });

        check("409 from a sign-in: its id is read", new Body() { @Override public void run() {
            expect("0123456789abcdef".equals(LoginBusy.signIn("{\"error\":\"Another sign-in is running. Try again when it is done.\",\"busy\":\"login\",\"login\":\"0123456789abcdef\"}")),
                "the id of the holding sign-in was not read");
        } });

        check("409 with the keys in the other order is read the same", new Body() { @Override public void run() {
            expect("0badc0de0badc0de".equals(LoginBusy.signIn("{\"login\": \"0badc0de0badc0de\", \"busy\": \"login\", \"error\": \"x\"}")), "order matters");
        } });

        check("409 from a task has no id: nothing to stop", new Body() { @Override public void run() {
            expect(LoginBusy.signIn("{\"error\":\"Your spare phone or tablet is busy with a task. Try again when it is done.\",\"busy\":\"job\"}") == null, "a task gave an id");
            expect(LoginBusy.signIn("{\"busy\":\"job\",\"login\":\"0123456789abcdef\"}") == null, "a task's body with a stray id was read as a sign-in");
        } });

        check("a body that is not the device's, or an id that is not a route id, reads as nothing", new Body() { @Override public void run() {
            expect(LoginBusy.signIn(null) == null, "null");
            expect(LoginBusy.signIn("") == null, "empty");
            expect(LoginBusy.signIn("<html>busy</html>") == null, "html");
            expect(LoginBusy.signIn("{\"busy\":\"login\"}") == null, "no id");
            expect(LoginBusy.signIn("{\"busy\":\"login\",\"login\":\"../../v1/jobs\"}") == null, "a path in the id");
            expect(LoginBusy.signIn("{\"busy\":\"login\",\"login\":\"0123456789ABCDEF\"}") == null, "upper case is not a route id");
            expect(LoginBusy.signIn("{\"busy\":\"login\",\"login\":\"0123456789abcde\"}") == null, "a short id");
        } });

        // --- pastes (owner, 12 November 2026) ---------------------------------------------------------------------------
        final String secret = "SECRETCODE" + times("x", 2900);
        final String callback = "http://127.0.0.1:1455/auth/callback?code=" + secret + "&scope=openid&state=STATESECRET42";

        check("a 3000-character callback address is sent for an address flow (no 2048 cap)", new Body() { @Override public void run() {
            expect(callback.length() > 2048 && callback.length() < Wire.ADDRESS_LIMIT, "setup: " + callback.length());
            expect(PasteRules.refusal("paste_url", callback) == null, "refused: " + PasteRules.refusal("paste_url", callback));
        } });

        check("a code longer than 2048 is still refused, with the code sentence", new Body() { @Override public void run() {
            expect(Wording.CLIPBOARD_TOO_LONG.equals(PasteRules.refusal("paste_code", "4/" + times("a", 2047))), "not the code sentence");
            expect(PasteRules.refusal("paste_code", "4/" + times("a", 100)) == null, "a normal code refused");
        } });

        check("the address flows never say code; each refusal says what to do", new Body() { @Override public void run() {
            String[] sentences = {PasteRules.refusal("paste_url", ""), PasteRules.refusal("paste_url", times("x", Wire.ADDRESS_LIMIT + 1)), PasteRules.deviceRefused("paste_url")};
            for (String sentence : sentences) {
                expect(sentence != null && !sentence.toLowerCase(java.util.Locale.ROOT).contains("code"), "says code: " + sentence);
                expect(sentence.contains("Copy the whole address"), "no next step: " + sentence);
            }
            expect(Wording.CODE_REFUSED.equals(PasteRules.deviceRefused("paste_code")), "code flow refusal");
            expect(Wording.CLIPBOARD_EMPTY.equals(PasteRules.refusal("paste_code", "")), "code flow empty");
        } });

        check("the shape of the callback: kind, scheme, host:port, path, key names, length; no value", new Body() { @Override public void run() {
            String shape = PasteShape.describe(callback);
            expect(shape.equals("kind=address scheme=http host=127.0.0.1:1455 path=/auth/callback keys=code,scope,state len=" + callback.length()), shape);
            for (String value : new String[] {"SECRETCODE", "STATESECRET42", "openid", "code="}) expect(!shape.contains(value), "leaked " + value + ": " + shape);
        } });

        check("the shape of a code is its length only", new Body() { @Override public void run() {
            String shape = PasteShape.describe("4/0AeanS0abcSECRET");
            expect(shape.equals("kind=code len=18"), shape);
        } });

        check("a value hidden in a path, the user part or a key name does not come through", new Body() { @Override public void run() {
            String shape = PasteShape.describe("https://alice:PASSWORDSECRET@example.test/cb/0123456789abcdefSECRETSEGMENT/x?SECRETKEYNAME0123456789abcdefghijklmn=1&ok=2");
            for (String value : new String[] {"PASSWORDSECRET", "alice", "SECRETSEGMENT", "SECRETKEYNAME", "ok"}) expect(!shape.contains(value + ",") && !shape.contains("/" + value) && !shape.contains(value + " ") && !shape.contains(value + "@"), "leaked " + value + ": " + shape);
            expect(shape.contains("host=example.test") && shape.contains("keys=<37>,<2>") && shape.contains("path=/cb/<29>/<1>"), shape);
        } });

        check("a short secret in a path or a bare query part is its length, not its value (fix-check P0)", new Body() { @Override public void run() {
            String shape = PasteShape.describe("http://127.0.0.1:1455/auth/callback/hunter2?abc&code=x&pw=s3cr3t");
            for (String value : new String[] {"hunter2", "abc", "pw", "s3cr3t"}) expect(!shape.contains(value), "leaked " + value + ": " + shape);
            expect(shape.equals("kind=address scheme=http host=127.0.0.1:1455 path=/auth/callback/<7> keys=<3>,code,<2> len=64"), shape);
        } });

        // --- 6b and 6c (owner, 12 November 2026) ----------------------------------------------------------------------------------
        check("the 409 names the agent whose sign-in holds the device; a task names none", new Body() { @Override public void run() {
            expect("pi".equals(LoginBusy.harness("{\"busy\":\"login\",\"login\":\"0123456789abcdef\",\"harness\":\"pi\"}")), "no harness");
            expect(LoginBusy.harness("{\"busy\":\"job\",\"harness\":\"pi\"}") == null, "a task named an agent");
            expect(LoginBusy.harness("{\"busy\":\"login\",\"login\":\"0123456789abcdef\",\"harness\":\"../x\"}") == null, "not a plain id");
            expect(Wording.stopping("Pi", "Pixel Tablet").equals("Stopping the Pi sign-in on Pixel Tablet…"), Wording.stopping("Pi", "Pixel Tablet"));
            expect(Wording.stoppedStarting("Antigravity").equals("Stopped. Starting the Antigravity sign-in…"), Wording.stoppedStarting("Antigravity"));
            expect(Wording.stopFailed("Pi", "Pixel Tablet").contains("nothing new was started"), Wording.stopFailed("Pi", "Pixel Tablet"));
            expect(Wording.signInRunning("Pi", "Pixel Tablet").equals("The Pi sign-in is still running on Pixel Tablet."), Wording.signInRunning("Pi", "Pixel Tablet"));
        } });

        check("6c: a paste flow shows I'm ready until the page was opened, then Paste as the one main button and the page as a text button", new Body() { @Override public void run() {
            for (String mode : new String[] {"paste_code", "paste_url"}) {
                SignInButtons before = SignInButtons.of(mode, true, true, true, false);
                expect(before.open && !before.paste && !before.openAgain, mode + " before");
                SignInButtons after = SignInButtons.of(mode, true, true, true, true);
                expect(!after.open && after.paste && after.openAgain, mode + " after");
                SignInButtons sending = SignInButtons.of(mode, true, false, false, true);
                expect(!sending.open && !sending.paste, mode + " while finishing");
            }
        } });

        check("6c: a device code and a link only keep I'm ready; nothing shows once the sign-in is over; never two filled buttons", new Body() { @Override public void run() {
            for (String mode : new String[] {"device_code", "open_link"}) {
                expect(SignInButtons.of(mode, true, true, false, true).open && !SignInButtons.of(mode, true, true, false, true).paste, mode);
            }
            for (String mode : new String[] {"paste_code", "paste_url", "device_code", "open_link"})
                for (int bits = 0; bits < 16; bits++) {
                    SignInButtons b = SignInButtons.of(mode, (bits & 1) != 0, (bits & 2) != 0, (bits & 4) != 0, (bits & 8) != 0);
                    expect(!(b.open && b.paste), mode + " two filled buttons at " + bits);
                    if ((bits & 1) == 0) expect(!b.open && !b.paste && !b.openAgain, mode + " not running");
                }
        } });

        // --- issue #125 (owner, 12 November 2026) ------------------------------------------------------------------------------------
        check("R4-04: Marked takes the marks out and finds the bold parts; an unclosed mark makes nothing bold", new Body() { @Override public void run() {
            String text = "**Tap \u201cI'm ready\u201d.** Your browser opens.\n**Come back.**";
            expect(Marked.plain(text).equals("Tap \u201cI'm ready\u201d. Your browser opens.\nCome back."), Marked.plain(text));
            java.util.List<int[]> bold = Marked.bold(text);
            expect(bold.size() == 2 && bold.get(0)[0] == 0 && bold.get(0)[1] == 16, "first range");
            expect(Marked.plain(text).substring(bold.get(1)[0], bold.get(1)[1]).equals("Come back."), "second range");
            expect(Marked.bold("no marks").isEmpty() && Marked.bold("**open").isEmpty() && Marked.plain("**open").equals("open"), "unclosed");
        } });

        check("R4-04: every sign-in step starts with its bold action, and every prompt's marks are closed", new Body() { @Override public void run() {
            String[][] flows = {{"device_code", "codex"}, {"paste_code", "claude"}, {"paste_code", "agy"}, {"paste_url", "pi"}, {"open_link", "vibe"}};
            for (String[] flow : flows)
                for (String step : Wording.signInSteps(flow[0], flow[1])) expect(!Marked.bold(step).isEmpty() && Marked.bold(step).get(0)[0] == 0, flow[1] + ": " + step);
            for (String text : new String[] {Wording.GUIDE, Wording.PROMPT_PASTE, Wording.PROMPT_PASTE_URL, Wording.PROMPT_PASTE_URL_PI, Wording.PROMPT_DEVICE_CODE, Wording.PROMPT_OPEN_LINK})
                expect(text.split("\\*\\*", -1).length % 2 == 1, "an unclosed mark: " + text);
        } });

        check("R4-05, R4-06: the guide's button and the wait's sentence", new Body() { @Override public void run() {
            expect(Wording.GOT_IT_CONTINUE.equals("Got it, continue"), Wording.GOT_IT_CONTINUE);
            expect(Wording.asking("Pixel Tablet", "Pi").equals("Asking Pixel Tablet to start the Pi sign-in\u2026"), Wording.asking("Pixel Tablet", "Pi"));
        } });

        check("a cancel's answer: stopped only when the device says so; an older device is believed; no answer is not stopped (PR #126 P2)", new Body() { @Override public void run() {
            expect(LoginBusy.stopped(200, "{\"id\":\"0123456789abcdef\",\"state\":\"cancelled\",\"stopped\":true}") == Boolean.TRUE, "stopped");
            expect(LoginBusy.stopped(200, "{\"id\":\"0123456789abcdef\",\"state\":\"cancelled\",\"stopped\": false}") == Boolean.FALSE, "still stopping");
            expect(LoginBusy.stopped(200, "{\"id\":\"0123456789abcdef\",\"state\":\"cancelled\"}") == Boolean.TRUE, "an older device");
            expect(LoginBusy.stopped(404, "{\"error\":\"not found\"}") == Boolean.TRUE, "gone");
            expect(LoginBusy.stopped(503, "") == null && LoginBusy.stopped(0, null) == null, "no usable answer");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
