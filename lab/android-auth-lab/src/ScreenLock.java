package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.admin.DevicePolicyManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.hardware.biometrics.BiometricManager;
import android.provider.Settings;

/**
 * The direct "Set a screen lock" screen, shared by the first run's lock step and the dashboard's Screen lock row. The enroll action with device credentials
 * only (no biometrics: a tablet may have no sensor) opens Android's own choose-a-lock page; where it is missing, the set-new-password action, then the
 * security page. No maker's own component is named: only the three actions Android defines.
 */
final class ScreenLock {
    private ScreenLock() { }

    /** Opens the first of the three screens this device has; false when it has none (the caller says where to look). */
    static boolean open(Activity activity) {
        Intent enroll = new Intent(Settings.ACTION_BIOMETRIC_ENROLL)
            .putExtra(Settings.EXTRA_BIOMETRIC_AUTHENTICATORS_ALLOWED, BiometricManager.Authenticators.DEVICE_CREDENTIAL);
        Intent[] ways = {enroll, new Intent(DevicePolicyManager.ACTION_SET_NEW_PASSWORD), new Intent(Settings.ACTION_SECURITY_SETTINGS)};
        for (Intent way : ways) {
            try {
                activity.startActivity(way);
                return true;
            } catch (ActivityNotFoundException | SecurityException next) {
                // this device has no screen for that action: try the next, broader one
            }
        }
        return false;
    }
}
