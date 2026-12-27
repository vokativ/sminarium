package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.SharedPreferences;

/** What this phone remembers about Mistral Vibe's way of working ({@link AcpVibeMode}), per paired device: another spare device starts from the default again. */
final class AcpVibePrefs {
    private AcpVibePrefs() { }

    /** True when Vibe gets wide permission on this device (the default). */
    static boolean withoutAsking(Context context) { return prefs(context).getBoolean(key(context, "without"), true); }

    /** Remembers the choice for the device with {@code pin} (null: none paired), the one the choice was made for, never the device that happens to be paired when this runs. */
    static void remember(Context context, String pin, boolean wide) { prefs(context).edit().putBoolean(key(pin, "without"), wide).apply(); }

    /** The mode a new Vibe task is created in, as the create body's {@code mode} config. */
    static String startMode(Context context) { return withoutAsking(context) ? AcpVibeMode.WIDE : AcpVibeMode.ASK; }

    private static SharedPreferences prefs(Context context) { return context.getApplicationContext().getSharedPreferences("vibe_mode", Context.MODE_PRIVATE); }

    private static String key(Context context, String what) { return key(AcpApp.pin(context), what); }

    private static String key(String pin, String what) { return what + ":" + (pin == null ? "" : Integer.toHexString(pin.hashCode())); }
}
