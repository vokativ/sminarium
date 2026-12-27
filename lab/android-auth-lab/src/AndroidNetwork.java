package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.net.ConnectivityManager;
import android.content.pm.PackageManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.List;

/**
 * The phone's network as the away test needs it ({@link AwaySetup.Network}), read from Android's ConnectivityManager (the manifest already
 * holds ACCESS_NETWORK_STATE). A VPN network is left out of the list: with Tailscale on, the VPN network is the active one, and the networks
 * underneath it are what tell whether this phone is on Wi-Fi. A Wi-Fi network is listed whether or not it has the INTERNET capability (a
 * Wi-Fi network that reaches only the home LAN is still Wi-Fi); only a cellular network with INTERNET counts as mobile data. Each network also
 * says whether Android has validated it (NET_CAPABILITY_VALIDATED, API 23: the system probed it and found real internet access, which a captive
 * portal or a Wi-Fi with no route out does not have); the failure wording uses that to tell "the device is not answering" from "this phone is offline".
 * A phone whose only connection is Ethernet or tethering over USB has no listed network, so it reads as offline; that is not a case this app plans for.
 *
 * {@link #changes} counts every time a Wi-Fi or cellular network appears or goes, from two callbacks (one each, never one object twice)
 * registered when this object is made (the app's one link makes it, long before a test), so a Wi-Fi network that came and went during the test's
 * request is seen, which two snapshots could miss. {@link #observing} says whether both registrations worked; the test refuses to count without it. [INFERENCE: not run on a device yet; the review of 28 October 2026 notes Android documents getAllNetworks as a snapshot.]
 */
final class AndroidNetwork implements AwaySetup.Network {
    private final ConnectivityManager connectivity;
    private final NetworkWatch watch;
    private final PackageManager packages;

    AndroidNetwork(final Context context) {
        packages = context.getPackageManager();
        connectivity = context.getSystemService(ConnectivityManager.class);
        if (connectivity == null) {
            watch = new NetworkWatch(unavailable(), unavailable());
            return;
        }
        // Two callbacks, one per registration: Android's contract is one registration per callback object.
        final NetworkWatch[] made = new NetworkWatch[1];
        final ConnectivityManager.NetworkCallback wifiCallback = new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network network) { if (made[0] != null) made[0].event(); }

            @Override public void onLost(Network network) { if (made[0] != null) made[0].event(); }
        };
        final ConnectivityManager.NetworkCallback cellularCallback = new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network network) { if (made[0] != null) made[0].event(); }

            @Override public void onLost(Network network) { if (made[0] != null) made[0].event(); }
        };
        watch = new NetworkWatch(
            new NetworkWatch.Registration() { @Override public void register() {
                connectivity.registerNetworkCallback(new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET).addTransportType(NetworkCapabilities.TRANSPORT_BLUETOOTH).build(), wifiCallback); // a wired LAN is watched with Wi-Fi: either can reach the home address directly
            } },
            new NetworkWatch.Registration() { @Override public void register() {
                connectivity.registerNetworkCallback(new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR).build(), cellularCallback);
            } });
        made[0] = watch;
    }

    private static NetworkWatch.Registration unavailable() {
        return new NetworkWatch.Registration() { @Override public void register() { throw new IllegalStateException("no ConnectivityManager"); } };
    }

    @Override public long changes() { return watch.changes(); }

    /** False if either callback could not be registered: the change counter then cannot vouch for anything. */
    @Override public boolean observing() { return watch.ready(); }

    /**
     * Tailscale on this device (R6-48): is its app installed (the manifest's {@code queries} names the package), and does a VPN network carry a Tailscale
     * address ({@link TailscaleState}). Every VPN is read, whichever app owns it, because Android does not say which app owns a VPN; the rules in
     * {@link TailscaleState} decide what looks like Tailscale. [INFERENCE: not run against a real Tailscale in this session.]
     */
    @Override public TailscaleState tailscale() { return tailscale(packages, connectivity); }

    /** The same read without the watching the object does (the spare device's card needs only this). */
    static TailscaleState tailscale(Context context) { return tailscale(context.getPackageManager(), context.getSystemService(ConnectivityManager.class)); }

    @SuppressWarnings("deprecation") // getAllNetworks, as in networks()
    private static TailscaleState tailscale(PackageManager packages, ConnectivityManager connectivity) {
        boolean installed;
        try {
            packages.getPackageInfo(AwaySetup.TAILSCALE_PACKAGE, 0);
            installed = true;
        } catch (PackageManager.NameNotFoundException absent) {
            installed = false;
        }
        List<TailscaleState.Vpn> vpns = new ArrayList<>();
        Network[] all = connectivity == null ? null : connectivity.getAllNetworks();
        if (all != null) {
            for (Network each : all) {
                NetworkCapabilities capabilities = connectivity.getNetworkCapabilities(each);
                LinkProperties properties = connectivity.getLinkProperties(each);
                if (capabilities == null || properties == null || !capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue;
                List<String> addresses = new ArrayList<>(), dns = new ArrayList<>();
                for (LinkAddress address : properties.getLinkAddresses()) if (address.getAddress() instanceof Inet4Address) addresses.add(address.getAddress().getHostAddress());
                for (InetAddress server : properties.getDnsServers()) dns.add(server.getHostAddress());
                vpns.add(new TailscaleState.Vpn(addresses, dns, properties.getDomains()));
            }
        }
        return TailscaleState.read(installed, vpns);
    }

    @Override public MagicDns.Reply reverse(String ipv4) { return MagicDns.reverse(MagicDns.RESOLVER, MagicDns.PORT, ipv4, MagicDns.TIMEOUT_MILLIS); }

    @Override @SuppressWarnings("deprecation") // getAllNetworks: the replacement tracks networks with a callback, which one tap's check does not need
    public List<AwaySetup.Net> networks() {
        List<AwaySetup.Net> found = new ArrayList<>();
        if (connectivity == null) return found;
        Network[] all = connectivity.getAllNetworks();
        if (all == null) return found;
        for (Network each : all) {
            NetworkCapabilities capabilities = connectivity.getNetworkCapabilities(each);
            if (capabilities == null || capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue;
            // A wired LAN (a USB Ethernet adapter) is treated as Wi-Fi: it can reach the device's home address directly, so it must stop the away test like Wi-Fi does (review of #199).
            boolean wifi = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || capabilities.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
                || capabilities.hasTransport(NetworkCapabilities.TRANSPORT_BLUETOOTH); // and a Bluetooth PAN, which can reach a tethered device's address locally
            boolean cellular = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR);
            if (!wifi && !cellular) continue; // Bluetooth and the like are not part of the question
            List<AwaySetup.Addr> addresses = new ArrayList<>();
            LinkProperties properties = connectivity.getLinkProperties(each);
            if (properties != null) {
                for (LinkAddress address : properties.getLinkAddresses()) {
                    if (address.getAddress() instanceof Inet4Address) addresses.add(new AwaySetup.Addr(address.getAddress().getHostAddress(), address.getPrefixLength()));
                }
            }
            found.add(new AwaySetup.Net(wifi, cellular, capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET),
                capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED), addresses));
        }
        return found;
    }
}
