package com.vokativ.phoneagent.authlab;

import android.content.Context;

import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Collections;
import java.util.List;

/**
 * Reads the facts of the spare device's dashboard from the app itself, in this process: the service status (AlwaysOn), the pairing list, the accounts cache
 * the job server saves, the ACP broker's sessions and the Linux-mode capability (note 34 section 5.2). Nothing is polled over a network and nothing is
 * stored here; a read that fails leaves its field unknown. Off the main thread: it reads files and may run the Linux capability probe.
 */
final class HostRead {
    private HostRead() { }

    /** @param askedAt when this screen first asked the service to start (the "not running" verdict waits {@link HostStatus#START_WAIT_MILLIS} from it) */
    static HostSnapshot read(Context context, long askedAt) {
        HostSnapshot snapshot = new HostSnapshot();
        long now = System.currentTimeMillis();
        snapshot.now = now;
        snapshot.device = PhoneGateway.homeDeviceName(context);
        HostStatus.Facts facts = snapshot.facts;
        facts.alwaysOn = AlwaysOn.isEnabled();
        facts.sessionRunning = AgentService.sessionRunning();
        facts.foreground = AlwaysOn.foreground;
        facts.serverReady = JobSessions.running();
        facts.startRefused = AlwaysOn.startRefused;
        facts.serverFailed = AlwaysOn.serverFailed;
        facts.waitedMillis = Math.max(0, now - askedAt);
        JSONObject status = AlwaysOn.status(context);
        snapshot.autostartSuspected = status.optBoolean("boot_start_missed_suspected", false);
        JSONObject limits = status.optJSONObject("limits");
        if (limits != null) {
            facts.backgroundRestricted = limits.optBoolean("background_restricted", false);
            facts.lowPowerStandby = limits.isNull("low_power_standby") ? null : Boolean.valueOf(limits.optBoolean("low_power_standby", false));
            facts.notificationsEnabled = limits.isNull("notifications_enabled") ? null : Boolean.valueOf(limits.optBoolean("notifications_enabled", true));
            snapshot.lockSecure = limits.optBoolean("device_secure", false);
        }
        JSONObject battery = status.optJSONObject("battery");
        if (battery != null) {
            facts.battery = battery.isNull("level") ? null : Integer.valueOf(battery.optInt("level"));
            facts.charging = battery.isNull("charging") ? null : Boolean.valueOf(battery.optBoolean("charging"));
        }
        String id = AgentService.currentId();
        facts.checkingSignIn = HostStatus.isSignInCheck(id);
        if (id != null) {
            String harness = AgentService.currentHarnessKey();
            snapshot.workingAgent = harness == null ? null : AcpWording.harnessName(harness);
            snapshot.workingSince = AgentService.currentStartMillis();
        }

        try {
            snapshot.phones = phones(context);
        } catch (IOException unreadable) {
            snapshot.phonesReadable = false;
        }
        snapshot.signIns = HostSnapshot.signInRows(accountsText(context));
        for (java.util.Iterator<HostSnapshot.SignInRow> rows = snapshot.signIns.iterator(); rows.hasNext(); ) if (!ModuleStore.onDevice(context, rows.next().harness)) rows.remove();

        LinuxCapability.State capability = LinuxMode.capability(context).state();
        AgentdEnrollment enrollment = PhoneGateway.enrollment(context);
        snapshot.linuxSupported = HostStatus.showLinuxRow(capability);
        snapshot.linuxEnrolled = enrollment.enrolled();
        int[] linux = snapshot.linuxEnrolled ? HostTasks.linuxCounts(enrollment.token(), AgentdEnrollment.PORT) : null;
        snapshot.band = HostTasks.band(JobSessions.acpSnapshots(), HostStatus.isJob(id), linux);
        snapshot.maxTasks = TaskLimit.effective(context);
        snapshot.freeMemKb = TaskLimit.freeKb();
        return snapshot.finish();
    }

    /** The paired phones: from the running listener's store, else from the saved list (Always on is off and nothing has started the listener). */
    static List<PairingStore.Phone> phones(Context context) throws IOException {
        return PhoneGateway.pairingStore(context).phones();
    }

    /** Unpairs one phone by its id: through the listener (it cuts that phone's connections) when it runs, else through the shared store the listener will start with. */
    static boolean unpair(Context context, String phoneId) throws IOException {
        PhoneListener listener = PhoneGateway.listener();
        if (listener != null) return listener.unpair(phoneId);
        return PhoneGateway.pairingStore(context).unpair(phoneId);
    }

    /** The accounts cache's text, or null when the job server has never saved one. A file that cannot be read gives text that does not parse (unreadable). */
    private static String accountsText(Context context) {
        File file = new File(new File(context.getFilesDir(), "jobserver"), "accounts.json");
        if (!file.isFile()) return null;
        try {
            if (file.length() > 64 * 1024) return "{";
            return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
        } catch (IOException unreadable) {
            return "{";
        }
    }
}
