package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * LAB ONLY. The states of the spare device's dashboard, made up, for screenshots and the screen tests (note 34 wireframes W1 to W5): started with
 * {@code am start -n .../.HostActivity --es scene <name>}. HostActivity is exported to adb only (the DUMP permission, as PhoneActivity), so no other app can
 * start it with a scene. A scene replaces what {@link HostRead} would read; its buttons still do their real work, except that nothing is saved.
 * Never reached from the launcher.
 */
final class HostScenes {
    private HostScenes() { }

    static final List<String> NAMES = Arrays.asList("idle", "working", "checking", "waiting", "always_off", "limited", "lps", "notifications_off", "battery_low",
        "no_phone", "no_phone_after", "no_signin", "refused", "not_running", "starting", "unreadable", "linux", "wrong", "tasks",
        AwayHost.SCENE_NONE, AwayHost.SCENE_OFF, AwayHost.SCENE_ON, AwayHost.SCENE_LIMITED);

    /** The scene {@code name}, or null for an unknown name. {@code now} is the clock the times are measured from. */
    static HostSnapshot make(String name, long now) {
        if (!NAMES.contains(name)) return null;
        HostSnapshot s = new HostSnapshot();
        s.now = now;
        s.device = "Pixel Tablet";
        HostStatus.Facts f = s.facts;
        f.alwaysOn = true; f.foreground = true; f.serverReady = true;
        f.notificationsEnabled = true; f.lowPowerStandby = false; f.battery = 82; f.charging = true;
        s.lockSecure = true;
        s.phones = new ArrayList<>(Arrays.asList(phone("a", "Daily phone", now - 2 * 60_000L),
                phone("b", "sdk_gphone64_x86_64", now - 3 * 86_400_000L - 5 * 3_600_000L)));
        s.signIns = rows("signed_in", "signed_in", "agy", "signed_out", "signed_out", "signed_out");
        s.band = new HostTasks.Band(0, 0, 0, 0, 0, 5, false); // five finished tasks, as on the phone in the owner review (#141 R7-02)
        s.maxTasks = 3;
        s.freeMemKb = 6_500_000L;
        switch (name) {
            case "working":
                f.sessionRunning = true; s.workingAgent = "Claude Code"; s.workingSince = now - 20 * 60_000L;
                s.band = new HostTasks.Band(0, 1, 0, 1, 0, 5, false);
                break;
            case "checking":
                f.sessionRunning = true; f.checkingSignIn = true; s.workingAgent = "Codex"; s.workingSince = now;
                break;
            case "waiting":
                s.band = new HostTasks.Band(1, 1, 2, 2, 0, 5, false); // the task that waits for approval holds its slot beside the working one: both slots of 2 are taken, two more are in line
                s.maxTasks = 2;
                f.sessionRunning = true; s.workingAgent = "Codex"; s.workingSince = now - 5 * 60_000L;
                break;
            case "always_off": f.alwaysOn = false; f.foreground = false; break;
            case "limited": f.backgroundRestricted = true; break;
            case "lps": f.lowPowerStandby = true; break;
            case "notifications_off": f.notificationsEnabled = false; break;
            case "battery_low": f.battery = 14; f.charging = false; break;
            case "no_phone":
                s.phones = new ArrayList<>();
                break;
            case "no_phone_after":
                s.phones = new ArrayList<>(); s.unpairedLast = true;
                break;
            case "no_signin": s.signIns = rows("signed_out", "signed_out", "signed_out", "signed_out", "signed_out", "signed_out"); break;
            case "refused": f.startRefused = true; break;
            case "not_running": f.foreground = false; f.waitedMillis = 60_000; break;
            case "starting": f.foreground = false; f.waitedMillis = 1_000; break;
            case "unreadable":
                s.signIns = new ArrayList<>();
                for (LoginFlows.Flow flow : LoginFlows.TABLE) s.signIns.add(new HostSnapshot.SignInRow(flow.harness, AcpWording.harnessName(flow.harness), HostStatus.SignIn.UNREADABLE, null));
                s.band = new HostTasks.Band(null, null, null, null, null, null, false);
                s.freeMemKb = -1;
                break;
            case "linux":
                s.linuxSupported = true; s.linuxEnrolled = true;
                s.band = new HostTasks.Band(0, 2, 1, 2, 0, 5, true);
                s.maxTasks = 2;
                break;
            case "tasks": // every tile of the Tasks card with a number
                s.band = new HostTasks.Band(2, 1, 2, 3, 1, 5, false); // two tasks wait for approval and one works: all 3 slots are held, two are in line
                f.sessionRunning = true; s.workingAgent = "Codex"; s.workingSince = now - 12 * 60_000L;
                break;
            case "wrong": // W2: a spare phone, Android is limiting the app
                s.device = "Galaxy A52";
                f.backgroundRestricted = true; f.battery = 41; f.charging = false;
                s.phones = new ArrayList<>(Arrays.asList(phone("a", "Daily phone", now - 26 * 3_600_000L)));
                s.signIns = rows("signed_out", "signed_in", "signed_out", "signed_out", "signed_out", "signed_out");
                break;
            default: break;
        }
        return s.finish();
    }

    private static PairingStore.Phone phone(String id, String name, long contact) {
        return new PairingStore.Phone(id, name, "pin-" + id, contact - 86_400_000L, contact);
    }

    /** One row per agent of {@link LoginFlows#TABLE} in order: codex, claude, agy, pi, omp, vibe; {@code agy} as a state means "unknown, checked" (not confirmed yet). */
    private static List<HostSnapshot.SignInRow> rows(String... states) {
        List<HostSnapshot.SignInRow> out = new ArrayList<>();
        int i = 0;
        for (LoginFlows.Flow flow : LoginFlows.TABLE) {
            String state = states[i++];
            boolean checked = !"signed_out".equals(state);
            out.add(new HostSnapshot.SignInRow(flow.harness, AcpWording.harnessName(flow.harness),
                HostStatus.signIn(true, flow.harness, "agy".equals(state) ? "unknown" : state, checked), checked ? Double.valueOf(System.currentTimeMillis() / 1000.0 - 120) : null));
        }
        return out;
    }
}
