package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;

/**
 * Whether Tailscale is installed and connected on THIS device, from what any app may read (a package lookup and Android's list of VPN networks with their
 * addresses, DNS servers and search domains; no root, no Tailscale API). Plain Java, so the workstation runs the rules (tests/AwaySetupCheck.java);
 * {@link AndroidNetwork} reads the facts.
 *
 * The signal is a VPN network that carries a Tailscale address (100.64.0.0/10), and the strong one is also Tailscale's resolver (100.100.100.100) among its DNS
 * servers or a {@code *.ts.net} search domain. A 100.x address on a plain Wi-Fi or mobile network is NOT a signal: phone carriers hand out that range too
 * (carrier-grade NAT). Other VPNs that use the range (NetBird, Cloudflare WARP) have the address but not the resolver, so they count only when the Tailscale
 * app is installed. A Tailscale that is installed but not connected shows no VPN at all; the app cannot tell "off" from "signed out".
 */
final class TailscaleState {
    /** Where this device stands. */
    enum Presence {
        /** The Tailscale app is not installed (and no VPN looks like Tailscale). */
        NOT_INSTALLED,
        /** Installed, but no VPN carries a Tailscale address: switched off, signed out, or another VPN is on instead. */
        INSTALLED_NOT_CONNECTED,
        /** A VPN carries a Tailscale address (and, for a certain answer, Tailscale's resolver). */
        CONNECTED
    }

    /** One VPN network of this device. */
    static final class Vpn {
        final List<String> addresses, dnsServers;
        final String domains;

        Vpn(List<String> addresses, List<String> dnsServers, String domains) {
            this.addresses = addresses; this.dnsServers = dnsServers; this.domains = domains == null ? "" : domains;
        }
    }

    /** The state, this device's own Tailscale address and the tailnet's DNS name (for example {@code tail1234.ts.net}); the last two are null unless connected and visible. */
    final Presence presence;
    final String address, tailnetDomain;
    /** True only when CONNECTED rests on Tailscale's resolver or a {@code *.ts.net} domain, not on a 100.x address alone (another VPN may carry one). */
    final boolean certain;

    private TailscaleState(Presence presence, String address, String tailnetDomain, boolean certain) {
        this.presence = presence; this.address = address; this.tailnetDomain = tailnetDomain; this.certain = certain;
    }

    static TailscaleState of(Presence presence) { return new TailscaleState(presence, null, null, false); }

    /** The state from the two facts the device gives: whether the Tailscale app is installed, and its VPN networks. */
    static TailscaleState read(boolean installed, List<Vpn> vpns) {
        String address = null, domain = null;
        boolean certain = false, found = false;
        for (Vpn vpn : vpns) {
            String mine = null;
            for (String each : vpn.addresses) if (Addresses.kind(each) == Addresses.Kind.TAILSCALE) { mine = each; break; }
            boolean resolver = vpn.dnsServers.contains(MagicDns.RESOLVER), tsNet = tailnetDomain(vpn.domains) != null;
            if (mine == null && !resolver) continue;
            boolean strong = resolver || tsNet;
            if (!found || (strong && !certain)) { // the first VPN that looks like Tailscale, or a stronger one after a weaker
                address = mine; domain = tailnetDomain(vpn.domains);
                certain = strong; found = true;
            }
        }
        if (found && (certain || installed)) return new TailscaleState(Presence.CONNECTED, address, domain, certain);
        return installed ? of(Presence.INSTALLED_NOT_CONNECTED) : of(Presence.NOT_INSTALLED);
    }

    /** The {@code *.ts.net} name in a comma-separated list of search domains, else null. */
    static String tailnetDomain(String domains) {
        if (domains == null) return null;
        for (String each : domains.split("[,\\s]+")) {
            String name = each.startsWith(".") ? each.substring(1) : each;
            if (name.endsWith(".ts.net")) return name;
        }
        return null;
    }

    /** The Tailscale-like addresses of a list, for the places that only have addresses. */
    static List<String> tailscaleAddresses(List<String> addresses) {
        List<String> out = new ArrayList<>();
        for (String each : addresses) if (Addresses.kind(each) == Addresses.Kind.TAILSCALE) out.add(each);
        return out;
    }
}
