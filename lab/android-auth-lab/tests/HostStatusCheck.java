package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * The pure logic of the spare device's dashboard (note 34 section 5.2; src/HostStatus.java, HostTasks.java, HostSnapshot.java, HostWording.java, and the
 * last contact of src/PairingStore.java) on the workstation: the verdict and its priority, the Always on row's states, the three task counts by the board's
 * rules ("unknown", never 0), the honest sign-in states, the Linux row's visibility from the capability, the last-contact words and the write throttle of the
 * stored time (removed on unpair). Prints PASS or FAIL per check (tests/test_host_status.py reads them), ALL PASS at the end. No Android classes.
 */
public final class HostStatusCheck {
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

    static void eq(Object expected, Object actual, String what) { expect(expected == null ? actual == null : expected.equals(actual), what + ": expected " + expected + ", got " + actual); }

    /** A device that is fine: Always on is on and ready, one phone, one agent signed in, plenty of battery. */
    static HostStatus.Facts fine() {
        HostStatus.Facts f = new HostStatus.Facts();
        f.alwaysOn = true; f.foreground = true; f.serverReady = true;
        f.notificationsEnabled = true; f.lowPowerStandby = false; f.battery = 80; f.charging = true;
        f.phones = 1; f.signedIn = 1; f.needsYou = 0; f.working = 0; f.inLine = 0;
        return f;
    }

    static void verdict(HostStatus.Facts f, HostStatus.Kind kind, HostStatus.Fix fix, String what) {
        HostStatus.Verdict v = HostStatus.verdict(f);
        eq(kind, v.kind, what + " (kind)");
        eq(fix, v.fix, what + " (fix)");
    }

    static Map<String, Object> session(String state, String attention, String stop) {
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("id", "s"); s.put("state", state); s.put("attention", attention);
        if (stop != null) { Map<String, Object> last = new LinkedHashMap<>(); last.put("seq", 1L); last.put("stop_reason", stop); s.put("last_turn", last); }
        return s;
    }

    static List<Map<String, Object>> sessions(Map<String, Object>... list) { return new ArrayList<>(Arrays.asList(list)); }

    public static void main(String[] args) throws Exception {
        check("a device that is fine is ready, with no button", new Body() { @Override public void run() {
            verdict(fine(), HostStatus.Kind.READY, HostStatus.Fix.NONE, "fine");
            expect(!HostStatus.verdict(fine()).problem(), "ready is not a problem");
        } });

        check("each state has its verdict and its one fix", new Body() { @Override public void run() {
            HostStatus.Facts f = fine(); f.sessionRunning = true; f.working = 1;
            verdict(f, HostStatus.Kind.WORKING, HostStatus.Fix.NONE, "working");
            f = fine(); f.sessionRunning = true; f.checkingSignIn = true;
            verdict(f, HostStatus.Kind.CHECKING_SIGN_IN, HostStatus.Fix.NONE, "a sign-in check");
            f = fine(); f.needsYou = 2;
            verdict(f, HostStatus.Kind.WAITING, HostStatus.Fix.NONE, "waiting");
            f = fine(); f.alwaysOn = false; f.foreground = false;
            verdict(f, HostStatus.Kind.ALWAYS_OFF, HostStatus.Fix.TURN_ON, "Always on off");
            f = fine(); f.backgroundRestricted = true;
            verdict(f, HostStatus.Kind.ANDROID_LIMITING, HostStatus.Fix.APP_SETTINGS, "Android limiting");
            f = fine(); f.lowPowerStandby = true;
            verdict(f, HostStatus.Kind.LOW_POWER_STANDBY, HostStatus.Fix.BATTERY_SETTINGS, "Low Power Standby");
            f = fine(); f.notificationsEnabled = false;
            verdict(f, HostStatus.Kind.NOTIFICATIONS_OFF, HostStatus.Fix.NOTIFICATION_SETTINGS, "notifications off");
            f = fine(); f.battery = 14; f.charging = false;
            verdict(f, HostStatus.Kind.BATTERY_LOW, HostStatus.Fix.NONE, "battery under 20 % unplugged");
            f = fine(); f.phones = 0;
            verdict(f, HostStatus.Kind.NO_PHONE, HostStatus.Fix.PAIR, "no phone");
            f = fine(); f.signedIn = 0;
            verdict(f, HostStatus.Kind.NOTHING_SIGNED_IN, HostStatus.Fix.NONE, "nothing signed in");
            f = fine(); f.startRefused = true;
            verdict(f, HostStatus.Kind.START_REFUSED, HostStatus.Fix.START, "start refused");
            f = fine(); f.foreground = false; f.waitedMillis = HostStatus.START_WAIT_MILLIS + 1;
            verdict(f, HostStatus.Kind.NOT_RUNNING, HostStatus.Fix.START, "not running");
            f = fine(); f.foreground = false; f.waitedMillis = 1000;
            verdict(f, HostStatus.Kind.STARTING, HostStatus.Fix.NONE, "starting");
        } });

        check("battery: 20 % or more, charging, or unreadable is not a warning", new Body() { @Override public void run() {
            expect(!HostStatus.batteryLow(20, false), "exactly 20 %");
            expect(HostStatus.batteryLow(19, false), "19 %, unplugged");
            expect(!HostStatus.batteryLow(5, true), "5 %, charging");
            expect(!HostStatus.batteryLow(5, null), "charger unreadable");
            expect(!HostStatus.batteryLow(null, false), "level unreadable");
        } });

        check("priority: what stops work first, the others do not hide it", new Body() { @Override public void run() {
            HostStatus.Facts f = fine(); f.backgroundRestricted = true; f.lowPowerStandby = true; f.alwaysOn = false; f.foreground = false; f.phones = 0; f.notificationsEnabled = false;
            verdict(f, HostStatus.Kind.ANDROID_LIMITING, HostStatus.Fix.APP_SETTINGS, "Android's limit comes before everything");
            f.backgroundRestricted = false;
            verdict(f, HostStatus.Kind.LOW_POWER_STANDBY, HostStatus.Fix.BATTERY_SETTINGS, "then Low Power Standby");
            f.lowPowerStandby = false;
            verdict(f, HostStatus.Kind.ALWAYS_OFF, HostStatus.Fix.TURN_ON, "then Always on off");
            f.alwaysOn = true; f.foreground = true; f.needsYou = 1; f.working = 1; f.sessionRunning = true;
            verdict(f, HostStatus.Kind.WAITING, HostStatus.Fix.NONE, "a task waiting comes before working and before the rest");
            f.needsYou = 0;
            verdict(f, HostStatus.Kind.WORKING, HostStatus.Fix.NONE, "working comes before notifications, battery, no phone");
            f.sessionRunning = false; f.working = 0;
            verdict(f, HostStatus.Kind.NOTIFICATIONS_OFF, HostStatus.Fix.NOTIFICATION_SETTINGS, "then notifications");
            f.notificationsEnabled = true; f.battery = 10; f.charging = false;
            verdict(f, HostStatus.Kind.BATTERY_LOW, HostStatus.Fix.NONE, "then a low battery");
            f.battery = 90;
            verdict(f, HostStatus.Kind.NO_PHONE, HostStatus.Fix.PAIR, "then no phone");
            f.phones = 1; f.signedIn = 0;
            verdict(f, HostStatus.Kind.NOTHING_SIGNED_IN, HostStatus.Fix.NONE, "then nothing signed in");
            f.signedIn = null;
            verdict(f, HostStatus.Kind.READY, HostStatus.Fix.NONE, "an unreadable sign-in cache does not claim that nothing is signed in");
        } });

        check("a running task keeps the service: Always on off while a task works is working, not off", new Body() { @Override public void run() {
            HostStatus.Facts f = fine(); f.alwaysOn = false; f.sessionRunning = true; f.working = 1;
            eq(HostStatus.AlwaysOnState.WORKING, HostStatus.alwaysOnState(f), "row");
            verdict(f, HostStatus.Kind.WORKING, HostStatus.Fix.NONE, "the verdict");
            f.sessionRunning = false; f.working = 0; f.foreground = false;
            eq(HostStatus.AlwaysOnState.OFF, HostStatus.alwaysOnState(f), "row after it ends");
        } });

        check("the Always on row: starting, ready, working, start refused, not running", new Body() { @Override public void run() {
            HostStatus.Facts f = fine();
            eq(HostStatus.AlwaysOnState.READY, HostStatus.alwaysOnState(f), "ready");
            f.sessionRunning = true; eq(HostStatus.AlwaysOnState.WORKING, HostStatus.alwaysOnState(f), "working"); f.sessionRunning = false;
            f.serverReady = false; eq(HostStatus.AlwaysOnState.STARTING, HostStatus.alwaysOnState(f), "up but the job server not bound yet"); f.serverReady = true;
            f.serverFailed = true; f.serverReady = false; eq(HostStatus.AlwaysOnState.REFUSED, HostStatus.alwaysOnState(f), "the job server could not bind"); f.serverFailed = false; f.serverReady = true;
            f.startRefused = true; eq(HostStatus.AlwaysOnState.REFUSED, HostStatus.alwaysOnState(f), "Android refused the start"); f.startRefused = false;
            f.foreground = false; f.waitedMillis = 0; eq(HostStatus.AlwaysOnState.STARTING, HostStatus.alwaysOnState(f), "just asked");
            f.waitedMillis = HostStatus.START_WAIT_MILLIS; eq(HostStatus.AlwaysOnState.STARTING, HostStatus.alwaysOnState(f), "at the limit");
            f.waitedMillis = HostStatus.START_WAIT_MILLIS + 1; eq(HostStatus.AlwaysOnState.NOT_RUNNING, HostStatus.alwaysOnState(f), "waited too long: not running");
        } });

        check("the sign-in check is told from a task by the session id", new Body() { @Override public void run() {
            expect(HostStatus.isSignInCheck("20261113T101500Z-claude-login"), "login");
            expect(HostStatus.isSignInCheck("20261113T101500Z-codex-status"), "status check");
            expect(!HostStatus.isSignInCheck("acp-0123456789abcdef"), "an ACP session is a task");
            expect(!HostStatus.isSignInCheck("20261113T101500Z-codex-job-0123456789abcdef"), "a job is a task");
            expect(!HostStatus.isSignInCheck(null), "idle");
            expect(HostStatus.isJob("20261113T101500Z-codex-job-0123456789abcdef"), "a job");
            expect(!HostStatus.isJob("acp-0123456789abcdef") && !HostStatus.isJob("20261113T101500Z-pi-login"), "not a job");
        } });

        // --- the task counts: the phone's four groups, finished tasks included ---
        check("task counts: needs you, working and in line, each task in one count only", new Body() { @Override @SuppressWarnings("unchecked") public void run() {
            int[] c = AcpBoard.taskCounts(sessions(session("requires_action", "none", null), session("running", "permission", null), session("running", "none", null),
                session("starting", "none", null), session("queued", "none", null), session("queued", "none", null), session("queued", "none", null)));
            eq(2, c[0], "needs you (requires_action, and a permission pending on a running one)");
            eq(2, c[1], "working: starting and the running one that needs nothing");
            eq(3, c[2], "in line");
            int[] done = AcpBoard.taskCounts(sessions(session("idle", "none", "end_turn"), session("parked", "none", "end_turn"), session("idle", "none", null), session("failed", "none", "cancelled")));
            eq(0, done[0] + done[1] + done[2], "finished, parked, empty and stopped ones are in none of the open counts");
        } });

        check("task counts: finished tasks are counted, as on the phone (owner review 20 November 2026, R7-02: the card said 0 beside the phone's 5)", new Body() { @Override @SuppressWarnings("unchecked") public void run() {
            // The owner's case: five tasks that all finished. The first version of the card counted only what was open and showed zeros.
            int[] five = HostTasks.counts(sessions(session("idle", "none", "end_turn"), session("idle", "none", "end_turn"), session("parked", "none", "end_turn"),
                session("idle", "none", "end_turn"), session("idle", "none", null)));
            eq(5, five[HostTasks.DONE], "five finished tasks: done");
            eq(0, five[HostTasks.NEEDS_YOU] + five[HostTasks.WORKING] + five[HostTasks.IN_LINE] + five[HostTasks.DIDNT_FINISH], "and nothing else");
            int[] mixed = HostTasks.counts(sessions(session("requires_action", "none", null), session("running", "none", null), session("queued", "none", null),
                session("idle", "none", "end_turn"), session("idle", "none", "cancelled"), session("idle", "none", "refusal"), session("failed", "none", null), session("idle", "none", "end_turn")));
            eq(1, mixed[HostTasks.NEEDS_YOU], "needs you"); eq(1, mixed[HostTasks.WORKING], "working"); eq(1, mixed[HostTasks.IN_LINE], "in line");
            eq(3, mixed[HostTasks.DIDNT_FINISH], "did not finish: stopped, refused and failed");
            eq(2, mixed[HostTasks.DONE], "done: the two that finished");
            int total = 0;
            for (int i = 0; i <= HostTasks.DONE; i++) total += mixed[i];
            eq(8, total, "every task is in exactly one group");
            eq(2, mixed[HostTasks.HOLDING_SLOT], "the slots: the working one and the one waiting for approval; not the one in line");
            // The same groups as the phone's board: each session's group by AcpBoard.group is the group it is counted in.
            int[] byBoard = new int[AcpBoard.Group.values().length];
            for (Map<String, Object> session : sessions(session("requires_action", "none", null), session("idle", "none", "end_turn"), session("failed", "none", null), session("running", "none", null))) byBoard[AcpBoard.group(session).ordinal()]++;
            int[] ours = HostTasks.counts(sessions(session("requires_action", "none", null), session("idle", "none", "end_turn"), session("failed", "none", null), session("running", "none", null)));
            eq(byBoard[AcpBoard.Group.NEEDS_YOU.ordinal()], ours[HostTasks.NEEDS_YOU], "needs you as the board");
            eq(byBoard[AcpBoard.Group.WORKING.ordinal()], ours[HostTasks.WORKING] + ours[HostTasks.IN_LINE], "working on it as the board");
            eq(byBoard[AcpBoard.Group.DIDNT_FINISH.ordinal()], ours[HostTasks.DIDNT_FINISH], "didn't finish as the board");
            eq(byBoard[AcpBoard.Group.DONE.ordinal()], ours[HostTasks.DONE], "done as the board");
        } });

        check("task counts: a sign-in problem needs you; a failed task that did not finish does not", new Body() { @Override @SuppressWarnings("unchecked") public void run() {
            Map<String, Object> auth = session("failed", "none", null);
            Map<String, Object> error = new LinkedHashMap<>(); error.put("code", "auth_required"); auth.put("error", error);
            int[] c = HostTasks.counts(sessions(auth, session("failed", "none", null)));
            eq(1, c[HostTasks.NEEDS_YOU], "auth_required needs you"); eq(0, c[HostTasks.WORKING] + c[HostTasks.IN_LINE], "nothing is working");
            eq(1, c[HostTasks.DIDNT_FINISH], "the other failed one did not finish");
        } });

        check("task band: unreadable is unknown, never 0; a job counts as working; Linux mode counted only when it answered", new Body() { @Override @SuppressWarnings("unchecked") public void run() {
            HostTasks.Band unknown = HostTasks.band(null, false, null);
            expect(unknown.needsYou == null && unknown.working == null && unknown.inLine == null && unknown.holdingSlot == null && unknown.didntFinish == null && unknown.done == null, "no broker: all unknown");
            expect(unknown.workingOnIt() == null, "working on it is unknown too");
            eq("?", HostWording.tileNumber(null), "an unknown count is a question mark, never 0");
            eq("Needs you, unknown", HostWording.tileSpoken("Needs you", null), "spoken: unknown");
            eq("Done, 5", HostWording.tileSpoken("Done", 5), "spoken: the number");
            HostTasks.Band empty = HostTasks.band(new ArrayList<Map<String, Object>>(), false, null);
            expect(empty.needsYou == 0 && empty.working == 0 && empty.inLine == 0 && empty.holdingSlot == 0 && empty.didntFinish == 0 && empty.done == 0 && !empty.linuxCounted, "readable and empty is a true zero");
            HostTasks.Band job = HostTasks.band(new ArrayList<Map<String, Object>>(), true, null);
            eq(1, job.working, "a one-shot job working");
            HostTasks.Band finished = HostTasks.band(sessions(session("idle", "none", "end_turn"), session("idle", "none", "end_turn")), false, null);
            expect(finished.done == 2 && finished.needsYou == 0, "finished tasks are in the band: " + finished.done);
            HostTasks.Band both = HostTasks.band(sessions(session("running", "none", null)), false, new int[] {1, 2, 3, 4, 5, 6});
            expect(both.needsYou == 1 && both.working == 3 && both.inLine == 3 && both.holdingSlot == 7 && both.didntFinish == 4 && both.done == 5 && both.linuxCounted, "Linux mode added when it answered");
            eq(Integer.valueOf(6), both.workingOnIt(), "working on it is working plus in line, as the phone counts it");
            HostTasks.Band shortAnswer = HostTasks.band(sessions(session("running", "none", null)), false, new int[] {1, 2, 3});
            expect(!shortAnswer.linuxCounted && shortAnswer.working == 1, "an answer of the wrong shape is not counted");
            HostTasks.Band awaiting = HostTasks.band(sessions(session("requires_action", "none", null), session("running", "permission", null), session("running", "none", null),
                session("queued", "none", null), session("idle", "none", "end_turn"), session("parked", "none", "end_turn")), false, null);
            eq(Integer.valueOf(2), awaiting.needsYou, "two tasks wait for the user's answer");
            eq(Integer.valueOf(1), awaiting.working, "one works");
            eq(Integer.valueOf(3), awaiting.holdingSlot, "a task that waits for approval still holds its slot: working plus waiting, not the one in line, not the finished ones");
            eq("3 active \u00b7 1 in line \u00b7 up to 3 at once", HostWording.tasksCapacity(awaiting.holdingSlot, awaiting.inLine, 3), "the header counts the slots that are held");
            eq(Integer.valueOf(1), HostTasks.band(new ArrayList<Map<String, Object>>(), true, null).holdingSlot, "a one-shot job holds a slot");
            eq("", HostWording.inLineNote(0), "nothing waiting: no line"); eq("", HostWording.inLineNote(null), "unknown: no line");
            eq("1 is waiting in line.", HostWording.inLineNote(1), "one waiting"); eq("3 are waiting in line.", HostWording.inLineNote(3), "several waiting");
            expect(HostWording.taskNote(true, false).contains("Linux mode: not counted"), "the note says Linux mode is not counted");
            expect(!HostWording.taskNote(false, false).contains("Linux"), "a device that cannot have Linux mode, or where it is not offered, says nothing of it");
            expect(HostWording.taskNote(true, true).contains("included"), "counted: included");
            expect(HostTasks.linuxCounts(null, 1) == null, "not enrolled: not counted");
            expect(HostTasks.linuxCounts("not-answering-token-0000000000", 1) == null, "no answer: not counted");
        } });

        // --- sign-ins ---
        check("sign-in states: confirmed, not confirmed yet, not signed in, unreadable", new Body() { @Override public void run() {
            eq(HostStatus.SignIn.CONFIRMED, HostStatus.signIn(true, "codex", "signed_in", true), "signed in");
            eq(HostStatus.SignIn.CONFIRMED, HostStatus.signIn(true, "agy", "signed_in", false), "signed in without a time");
            eq(HostStatus.SignIn.NOT_CONFIRMED, HostStatus.signIn(true, "agy", "unknown", true), "Antigravity has no status command: signed in, not confirmed");
            eq(HostStatus.SignIn.NOT_CONFIRMED, HostStatus.signIn(true, "pi", "unknown", true), "unknown after a check");
            eq(HostStatus.SignIn.NOT_SIGNED_IN, HostStatus.signIn(true, "codex", "unknown", false), "never checked");
            eq(HostStatus.SignIn.NOT_SIGNED_IN, HostStatus.signIn(true, "claude", "signed_out", true), "signed out");
            eq(HostStatus.SignIn.UNREADABLE, HostStatus.signIn(false, "codex", "signed_in", true), "the cache could not be read");
        } });

        check("the sign-in rows come from the accounts cache: a missing file is nothing checked, a damaged one is unreadable", new Body() { @Override public void run() {
            String cache = "{\"version\":1,\"accounts\":[{\"harness\":\"codex\",\"provider\":null,\"state\":\"signed_in\",\"checked\":1000.5},"
                + "{\"harness\":\"agy\",\"provider\":null,\"state\":\"unknown\",\"checked\":900.0},{\"harness\":\"claude\",\"provider\":null,\"state\":\"signed_out\",\"checked\":800.0}]}";
            List<HostSnapshot.SignInRow> rows = HostSnapshot.signInRows(cache);
            String[] offered = HarnessModules.offered("codex", "claude", "agy", "pi", "omp", "vibe");
            eq(offered.length, rows.size(), "every offered agent is listed");
            eq(5, rows.size(), "five agents: omp is paused");
            for (HostSnapshot.SignInRow row : rows) expect(!"omp".equals(row.harness), "a paused agent is not listed: " + row.harness);
            eq(HostStatus.SignIn.CONFIRMED, rows.get(0).state, "codex");
            eq(HostStatus.SignIn.NOT_SIGNED_IN, rows.get(1).state, "claude: signed out");
            eq(HostStatus.SignIn.NOT_CONFIRMED, rows.get(2).state, "agy: not confirmed yet");
            eq(HostStatus.SignIn.NOT_SIGNED_IN, rows.get(3).state, "pi: no entry");
            expect(rows.get(0).checked != null && rows.get(3).checked == null, "the checked time is kept, none made up");
            for (HostSnapshot.SignInRow row : HostSnapshot.signInRows(null)) eq(HostStatus.SignIn.NOT_SIGNED_IN, row.state, "no cache: " + row.harness);
            for (HostSnapshot.SignInRow row : HostSnapshot.signInRows("{")) eq(HostStatus.SignIn.UNREADABLE, row.state, "damaged: " + row.harness);
            for (HostSnapshot.SignInRow row : HostSnapshot.signInRows("{\"accounts\":5}")) eq(HostStatus.SignIn.UNREADABLE, row.state, "wrong shape: " + row.harness);
            HostSnapshot s = new HostSnapshot();
            s.signIns = rows; s.finish();
            eq(Integer.valueOf(2), s.facts.signedIn, "confirmed and not confirmed both count as something signed in");
            s.signIns = HostSnapshot.signInRows("{"); s.finish();
            expect(s.facts.signedIn == null && !s.signInsReadable, "an unreadable cache is unknown, not none");
            eq("2 signed in \u00b7 1 not confirmed", HostWording.signInSummary(2, 1), "summary");
            eq("none signed in", HostWording.signInSummary(0, 0), "none");
            eq("3 more: sign in from your phone", HostWording.signInFold(3, true), "the fold");
        } });

        // --- Settings and about ---
        check("the Linux row is drawn only where the app's own capability check says SUPPORTED", new Body() { @Override public void run() {
            expect(HostStatus.showLinuxRow(LinuxCapability.State.SUPPORTED), "supported");
            expect(!HostStatus.showLinuxRow(LinuxCapability.State.UNSUPPORTED), "unsupported: not drawn");
            expect(!HostStatus.showLinuxRow(LinuxCapability.State.UNKNOWN), "unknown: not drawn");
            expect(HostStatus.mentionLinux(LinuxCapability.State.UNSUPPORTED, true), "enrolled anyway: it is mentioned");
            expect(!HostStatus.mentionLinux(LinuxCapability.State.UNSUPPORTED, false), "no Linux mode at all: not mentioned");
            // The decision is the capability's, never a brand: the same facts through LinuxCapability give the same row on any maker's device.
            LinuxCapability.Probe exynos = new LinuxCapability.Probe() {
                @Override public int sdk() { return 35; }
                @Override public boolean virtualizationFeature() { return true; }
                @Override public String nonProtectedVmProperty() { return "1"; }
                @Override public boolean terminalInstalled() { return true; }
                @Override public long totalRamBytes() { return 8_000_000_000L; }
                @Override public long totalDataBytes() { return 128_000_000_000L; }
            };
            expect(HostStatus.showLinuxRow(LinuxCapability.evaluate(exynos)), "a device that has every fact shows the row, whoever made it");
            LinuxCapability.Probe android14 = new LinuxCapability.Probe() {
                @Override public int sdk() { return 34; }
                @Override public boolean virtualizationFeature() { return true; }
                @Override public String nonProtectedVmProperty() { return "1"; }
                @Override public boolean terminalInstalled() { return true; }
                @Override public long totalRamBytes() { return 8_000_000_000L; }
                @Override public long totalDataBytes() { return 128_000_000_000L; }
            };
            expect(!HostStatus.showLinuxRow(LinuxCapability.evaluate(android14)), "Android 14: no row");
        } });

        // --- last contact: the words ---
        check("last contact words: now, minutes, hours, yesterday, a date, and 'Not recorded yet' for an old pairing", new Body() { @Override public void run() {
            ZoneId utc = ZoneId.of("UTC");
            long now = java.time.ZonedDateTime.of(2026, 11, 13, 14, 0, 0, 0, utc).toInstant().toEpochMilli();
            eq("Not recorded yet", HostWording.lastContact(0, now, utc, Locale.ENGLISH), "none stored");
            eq("last contact just now", HostWording.lastContact(now - 20_000, now, utc, Locale.ENGLISH), "20 s");
            eq("last contact 2 min ago", HostWording.lastContact(now - 2 * 60_000, now, utc, Locale.ENGLISH), "2 min");
            eq("last contact 59 min ago", HostWording.lastContact(now - 59 * 60_000, now, utc, Locale.ENGLISH), "59 min");
            eq("last contact 3 h ago", HostWording.lastContact(now - 3 * 3_600_000L, now, utc, Locale.ENGLISH), "3 h, the same day");
            eq("last contact yesterday", HostWording.lastContact(now - 20 * 3_600_000L, now, utc, Locale.ENGLISH), "yesterday evening");
            eq("last contact 3 Nov", HostWording.lastContact(now - 10 * 86_400_000L, now, utc, Locale.ENGLISH), "ten days ago");
            eq("last contact 3 Nov 2025", HostWording.lastContact(java.time.ZonedDateTime.of(2025, 11, 3, 9, 0, 0, 0, utc).toInstant().toEpochMilli(), now, utc, Locale.ENGLISH), "last year");
            eq("last contact just now", HostWording.lastContact(now + 5_000, now, utc, Locale.ENGLISH), "a clock that moved back is not a negative time");
        } });

        check("the words: no address, no 'Connected.', the verdict keeps the notice's own words", new Body() { @Override public void run() {
            ZoneId utc = ZoneId.of("UTC");
            eq("Ready for tasks", HostWording.verdict(HostStatus.Kind.READY, null, 0, null, 0, utc), "ready");
            eq("Claude Code is working", HostWording.verdict(HostStatus.Kind.WORKING, "Claude Code", 0, null, 0, utc), "working");
            eq("Claude Code is working \u00b7 since 14:02", HostWording.verdict(HostStatus.Kind.WORKING, "Claude Code", 0, null,
                java.time.ZonedDateTime.of(2026, 11, 13, 14, 2, 0, 0, utc).toInstant().toEpochMilli(), utc), "working since");
            eq("Checking a sign-in", HostWording.verdict(HostStatus.Kind.CHECKING_SIGN_IN, "Codex", 0, null, 0, utc), "a sign-in check is not 'working'");
            eq("No phone is paired yet.", HostWording.verdict(HostStatus.Kind.NO_PHONE, null, 0, null, 0, utc), "no phone");
            eq("Battery is at 14 %.", HostWording.verdict(HostStatus.Kind.BATTERY_LOW, null, 0, 14, 0, utc), "battery");
            eq("Paired with Alex's Pixel 9", HostWording.pairedWith("Alex's Pixel 9"), "the end state");
            eq("none paired", HostWording.phonesCount(0), "no phones");
            expect(HostWording.UNPAIRED_LAST.equals("Unpairing removes this phone's access. Sign-ins and task history stay on this device."), "the line after the last unpair");
            for (HostStatus.Kind kind : HostStatus.Kind.values()) {
                String all = HostWording.verdict(kind, "Codex", 1, 14, 0, utc) + " " + HostWording.verdictDetail(kind);
                expect(!all.contains("Connected") && !all.matches(".*\\d+\\.\\d+\\.\\d+\\.\\d+.*") && !all.contains("host") && !all.contains("server"), "verdict words for " + kind + ": " + all);
            }
        } });

        // --- the stored last contact ---
        check("last contact is stored at most once a minute per phone, kept across a restart, and removed on unpair", new Body() { @Override public void run() throws Exception {
            File dir = Files.createTempDirectory("hoststatus").toFile();
            final long[] now = {1_000_000L};
            PairingStore.Clock clock = new PairingStore.Clock() { @Override public long now() { return now[0]; } };
            PairingStore store = new PairingStore(new File(dir, "p"), clock, new SecureRandom());
            String pin = pin();
            PairingStore.Offer offer = store.open();
            eq(PairingStore.Result.PAIRED, store.pair(offer.code, "Pixel", pin), "paired");
            eq(1, store.pairings(), "one pairing counted");
            eq(now[0], store.phones().get(0).lastContactMillis, "the pairing is the first contact");
            now[0] += 59_999;
            expect(!store.noteContact(pin), "within a minute: not written");
            eq(1_000_000L, store.phones().get(0).lastContactMillis, "unchanged");
            now[0] += 1;
            expect(store.noteContact(pin), "at a minute: written");
            eq(now[0], store.phones().get(0).lastContactMillis, "new time");
            long written = now[0];
            now[0] += 10;
            expect(!store.noteContact(pin), "again at once: not written");
            expect(!store.noteContact(null) && !store.noteContact(pin()), "no phone, no write");
            PairingStore reopened = new PairingStore(new File(dir, "p"), clock, new SecureRandom());
            eq(written, reopened.phones().get(0).lastContactMillis, "kept across a restart");
            now[0] -= 600_000; // a clock that went back writes nothing and loses nothing
            expect(reopened.noteContact(pin), "a clock that went back counts as long ago: written");
            now[0] += 700_000;
            String id = reopened.phones().get(0).id;
            expect(reopened.unpair(id), "unpaired");
            String file = new String(Files.readAllBytes(new File(new File(dir, "p"), "devices.json").toPath()), StandardCharsets.UTF_8);
            expect(!file.contains("last_contact") && reopened.phones().isEmpty(), "removed with the phone: " + file);
            // An older list, written before this field existed, shows "Not recorded yet" until the phone is next heard from.
            Files.write(new File(new File(dir, "p"), "devices.json").toPath(),
                ("{\"version\":1,\"last_port\":0,\"phones\":[{\"id\":\"x\",\"name\":\"Old\",\"pin\":\"" + pin + "\",\"paired_at\":5}]}\n").getBytes(StandardCharsets.UTF_8));
            PairingStore old = new PairingStore(new File(dir, "p"), clock, new SecureRandom());
            eq(0L, old.phones().get(0).lastContactMillis, "an old pairing has no contact");
            eq("Not recorded yet", HostWording.lastContact(old.phones().get(0).lastContactMillis, now[0], ZoneId.of("UTC"), Locale.ENGLISH), "its words");
            expect(old.noteContact(pin) && old.phones().get(0).lastContactMillis == now[0], "the first contact is recorded at once");
        } });

        check("dashboard polish: staying count, live task capacity, free RAM headroom, and friendly emulator labels", new Body() { @Override public void run() {
            eq("4 of 4 fine", HostWording.stayingCount(4, 4), "all fine");
            eq("3 of 4", HostWording.stayingCount(3, 4), "one off");
            eq("up to 3 at once", HostWording.tasksCapacity(0, 0, 3), "idle capacity");
            eq("up to 3 at once", HostWording.tasksCapacity(null, null, 3), "unreadable task band keeps capacity");
            eq("1 active \u00b7 2 in line \u00b7 up to 3 at once", HostWording.tasksCapacity(1, 2, 3), "active and in-line capacity");
            eq("1 active \u00b7 1 in line \u00b7 up to 1 at once", HostWording.tasksCapacity(1, 1, 1), "one slot, held, a second task in line");
            eq("", HostWording.tasksCapacity(0, 0, 0), "no capacity when unset");
            eq("6.2 GB RAM free", HostWording.freeMemory(6_500_000L), "gigabytes");
            eq("500 MB RAM free", HostWording.freeMemory(512_000L), "megabytes");
            eq("", HostWording.freeMemory(-1L), "unknown memory");
            eq("6.2 GB RAM free", HostWording.verdictCapacity(HostStatus.Kind.READY, 6_500_000L), "shown when ready");
            eq("6.2 GB RAM free", HostWording.verdictCapacity(HostStatus.Kind.WORKING, 6_500_000L), "shown when working");
            eq("", HostWording.verdictCapacity(HostStatus.Kind.ALWAYS_OFF, 6_500_000L), "hidden when problem verdict");
            eq("Alex's Pixel 9", HostWording.phoneDisplayName("Alex's Pixel 9"), "real phone name unchanged");
            eq("", HostWording.phoneModelTag("Alex's Pixel 9"), "real phone has no model tag");
            eq("Unnamed phone", HostWording.phoneDisplayName("  "), "blank phone name falls back");
            eq("Android Emulator", HostWording.phoneDisplayName("sdk_gphone16k"), "sdk_gphone becomes Android Emulator");
            eq("(sdk_gphone16k)", HostWording.phoneModelTag("sdk_gphone16k"), "sdk_gphone keeps muted model tag");
            eq("Android Emulator", HostWording.phoneDisplayName("Android SDK built for x86_64"), "Android SDK built for becomes Android Emulator");
        } });

        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    /** A well-formed pin: 43 URL-safe base64 characters, as Tls.validPin wants. */
    private static String pin() {
        byte[] bytes = new byte[32];
        new SecureRandom().nextBytes(bytes);
        return java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }
}
