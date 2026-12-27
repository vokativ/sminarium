package com.vokativ.phoneagent.authlab;

/**
 * What the spare device's dashboard decides from facts (docs/flow-research/34-home-and-host-dashboard.md section 5.2): the verdict line and its
 * one fix, the Always on row's state, the honest state of each sign-in, and whether the Linux row is drawn. Plain Java, no Android and no wording:
 * HostActivity reads the facts, this class decides, {@link HostWording} says it. Tested on the workstation (tests/HostStatusCheck.java).
 */
final class HostStatus {
    private HostStatus() { }

    /** Below this battery level, unplugged, the verdict says so (the phone's home uses the same 20 %). */
    static final int LOW_BATTERY_PERCENT = 20;
    /** How long a start may take before the dashboard calls the service "not running" and offers Start. */
    static final long START_WAIT_MILLIS = 15_000;

    /** The one thing the verdict's filled button does; NONE: no button (a quiet screen is the message). */
    enum Fix { NONE, TURN_ON, START, APP_SETTINGS, BATTERY_SETTINGS, NOTIFICATION_SETTINGS, PAIR }

    /** The sentence the verdict says, by priority (see {@link #verdict}). */
    enum Kind {
        ANDROID_LIMITING, LOW_POWER_STANDBY, START_REFUSED, NOT_RUNNING, ALWAYS_OFF, WAITING, CHECKING_SIGN_IN, WORKING, NOTIFICATIONS_OFF,
        BATTERY_LOW, NO_PHONE, NOTHING_SIGNED_IN, STARTING, READY
    }

    /** The Always on row: off, starting, ready, working, start refused, or not running at all (which offers Start). */
    enum AlwaysOnState { OFF, STARTING, READY, WORKING, REFUSED, NOT_RUNNING }

    /** One verdict: the sentence, whether it is a problem (an amber mark, not a green one), and its fix. */
    static final class Verdict {
        final Kind kind;
        final Fix fix;

        Verdict(Kind kind, Fix fix) { this.kind = kind; this.fix = fix; }

        boolean problem() {
            switch (kind) {
                case READY: case WORKING: case CHECKING_SIGN_IN: case STARTING: return false;
                default: return true;
            }
        }
    }

    /** Everything the verdict reads. A null Integer or Boolean is "could not be read". */
    static final class Facts {
        boolean alwaysOn;              // the user's switch
        boolean sessionRunning;        // the service is up for a task, a job or a sign-in check
        boolean foreground;            // the service reached the foreground
        boolean serverReady;           // the job server is bound
        boolean startRefused;          // Android refused the foreground start
        boolean serverFailed;          // the job server could not bind
        long waitedMillis;             // since this screen (or the switch) asked for the start
        boolean backgroundRestricted;  // Android limits the app in the background
        Boolean lowPowerStandby;       // Low Power Standby pauses the app (null: below Android 13, or unreadable)
        Boolean notificationsEnabled;
        Integer battery;               // percent
        Boolean charging;
        int phones;                    // paired phones
        Integer signedIn;              // agents confirmed or not confirmed yet; null: the cache could not be read
        Integer needsYou, working, inLine; // the task band; null: unknown, never zero
        boolean checkingSignIn;        // the running session is a sign-in or its status check, not a task
    }

    /** The state of the Always on row (note 34 5.2: starting, ready, working, stopped, start refused, not running). "Stopped" is {@link AlwaysOnState#OFF}. */
    static AlwaysOnState alwaysOnState(Facts f) {
        if (!f.alwaysOn) return f.sessionRunning ? AlwaysOnState.WORKING : AlwaysOnState.OFF; // a running task keeps the service up with the switch off
        if (f.startRefused || (f.serverFailed && !f.serverReady)) return AlwaysOnState.REFUSED;
        if (!f.foreground) return f.waitedMillis > START_WAIT_MILLIS ? AlwaysOnState.NOT_RUNNING : AlwaysOnState.STARTING;
        if (f.sessionRunning) return AlwaysOnState.WORKING;
        return f.serverReady ? AlwaysOnState.READY : AlwaysOnState.STARTING;
    }

    /**
     * The verdict, the first that holds. What stops work comes first (Android's limits, then a service that is not up, then Always on off), then what
     * waits for you, then what is going on, then the rest. The other problems still show in their own rows.
     * 1 Android limits the app, 2 Low Power Standby, 3 start refused or not running, 4 Always on off, 5 a task needs you, 6 a sign-in check runs,
     * 7 a task works, 8 notifications off, 9 battery under 20 % unplugged, 10 no phone paired, 11 nothing signed in, 12 starting, 13 ready.
     */
    static Verdict verdict(Facts f) {
        AlwaysOnState service = alwaysOnState(f);
        if (f.backgroundRestricted) return new Verdict(Kind.ANDROID_LIMITING, Fix.APP_SETTINGS);
        if (Boolean.TRUE.equals(f.lowPowerStandby)) return new Verdict(Kind.LOW_POWER_STANDBY, Fix.BATTERY_SETTINGS);
        if (service == AlwaysOnState.REFUSED) return new Verdict(Kind.START_REFUSED, Fix.START);
        if (service == AlwaysOnState.NOT_RUNNING) return new Verdict(Kind.NOT_RUNNING, Fix.START);
        if (service == AlwaysOnState.OFF) return new Verdict(Kind.ALWAYS_OFF, Fix.TURN_ON);
        if (f.needsYou != null && f.needsYou > 0) return new Verdict(Kind.WAITING, Fix.NONE);
        if (f.checkingSignIn) return new Verdict(Kind.CHECKING_SIGN_IN, Fix.NONE);
        if (f.sessionRunning || (f.working != null && f.working > 0)) return new Verdict(Kind.WORKING, Fix.NONE);
        if (Boolean.FALSE.equals(f.notificationsEnabled)) return new Verdict(Kind.NOTIFICATIONS_OFF, Fix.NOTIFICATION_SETTINGS);
        if (batteryLow(f.battery, f.charging)) return new Verdict(Kind.BATTERY_LOW, Fix.NONE);
        if (f.phones == 0) return new Verdict(Kind.NO_PHONE, Fix.PAIR);
        if (f.signedIn != null && f.signedIn == 0) return new Verdict(Kind.NOTHING_SIGNED_IN, Fix.NONE);
        if (service == AlwaysOnState.STARTING) return new Verdict(Kind.STARTING, Fix.NONE);
        return new Verdict(Kind.READY, Fix.NONE);
    }

    /** Below 20 % and not on a charger. An unreadable level or charger is not a warning. */
    static boolean batteryLow(Integer level, Boolean charging) {
        return level != null && level < LOW_BATTERY_PERCENT && Boolean.FALSE.equals(charging);
    }

    // --- the running session: a task, a one-shot job, or a sign-in check -------------------------------------------------------------

    /**
     * True when the session the service is for is a sign-in or its status check (SessionRunner's id ends in the action: {@code <time>-<harness>-login} or
     * {@code -status}); the service notice says "&lt;agent&gt; is working" for those too, so the verdict must say "Checking a sign-in" instead.
     */
    static boolean isSignInCheck(String sessionId) {
        return sessionId != null && (sessionId.endsWith("-login") || sessionId.endsWith("-status"));
    }

    /** A one-shot job of the job API ({@code <time>-<harness>-job-<id>}): counted as one task working. An ACP session's id is {@code acp-<id>}. */
    static boolean isJob(String sessionId) { return sessionId != null && sessionId.contains("-job-"); }

    // --- sign-ins ----------------------------------------------------------------------------------------------------------------------

    /** The honest state of one agent's sign-in on this device. */
    enum SignIn { CONFIRMED, NOT_CONFIRMED, NOT_SIGNED_IN, UNREADABLE }

    /**
     * From the device's cache entry (state, whether it has a check time). Confirmed: a status check or a task proved it. Not confirmed yet: signed in but
     * nothing could prove it (Antigravity has no status command: {@link SignInProof}), or the state is unknown after a check. Not signed in: signed out, or never
     * checked. Unreadable: the cache itself could not be read ({@code readable} false).
     */
    static SignIn signIn(boolean readable, String harness, String state, boolean hasChecked) {
        if (!readable) return SignIn.UNREADABLE;
        if ("signed_in".equals(state)) return SignIn.CONFIRMED;
        if (SignInProof.worked(harness, state, hasChecked)) return SignIn.NOT_CONFIRMED;
        if ("unknown".equals(state) && hasChecked) return SignIn.NOT_CONFIRMED;
        return SignIn.NOT_SIGNED_IN;
    }

    // --- Settings and about ------------------------------------------------------------------------------------------------------

    /**
     * The Linux-mode row is drawn only where the device supports it: the app's own capability check (Android 15 or later and AVF, never a brand), and
     * only for the answer SUPPORTED. UNSUPPORTED and UNKNOWN draw nothing (owner, 13 November 2026).
     */
    static boolean showLinuxRow(LinuxCapability.State capability) { return capability == LinuxCapability.State.SUPPORTED; }

    /**
     * Whether the dashboard says anything about Linux mode in its task band and sign-in list: on a supported device, or when this app is enrolled with
     * an agentd anyway. A device that can have none says nothing.
     */
    static boolean mentionLinux(LinuxCapability.State capability, boolean enrolled) { return enrolled || showLinuxRow(capability); }
}
