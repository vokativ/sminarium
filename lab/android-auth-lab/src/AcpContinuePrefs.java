package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * What this phone remembers about "Continue in the Claude app" (docs/ACP.md 6.10), per paired device: whether new Claude tasks start with it on (the default: on, owner, 24 November 2026),
 * and whether the one-time explanation of what it sends was shown. Another spare device starts from the default again, and shows the explanation again, because the conversation goes
 * to Claude from that device.
 */
final class AcpContinuePrefs {
    private AcpContinuePrefs() { }

    /** True when a new task of an agent that has a native app is made with Continue switched on (the default). */
    static boolean on(Context context) { return prefs(context).getBoolean(key(context, "on"), true); }

    static void remember(Context context, boolean on) { prefs(context).edit().putBoolean(key(context, "on"), on).apply(); }

    /** True once the user has seen the explanation for this device and chosen. A task is never made with Continue on before that. */
    static boolean explained(Context context) { return prefs(context).getBoolean(key(context, "explained"), false); }

    static void markExplained(Context context) { prefs(context).edit().putBoolean(key(context, "explained"), true).apply(); }

    /** The agents of the host's harness list that can hand a task to their own app (the host says so: {@code continue_native}). */
    static boolean applies(java.util.Map<String, Object> harness) { return AcpValues.bool(harness, "continue_native", false); }

    private static SharedPreferences prefs(Context context) { return context.getApplicationContext().getSharedPreferences("continue_native", Context.MODE_PRIVATE); }

    private static String key(Context context, String what) {
        String pin = AcpApp.pin(context);
        return what + ":" + (pin == null ? "" : Integer.toHexString(pin.hashCode()));
    }
}
