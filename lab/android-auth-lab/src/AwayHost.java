package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.Arrays;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "Away from home" on the spare device (owner, 20 November 2026, #141 R7-05 to R7-08): what this device can read about its own Tailscale, and the card of the
 * dashboard. The card says in one line where Tailscale stands here (not installed, installed but off, on), shows the address and the name Tailscale gave this device
 * ({@code pixel-tablet.tail1234.ts.net}, Tailscale's default device name) and whether Tailscale's battery setting is Unrestricted, and offers two things: How it works
 * (the guide, {@link AwayHostGuide}, which explains before it hands over to the Tailscale app) and Open Tailscale. The lab scenes {@code away_none},
 * {@code away_off}, {@code away_on}, {@code away_limited} (HostActivity's {@code scene}) draw each state without a Tailscale.
 */
final class AwayHost {
    private AwayHost() { }

    static final String SCENE_NONE = "away_none", SCENE_OFF = "away_off", SCENE_ON = "away_on", SCENE_LIMITED = "away_limited";
    static final java.util.List<String> SCENES = Arrays.asList(SCENE_NONE, SCENE_OFF, SCENE_ON, SCENE_LIMITED);

    private static final long NAME_FRESH_MILLIS = 60_000;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static String namedAddress, name;
    private static long namedAt;

    /**
     * The lab scene this card draws, or null for the real device: any scene of the dashboard (HostScenes) is made up, so its Tailscale is made up too ("wrong" is a
     * device with none, the others have it on, as the earlier scenes had an address that looked like Tailscale's); the four away scenes name a state.
     */
    private static String lab(String scene) {
        if (scene == null) return null;
        if (SCENES.contains(scene)) return scene;
        return "wrong".equals(scene) ? SCENE_NONE : SCENE_ON;
    }

    /** This device's own Tailscale: from Android, or made up for a lab scene. */
    static TailscaleState state(Context context, String scene) {
        scene = lab(scene);
        if (scene == null) return AndroidNetwork.tailscale(context);
        if (SCENE_NONE.equals(scene)) return TailscaleState.read(false, java.util.Collections.<TailscaleState.Vpn>emptyList());
        if (SCENE_OFF.equals(scene)) return TailscaleState.read(true, java.util.Collections.<TailscaleState.Vpn>emptyList());
        return TailscaleState.read(true, Arrays.asList(new TailscaleState.Vpn(Arrays.asList("100.101.2.3"), Arrays.asList(MagicDns.RESOLVER), "tail1234.ts.net")));
    }

    /** True if Android's battery setting for Tailscale is Unrestricted (the app is on its allow list); no permission is needed to ask. False if Tailscale is not installed. */
    static boolean unrestricted(Context context, String scene) {
        scene = lab(scene);
        if (scene != null) return SCENE_ON.equals(scene);
        PowerManager power = context.getSystemService(PowerManager.class);
        return power != null && power.isIgnoringBatteryOptimizations(AwaySetup.TAILSCALE_PACKAGE);
    }

    /** What the screen does with a name that arrives later. */
    interface Named {
        void name(String fullName);
    }

    /**
     * The name Tailscale gave this device, asked of Tailscale's own resolver ({@link MagicDns}) for this device's own address, on a worker; {@code done} runs on the main
     * thread with the name, or not at all if there is none (MagicDNS off, no answer). A name read in the last minute is not asked again. [INFERENCE: needs MagicDNS
     * answering reverse lookups; not run against a real tailnet.]
     */
    static void lookUpName(final TailscaleState state, String scene, final Named done) {
        if (state.presence != TailscaleState.Presence.CONNECTED || state.address == null) return;
        // Always later, on the main thread: a screen that redraws itself when a name arrives must not be redrawn from inside its own redraw.
        scene = lab(scene);
        if (scene != null) {
            if (SCENE_ON.equals(scene) || SCENE_LIMITED.equals(scene)) MAIN.post(new Runnable() { @Override public void run() { done.name("pixel-tablet.tail1234.ts.net"); } });
            return;
        }
        synchronized (AwayHost.class) {
            if (name != null && state.address.equals(namedAddress) && System.currentTimeMillis() - namedAt < NAME_FRESH_MILLIS) {
                final String known = name;
                MAIN.post(new Runnable() { @Override public void run() { done.name(known); } });
                return;
            }
        }
        final String address = state.address;
        WORKER.submit(new Runnable() { @Override public void run() {
            final MagicDns.Reply reply = MagicDns.reverse(MagicDns.RESOLVER, MagicDns.PORT, address, MagicDns.TIMEOUT_MILLIS);
            if (reply.name == null) return;
            synchronized (AwayHost.class) { namedAddress = address; name = reply.name; namedAt = System.currentTimeMillis(); }
            MAIN.post(new Runnable() { @Override public void run() { done.name(reply.name); } });
        } });
    }

    /** The app info page of Tailscale (its Battery row is there). False if this Android has no such page. */
    static boolean openTailscaleSettings(Activity activity) {
        try {
            activity.startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + AwaySetup.TAILSCALE_PACKAGE)));
            return true;
        } catch (ActivityNotFoundException none) {
            return false;
        }
    }

    /** Puts the Away card's content into {@code card} (the section the dashboard made): the state, what it is for, the details, How it works and Open Tailscale. */
    static void fill(final Activity activity, LinearLayout card, final String scene) {
        TailscaleState state = state(activity, scene);
        boolean installed = state.presence != TailscaleState.Presence.NOT_INSTALLED;
        String headline = state.presence == TailscaleState.Presence.CONNECTED ? AwayWording.CARD_ON : installed ? AwayWording.CARD_OFF : AwayWording.CARD_NOT_INSTALLED;
        card.addView(AwayGuideViews.text(activity, headline, Ui.SP_BODY, Ui.TEXT), Ui.wide(activity, 6));
        card.addView(AwayGuideViews.text(activity, AwayWording.CARD_WHY, Ui.SP_SECONDARY, Ui.MUTED), Ui.wide(activity, 4));
        if (state.presence == TailscaleState.Presence.CONNECTED) {
            final TextView nameLine = AwayGuideViews.text(activity, state.address == null ? "" : AwayWording.ownAddress(state.address), Ui.SP_SECONDARY, Ui.TEXT);
            card.addView(nameLine, Ui.wide(activity, 8));
            final String address = state.address == null ? "" : AwayWording.ownAddress(state.address);
            lookUpName(state, scene, new Named() { @Override public void name(String fullName) { nameLine.setText(Ui.marked(AwayWording.ownName(fullName) + (address.isEmpty() ? "" : AwayWording.LINE + address))); } });
            card.addView(AwayGuideViews.text(activity, unrestricted(activity, scene) ? AwayWording.BATTERY_UNRESTRICTED : AwayWording.BATTERY_LIMITED, Ui.SP_SECONDARY, Ui.TEXT), Ui.wide(activity, 4));
        }
        card.addView(Ui.button(activity, Ui.Kind.TONAL, installed ? AwayWording.CARD_HOW : AwayWording.CARD_SET_UP, new View.OnClickListener() {
            @Override public void onClick(View view) { activity.startActivity(AwayHostGuide.intent(activity, scene)); }
        }), Ui.wide(activity, 10));
        if (installed) {
            card.addView(Ui.button(activity, Ui.Kind.OUTLINE, AwayWording.OPEN_TAILSCALE, new View.OnClickListener() {
                @Override public void onClick(View view) { AwayViews.openTailscale(activity); }
            }), Ui.wide(activity, 6));
        }
    }
}
