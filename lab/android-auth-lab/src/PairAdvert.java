package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;

/**
 * The spare device's side of finding it for a typed short code (docs/PHONE_CLIENT.md section 3.1): while a pairing offer is open the
 * Pair screen advertises one mDNS service, {@link #TYPE}, whose port is the offer's pairing port, so the phone can look it up from the
 * code alone. The advertisement is a hint and nothing more: the phone believes nothing it says, and what proves the device is the SPAKE2
 * exchange that follows. It names no device and holds no text. Started when the offer opens, stopped when the offer ends or the screen is left.
 * mDNS was dropped for refreshing a paired device's addresses (D52); this is the pairing-time hint, and a typed address replaces it.
 */
final class PairAdvert {
    private PairAdvert() {}

    /** The service type, without the trailing dot Android adds when it reports one. */
    static final String TYPE = "_pba-pair._tcp";
    private static final String NAME = "Sminarium pairing";

    private static NsdManager manager;
    private static NsdManager.RegistrationListener listener;
    private static android.net.wifi.WifiManager.MulticastLock multicast;

    /**
     * A Wi-Fi multicast lock for as long as NSD is in use: NsdManager's documentation asks for one before the NSD module of Android 13 (T
     * extension 7); Android 11 and 12, inside this app's range, filter multicast without it (critical round of #162). Null if the system
     * refuses; released by {@link #releaseMulticast}. Held at most for an offer's five minutes here, and for a few seconds by PairFinder.
     */
    static android.net.wifi.WifiManager.MulticastLock acquireMulticast(Context context, String tag) {
        try {
            android.net.wifi.WifiManager wifi = (android.net.wifi.WifiManager) context.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wifi == null) return null;
            android.net.wifi.WifiManager.MulticastLock lock = wifi.createMulticastLock(tag);
            lock.setReferenceCounted(false);
            lock.acquire();
            return lock;
        } catch (RuntimeException refused) {
            return null;
        }
    }

    static void releaseMulticast(android.net.wifi.WifiManager.MulticastLock lock) {
        if (lock == null) return;
        try { if (lock.isHeld()) lock.release(); } catch (RuntimeException alreadyGone) { }
    }

    /** Advertises {@code pairingPort}; replaces an advertisement still up. A refusal by the system is ignored: the typed address still works. */
    static synchronized void start(Context context, int pairingPort) {
        stop();
        try {
            NsdManager nsd = (NsdManager) context.getApplicationContext().getSystemService(Context.NSD_SERVICE);
            if (nsd == null) return;
            multicast = acquireMulticast(context, "pba-pair-advert");
            NsdServiceInfo info = new NsdServiceInfo();
            info.setServiceName(NAME);
            info.setServiceType(TYPE);
            info.setPort(pairingPort);
            NsdManager.RegistrationListener made = new NsdManager.RegistrationListener() {
                // The system refused the advertisement (asynchronously, after registerService returned): no advertisement, so no multicast
                // lock either. Only this advertisement's: a later one that already replaced it keeps its own (review of #162).
                @Override public void onRegistrationFailed(NsdServiceInfo service, int error) { failed(this); }
                @Override public void onUnregistrationFailed(NsdServiceInfo service, int error) { }
                @Override public void onServiceRegistered(NsdServiceInfo service) { }
                @Override public void onServiceUnregistered(NsdServiceInfo service) { }
            };
            nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, made);
            manager = nsd;
            listener = made;
        } catch (RuntimeException refused) {
            stop();
        }
    }

    /** A registration the system refused: if it is still the current advertisement, its lock is released and nothing is left to stop. */
    static synchronized void failed(NsdManager.RegistrationListener which) {
        if (listener != which) return;
        manager = null;
        listener = null;
        releaseMulticast(multicast);
        multicast = null;
    }

    static synchronized void stop() {
        if (manager != null && listener != null) {
            try { manager.unregisterService(listener); } catch (RuntimeException alreadyGone) { }
        }
        manager = null;
        listener = null;
        releaseMulticast(multicast);
        multicast = null;
    }
}
