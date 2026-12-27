package com.vokativ.phoneagent.authlab;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Enumeration;
import java.util.List;

/**
 * The device's own addresses, for the phone to try (docs/PHONE_CLIENT.md sections 3 and 3A.2). Plain Java: the interface
 * listing is one method, the classification is pure and tested on the workstation.
 *
 * Kinds: TAILSCALE for 100.64.0.0/10 (the carrier-grade NAT range Tailscale uses), LAN for private IPv4 ranges
 * (10/8, 172.16/12, 192.168/16) and link-local, OTHER for anything else routable. Loopback and IPv6 are left out: the phone
 * tries IPv4 addresses only in this version.
 */
final class Addresses {
    enum Kind { LAN, TAILSCALE, OTHER }

    private Addresses() {}

    /** The kind of an IPv4 address given as four bytes, or null for loopback, any-local, multicast and the unusable. */
    static Kind kind(byte[] a) {
        if (a == null || a.length != 4) return null;
        int b0 = a[0] & 0xff, b1 = a[1] & 0xff;
        if (b0 == 0 || b0 == 127 || b0 >= 224) return null;               // this-network, loopback, multicast and reserved
        if (b0 == 100 && b1 >= 64 && b1 <= 127) return Kind.TAILSCALE;     // 100.64.0.0/10
        if (b0 == 10) return Kind.LAN;
        if (b0 == 172 && b1 >= 16 && b1 <= 31) return Kind.LAN;
        if (b0 == 192 && b1 == 168) return Kind.LAN;
        if (b0 == 169 && b1 == 254) return Kind.LAN;                       // link-local
        return Kind.OTHER;
    }

    /** True for a well-formed IPv4 address in dotted form, whatever its kind: the link parses these, it does not police routing. */
    static boolean wellFormed(String dotted) {
        if (dotted == null || !dotted.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")) return false;
        for (String part : dotted.split("\\.")) if (Integer.parseInt(part) > 255) return false;
        return true;
    }

    /** Same for the dotted text form; null if it is not an IPv4 address this class would list. */
    static Kind kind(String dotted) {
        if (dotted == null || !dotted.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")) return null;
        String[] parts = dotted.split("\\.");
        byte[] bytes = new byte[4];
        for (int i = 0; i < 4; i++) {
            int value = Integer.parseInt(parts[i]);
            if (value > 255) return null;
            bytes[i] = (byte) value;
        }
        return kind(bytes);
    }

    /** The order a round tries and the QR lists: Tailscale first when it is up, then LAN, then the rest (section 3). */
    static List<String> order(List<String> addresses) {
        List<String> tailscale = new ArrayList<>(), lan = new ArrayList<>(), other = new ArrayList<>();
        for (String address : addresses) {
            Kind kind = kind(address);
            if (kind == Kind.TAILSCALE) tailscale.add(address);
            else if (kind == Kind.LAN) lan.add(address);
            else other.add(address); // OTHER and unclassified (loopback in tests): kept, tried last. What a device advertises is filtered by local().
        }
        List<String> out = new ArrayList<>(tailscale);
        out.addAll(lan);
        out.addAll(other);
        return out;
    }

    /** This device's IPv4 addresses on every interface that is up, ordered by {@link #order}. Empty if none or on error. */
    static List<String> local() {
        List<String> found = new ArrayList<>();
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            if (interfaces == null) return found;
            for (NetworkInterface face : Collections.list(interfaces)) {
                if (!face.isUp() || face.isLoopback()) continue;
                for (InetAddress address : Collections.list(face.getInetAddresses())) {
                    if (address instanceof Inet4Address && kind(address.getAddress()) != null) found.add(address.getHostAddress());
                }
            }
        } catch (java.net.SocketException ignored) { }
        return order(found);
    }
}
