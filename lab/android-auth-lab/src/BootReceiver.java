package com.vokativ.phoneagent.authlab;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.UserManager;

/**
 * Brings the service back after a restart or an app update when Always on is on. Direct-boot aware: it runs before the
 * first unlock, so it touches only device-protected storage and system services (AlwaysOn.init already read the flag).
 *
 * LOCKED_BOOT_COMPLETED: if the phone has a screen lock and is still locked, shows "Unlock to start Sminarium".
 * BOOT_COMPLETED (sent after the first unlock) and MY_PACKAGE_REPLACED: removes that notice and starts the service,
 * inside onReceive (a receiver may start a foreground service only while it runs). Android can send these more than
 * once, or again after a force-stop; starting twice is harmless, and a start Android refuses turns into the "Your agent
 * is stopped" notice (AlwaysOn.startIfEnabled).
 */
public final class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        try {
            String action = intent.getAction();
            if (action == null) return;
            AlwaysOn.logEvent("receiver", action);
            if (Intent.ACTION_LOCKED_BOOT_COMPLETED.equals(action)) {
                if (AlwaysOn.isEnabled() && !context.getSystemService(UserManager.class).isUserUnlocked()) AlwaysOn.postUnlockNotice(context);
            } else if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
                AlwaysOn.cancelNotices(context);
                if (!Role.isPhone(context)) AlwaysOn.startIfEnabled(context, Intent.ACTION_BOOT_COMPLETED.equals(action) ? "boot" : "update");
            }
        } catch (Throwable ignored) { } // a receiver must not crash the app at boot; the next open recovers
    }
}
