package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * Per paired device and per agent default model remembered when the user checks "Use as default for new tasks" in {@link AcpModelSheet}.
 * Scoped to the paired device PIN so switching spare devices starts fresh.
 */
final class AcpModelPrefs {
    private static final String PREFS = "agent_model_default";

    private AcpModelPrefs() { }

    static String model(Context context, String harnessId) {
        if (harnessId == null || harnessId.isEmpty()) return null;
        String stored = prefs(context).getString(prefKey(AcpApp.pin(context), harnessId), "");
        return stored == null || stored.isEmpty() ? null : stored;
    }

    static void remember(Context context, String harnessId, String value) {
        if (harnessId == null || harnessId.isEmpty()) return;
        SharedPreferences.Editor editor = prefs(context).edit();
        String key = prefKey(AcpApp.pin(context), harnessId);
        if (value == null || value.isEmpty()) editor.remove(key);
        else editor.putString(key, value);
        editor.apply();
    }

    static void clear(Context context, String harnessId) {
        if (harnessId == null || harnessId.isEmpty()) return;
        prefs(context).edit().remove(prefKey(AcpApp.pin(context), harnessId)).apply();
    }

    static String prefKey(String pin, String harnessId) {
        String p = pin == null ? "" : Integer.toHexString(pin.hashCode());
        String h = harnessId == null ? "" : harnessId;
        return "model:" + p + ":" + h;
    }

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }
}
