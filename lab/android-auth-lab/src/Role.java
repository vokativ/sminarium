package com.vokativ.phoneagent.authlab;

import android.content.Context;

/**
 * The first-run role keys (FirstRunActivity: "My agent device" or "My phone"), kept in one place so that screens other than
 * FirstRunActivity can read and clear them.
 */
final class Role {
    private Role() {}

    static final String PREFS = "phone_client", ROLE = "role", STEP = "step", ROLE_DEVICE = "device", ROLE_PHONE = "phone";

    /** True when the saved first-run role is the phone role (never auto-start host servers). */
    static boolean isPhone(Context context) {
        try {
            return ROLE_PHONE.equals(context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(ROLE, null));
        } catch (RuntimeException unreadable) {
            return false; // direct boot before first unlock: device-protected AlwaysOn handles lock state
        }
    }

    /** Forget the role and the first-run step: the next launch asks again. */
    static void forget(Context context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().remove(ROLE).remove(STEP).apply();
    }
}
