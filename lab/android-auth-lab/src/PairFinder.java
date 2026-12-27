package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * The phone's side of finding the spare device for a typed short code (docs/PHONE_CLIENT.md section 3.1): looks for the mDNS service the Pair
 * screen advertises ({@link PairAdvert#TYPE}) and returns where to knock, as {@link PhoneLink.Target}s. Hints only: anyone on the Wi-Fi can
 * advertise one, so the caller tries at most {@link PhoneLink#MAX_TARGETS} places, one run each, and what proves the device is the exchange
 * that follows, not what was found here. Call it off the main thread; it blocks for up to the time given.
 */
final class PairFinder {
    private PairFinder() {}

    /** After the first service is found, how long to go on looking for others (the real one may be behind a stranger's). */
    private static final long GRACE_MILLIS = 1500, RESOLVE_MILLIS = 3000;

    /** Up to {@code max} places, found within {@code millis}; empty if none. IPv4 addresses only. */
    static List<PhoneLink.Target> find(Context context, long millis, int max) {
        final List<PhoneLink.Target> found = new ArrayList<>();
        NsdManager nsd = (NsdManager) context.getApplicationContext().getSystemService(Context.NSD_SERVICE);
        if (nsd == null) return found;
        final LinkedBlockingQueue<NsdServiceInfo> pending = new LinkedBlockingQueue<>();
        NsdManager.DiscoveryListener discovery = new NsdManager.DiscoveryListener() {
            @Override public void onStartDiscoveryFailed(String type, int error) { }
            @Override public void onStopDiscoveryFailed(String type, int error) { }
            @Override public void onDiscoveryStarted(String type) { }
            @Override public void onDiscoveryStopped(String type) { }
            @Override public void onServiceLost(NsdServiceInfo service) { }
            @Override public void onServiceFound(NsdServiceInfo service) {
                if (service.getServiceType() != null && service.getServiceType().startsWith(PairAdvert.TYPE)) pending.offer(service);
            }
        };
        boolean started = false;
        android.net.wifi.WifiManager.MulticastLock multicast = PairAdvert.acquireMulticast(context, "pba-pair-find"); // Android 11 and 12: see PairAdvert
        try {
            nsd.discoverServices(PairAdvert.TYPE, NsdManager.PROTOCOL_DNS_SD, discovery);
            started = true;
            long end = System.currentTimeMillis() + millis, firstAt = 0;
            while (found.size() < max) {
                long now = System.currentTimeMillis();
                if (now >= end || (firstAt != 0 && now - firstAt >= GRACE_MILLIS)) break;
                NsdServiceInfo next = pending.poll(100, TimeUnit.MILLISECONDS);
                if (next == null) continue;
                PhoneLink.Target target = resolve(nsd, next);
                if (target == null) continue;
                boolean known = false;
                for (PhoneLink.Target t : found) if (t.address.equals(target.address) && t.port == target.port) known = true;
                if (!known) { found.add(target); if (firstAt == 0) firstAt = System.currentTimeMillis(); }
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } catch (RuntimeException refused) {
            // discovery is a convenience: the typed address still works
        } finally {
            if (started) try { nsd.stopServiceDiscovery(discovery); } catch (RuntimeException alreadyStopped) { }
            PairAdvert.releaseMulticast(multicast);
        }
        return found;
    }

    /** One service resolved to an address and port; null if it did not resolve in time or has no IPv4 address. Android resolves one service at a time. */
    private static PhoneLink.Target resolve(NsdManager nsd, NsdServiceInfo service) throws InterruptedException {
        final PhoneLink.Target[] result = {null};
        final CountDownLatch done = new CountDownLatch(1);
        try {
            nsd.resolveService(service, new NsdManager.ResolveListener() {
                @Override public void onResolveFailed(NsdServiceInfo info, int error) { done.countDown(); }
                @Override public void onServiceResolved(NsdServiceInfo info) {
                    InetAddress host = ipv4(info);
                    if (host != null && info.getPort() > 0) result[0] = new PhoneLink.Target(host.getHostAddress(), info.getPort());
                    done.countDown();
                }
            });
        } catch (RuntimeException refused) {
            return null;
        }
        done.await(RESOLVE_MILLIS, TimeUnit.MILLISECONDS);
        return result[0];
    }

    /**
     * The first usable IPv4 address of a resolved service, or null. Where the platform lists every address (getHostAddresses: Android 14, and
     * Android 13 with T extension 7) getHost is only the first, which can be IPv6 on a dual-stack network (critical round of #162 and its
     * fix checks); elsewhere getHost is all there is.
     */
    private static InetAddress ipv4(NsdServiceInfo info) {
        List<InetAddress> all = new ArrayList<>();
        if (hasAddressList()) all.addAll(info.getHostAddresses());
        else if (info.getHost() != null) all.add(info.getHost());
        for (InetAddress address : all) if (address instanceof Inet4Address && !address.isLoopbackAddress()) return address;
        return null;
    }

    /** NsdServiceInfo.getHostAddresses exists: API 34, or API 33 with the T extension at version 7 or later (SdkExtensions, API 30). */
    private static boolean hasAddressList() {
        int sdk = android.os.Build.VERSION.SDK_INT;
        return sdk >= 34 || (sdk == 33 && android.os.ext.SdkExtensions.getExtensionVersion(33) >= 7);
    }
}
