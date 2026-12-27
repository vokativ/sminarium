package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.SocketTimeoutException;

/**
 * One question to Tailscale's own resolver, 100.100.100.100: "what is the name of this Tailscale address?" (a reverse lookup, DNS type PTR). Plain Java, so the
 * workstation runs it against a local UDP socket (tests/AwaySetupCheck.java); an app needs no permission beyond INTERNET for it.
 *
 * Why this and not a ping: Tailscale answers 100.100.100.100 itself, on the phone, inside its tunnel. A reply of any kind (an answer, "no such name",
 * "refused") therefore means this phone's traffic really enters Tailscale's tunnel; no reply means it does not (Tailscale off, signed out, this app excluded
 * from it), because without the tunnel that address goes nowhere. A name comes back only for an address of the phone's own Tailscale network (the "tailnet"),
 * so a name for the tablet's address also says the tablet is on THIS tailnet, and a name for this device's own address is what the tablet's card shows as its
 * Tailscale name ({@code pixel-tablet.tail1234.ts.net}). [INFERENCE: written from Tailscale's published behaviour (MagicDNS answers reverse lookups of tailnet
 * addresses when MagicDNS is on, the default); not run against a real tailnet in this session.]
 */
final class MagicDns {
    private MagicDns() { }

    /** Tailscale's resolver, "quad-100". */
    static final String RESOLVER = "100.100.100.100";
    static final int PORT = 53;
    /** Long enough for a phone waking its tunnel, short enough that a test with no tunnel is not a wait. */
    static final int TIMEOUT_MILLIS = 2_000;

    /** What came back. {@code answered}: a well-formed reply to our question arrived (whatever it said). {@code name}: the first name in it, without the final dot, else null. */
    static final class Reply {
        final boolean answered;
        final String name;
        /** The resolver said the name does not exist (NXDOMAIN, rcode 3): the only answer that is evidence of "not on this network". */
        final boolean notFound;

        Reply(boolean answered, String name) { this(answered, name, false); }

        Reply(boolean answered, String name, boolean notFound) { this.answered = answered; this.name = name; this.notFound = notFound; }

        static final Reply SILENT = new Reply(false, null);
    }

    /** A reverse lookup of {@code ipv4}: one query, one retry (UDP may drop the first packet while a tunnel wakes). SILENT if nothing valid came back or {@code ipv4} is not an address. */
    static Reply reverse(String server, int port, String ipv4, int timeoutMillis) {
        if (!Addresses.wellFormed(ipv4)) return Reply.SILENT;
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.setSoTimeout(Math.max(1, timeoutMillis / 2));
            InetAddress target = InetAddress.getByName(server);
            int id = (int) (System.nanoTime() & 0xffff);
            byte[] query = reverseQuery(id, ipv4);
            byte[] buffer = new byte[1500];
            for (int attempt = 0; attempt < 2; attempt++) {
                socket.send(new DatagramPacket(query, query.length, target, port));
                long until = System.nanoTime() + Math.max(1, timeoutMillis / 2) * 1_000_000L;
                while (System.nanoTime() < until) {
                    DatagramPacket packet = new DatagramPacket(buffer, buffer.length);
                    try {
                        socket.receive(packet);
                    } catch (SocketTimeoutException waited) {
                        break;
                    }
                    Reply parsed = parse(buffer, packet.getLength(), id);
                    if (parsed != null) return parsed;
                }
            }
        } catch (IOException | RuntimeException noReply) {
            // no route, no permission, no such address: the same as no answer
        }
        return Reply.SILENT;
    }

    /** The query packet for the PTR record of {@code ipv4}: d.c.b.a.in-addr.arpa, recursion desired. */
    static byte[] reverseQuery(int id, String ipv4) {
        String[] part = ipv4.split("\\.");
        String name = part[3] + "." + part[2] + "." + part[1] + "." + part[0] + ".in-addr.arpa";
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(id >> 8); out.write(id & 0xff);
        out.write(0x01); out.write(0x00);   // flags: standard query, recursion desired
        out.write(0); out.write(1);         // one question
        for (int i = 0; i < 6; i++) out.write(0); // no answers, authority or additional records
        for (String label : name.split("\\.")) {
            out.write(label.length());
            for (int i = 0; i < label.length(); i++) out.write(label.charAt(i));
        }
        out.write(0);
        out.write(0); out.write(12);        // type PTR
        out.write(0); out.write(1);         // class IN
        return out.toByteArray();
    }

    /** The reply in {@code packet[0, length)} to the question with {@code id}, or null if it is not a reply to that question (wrong id, not a response, cut short). */
    static Reply parse(byte[] packet, int length, int id) {
        try {
            if (length < 12) return null;
            if (((packet[0] & 0xff) << 8 | (packet[1] & 0xff)) != id) return null;
            if ((packet[2] & 0x80) == 0) return null; // a query, not a response
            int questions = (packet[4] & 0xff) << 8 | (packet[5] & 0xff), answers = (packet[6] & 0xff) << 8 | (packet[7] & 0xff);
            int at = 12;
            for (int i = 0; i < questions; i++) at = skipName(packet, length, at) + 4;
            if (at > length) return null; // the question runs off the packet: not a reply to trust
            // NXDOMAIN only from a whole reply that echoes one PTR question (review of #147); REFUSED and SERVFAIL stay plain answers with no name.
            if ((packet[3] & 0x0f) == 3) return questions == 1 && ((packet[at - 4] & 0xff) << 8 | (packet[at - 3] & 0xff)) == 12 ? new Reply(true, null, true) : new Reply(true, null);
            for (int i = 0; i < answers; i++) {
                at = skipName(packet, length, at);
                if (at + 10 > length) return new Reply(true, null);
                int type = (packet[at] & 0xff) << 8 | (packet[at + 1] & 0xff), size = (packet[at + 8] & 0xff) << 8 | (packet[at + 9] & 0xff);
                at += 10;
                if (type == 12 && at + size <= length) return new Reply(true, nameAt(packet, length, at));
                at += size;
            }
            return new Reply(true, null);
        } catch (RuntimeException cutShort) {
            return null;
        }
    }

    private static int skipName(byte[] packet, int length, int at) {
        while (at < length) {
            int size = packet[at] & 0xff;
            if (size == 0) return at + 1;
            if ((size & 0xc0) == 0xc0) return at + 2; // a pointer ends the name
            at += size + 1;
        }
        throw new IllegalStateException("name runs off the packet");
    }

    /** The name at {@code at}, following compression pointers (at most a few: a loop cannot hang this). Without the final dot; null if empty. */
    private static String nameAt(byte[] packet, int length, int at) {
        StringBuilder name = new StringBuilder();
        for (int jumps = 0; jumps < 8; ) {
            if (at >= length) throw new IllegalStateException("name runs off the packet");
            int size = packet[at] & 0xff;
            if (size == 0) break;
            if ((size & 0xc0) == 0xc0) {
                at = (size & 0x3f) << 8 | (packet[at + 1] & 0xff);
                jumps++;
                continue;
            }
            if (at + 1 + size > length) throw new IllegalStateException("label runs off the packet");
            if (name.length() > 0) name.append('.');
            for (int i = 0; i < size; i++) name.append((char) (packet[at + 1 + i] & 0xff));
            at += size + 1;
        }
        return name.length() == 0 ? null : name.toString();
    }
}
