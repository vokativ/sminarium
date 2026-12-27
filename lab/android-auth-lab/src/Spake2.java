package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * SPAKE2 over P-256 with SHA-256, HKDF and HMAC: the ciphersuite P256-SHA256-HKDF-HMAC of RFC 9382, with the RFC's own M and N, for the
 * short pairing code (docs/PHONE_CLIENT.md section 3.1). Plain Java, JDK classes only: the JDK has no public EC point addition, so the
 * group arithmetic is here, in affine coordinates on {@link BigInteger}. It is checked against the RFC's published test vectors
 * (tests/ShortPairCheck.java), which include the key schedule and both confirmation values.
 *
 * Not constant time: BigInteger arithmetic takes time that depends on its values. A run on the device is possible at most
 * {@link PairingStore#MAX_SHORT_ATTEMPTS} times per offer, over a network, so the remainder is accepted and recorded in the design (RFC 9382
 * section 7 asks for constant time; multiply() blinds the scalar and runs a fixed ladder). The phone is A (it goes first, with M); the device is B (N). Every received point is checked to be on the curve and
 * not the point at infinity before it is used; the cofactor of P-256 is 1.
 */
final class Spake2 {
    private Spake2() {}

    static final BigInteger P = new BigInteger("ffffffff00000001000000000000000000000000ffffffffffffffffffffffff", 16);
    static final BigInteger ORDER = new BigInteger("ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551", 16);
    private static final BigInteger A = P.subtract(BigInteger.valueOf(3));
    private static final BigInteger B = new BigInteger("5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b", 16);
    private static final Point GENERATOR = new Point(
        new BigInteger("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296", 16),
        new BigInteger("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5", 16));
    /** RFC 9382 section 6, P-256: compressed. */
    private static final Point M = decodeCompressed("02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f");
    private static final Point N = decodeCompressed("03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49");
    private static final int POINT_BYTES = 65;

    /** A point of the curve, or the point at infinity (x and y null). */
    static final class Point {
        final BigInteger x, y;

        Point(BigInteger x, BigInteger y) { this.x = x; this.y = y; }

        boolean infinity() { return x == null; }
    }

    private static final Point INFINITY = new Point(null, null);

    private static boolean onCurve(Point point) {
        if (point.infinity()) return false;
        if (point.x.signum() < 0 || point.x.compareTo(P) >= 0 || point.y.signum() < 0 || point.y.compareTo(P) >= 0) return false;
        BigInteger left = point.y.multiply(point.y).mod(P);
        BigInteger right = point.x.multiply(point.x).multiply(point.x).add(A.multiply(point.x)).add(B).mod(P);
        return left.equals(right);
    }

    private static Point negate(Point point) { return point.infinity() ? point : new Point(point.x, P.subtract(point.y).mod(P)); }

    private static Point add(Point p, Point q) {
        if (p.infinity()) return q;
        if (q.infinity()) return p;
        BigInteger slope;
        if (p.x.equals(q.x)) {
            if (!p.y.equals(q.y) || p.y.signum() == 0) return INFINITY;
            slope = p.x.multiply(p.x).multiply(BigInteger.valueOf(3)).add(A).multiply(p.y.shiftLeft(1).modInverse(P)).mod(P);
        } else {
            slope = q.y.subtract(p.y).multiply(q.x.subtract(p.x).mod(P).modInverse(P)).mod(P);
        }
        BigInteger x = slope.multiply(slope).subtract(p.x).subtract(q.x).mod(P);
        BigInteger y = slope.multiply(p.x.subtract(x)).subtract(p.y).mod(P);
        return new Point(x, y);
    }

    private static final SecureRandom BLINDING = new SecureRandom();
    /** The ladder always runs this many steps: a blinded scalar is below 2^322. */
    private static final int LADDER_BITS = 322;

    /**
     * scalar * point by a Montgomery ladder over a blinded scalar: {@code scalar + r * order} with a fresh 65-bit r gives the same point (the
     * order of every point here is the group order) and a different bit pattern every time, and every step does one addition and one doubling
     * whatever the bit is, over a fixed number of steps. That removes the scalar's length and weight from the timing of the arithmetic; the
     * {@link BigInteger} operations underneath still take value-dependent time, so this is a reduction and not constant time (class comment).
     */
    private static Point multiply(Point point, BigInteger scalar) {
        BigInteger blinded = scalar.add(ORDER.multiply(BigInteger.ONE.shiftLeft(64).or(new BigInteger(64, BLINDING))));
        Point[] r = {INFINITY, point};
        for (int i = LADDER_BITS - 1; i >= 0; i--) {
            int bit = blinded.testBit(i) ? 1 : 0;
            Point sum = add(r[0], r[1]);
            Point doubled = add(r[bit], r[bit]);
            r[1 - bit] = sum;
            r[bit] = doubled;
        }
        return r[0];
    }

    private static Point decodeCompressed(String hex) {
        byte[] bytes = fromHex(hex);
        BigInteger x = new BigInteger(1, java.util.Arrays.copyOfRange(bytes, 1, bytes.length));
        BigInteger rhs = x.multiply(x).multiply(x).add(A.multiply(x)).add(B).mod(P);
        BigInteger y = rhs.modPow(P.add(BigInteger.ONE).shiftRight(2), P); // p = 3 mod 4
        if (y.testBit(0) != (bytes[0] == 3)) y = P.subtract(y);
        Point point = new Point(x, y);
        if (!onCurve(point)) throw new IllegalStateException("not a point of P-256");
        return point;
    }

    /** The uncompressed SEC1 encoding, 65 bytes: 0x04, x, y. */
    static byte[] encode(Point point) {
        byte[] out = new byte[POINT_BYTES];
        out[0] = 4;
        System.arraycopy(fixed(point.x, 32), 0, out, 1, 32);
        System.arraycopy(fixed(point.y, 32), 0, out, 33, 32);
        return out;
    }

    /** Decodes an uncompressed point and checks it is on the curve; IOException-like failure as {@link GeneralSecurityException}. */
    static Point decode(byte[] bytes) throws GeneralSecurityException {
        if (bytes == null || bytes.length != POINT_BYTES || bytes[0] != 4) throw new GeneralSecurityException("not an uncompressed P-256 point");
        Point point = new Point(new BigInteger(1, java.util.Arrays.copyOfRange(bytes, 1, 33)), new BigInteger(1, java.util.Arrays.copyOfRange(bytes, 33, 65)));
        if (!onCurve(point)) throw new GeneralSecurityException("not a point of P-256");
        return point;
    }

    private static byte[] fixed(BigInteger value, int length) {
        byte[] raw = value.toByteArray();
        byte[] out = new byte[length];
        int copy = Math.min(raw.length, length);
        System.arraycopy(raw, raw.length - copy, out, length - copy, copy);
        return out;
    }

    /** {@code w}: the code's scalar, SHA-512 of a domain tag and the normalised code, reduced mod the group order (64 extra bits remove the bias). */
    static BigInteger passwordScalar(String normalisedCode) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-512").digest(("pba-pair-code/1\0" + normalisedCode).getBytes(StandardCharsets.UTF_8));
            BigInteger w = new BigInteger(1, digest).mod(ORDER);
            if (w.signum() == 0) throw new IllegalStateException("zero password scalar");
            return w;
        } catch (GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** What both sides have after the exchange: the transcript, the keys and the two confirmation values (RFC 9382 section 4). */
    static final class Keys {
        final byte[] transcript, ke, kcA, kcB, confirmA, confirmB;

        Keys(byte[] transcript, byte[] ke, byte[] kcA, byte[] kcB, byte[] confirmA, byte[] confirmB) {
            this.transcript = transcript; this.ke = ke; this.kcA = kcA; this.kcB = kcB; this.confirmA = confirmA; this.confirmB = confirmB;
        }
    }

    /** One side of one run. Make a new one for every run: a scalar is never reused. */
    static final class Party {
        private final boolean first; // A
        private final BigInteger w, scalar;
        private final byte[] identityA, identityB;
        private final Point message;

        Party(boolean first, BigInteger w, byte[] identityA, byte[] identityB, SecureRandom random) {
            this(first, w, identityA, identityB, randomScalar(random));
        }

        /** For the RFC's test vectors only: the scalar is given. */
        Party(boolean first, BigInteger w, byte[] identityA, byte[] identityB, BigInteger scalar) {
            this.first = first; this.w = w; this.identityA = identityA; this.identityB = identityB; this.scalar = scalar;
            this.message = add(multiply(GENERATOR, scalar), multiply(first ? M : N, w));
        }

        /** pA (for A) or pB (for B), 65 bytes. */
        byte[] message() { return encode(message); }

        /**
         * Takes the peer's message and derives the keys. {@code aad} goes into the key schedule (the RFC's AAD): both sides must give the same
         * bytes. Throws if the peer's message is not a valid point or the shared point is the point at infinity.
         */
        Keys finish(byte[] peerMessage, byte[] aad) throws GeneralSecurityException {
            Point peer = decode(peerMessage);
            Point unblinded = add(peer, negate(multiply(first ? N : M, w)));
            Point shared = multiply(unblinded, scalar);
            if (shared.infinity()) throw new GeneralSecurityException("the peer's message is not usable");
            byte[] pA = first ? encode(message) : peerMessage, pB = first ? peerMessage : encode(message);
            ByteArrayOutputStream tt = new ByteArrayOutputStream();
            part(tt, identityA); part(tt, identityB); part(tt, pA); part(tt, pB); part(tt, encode(shared)); part(tt, fixed(w, 32));
            byte[] transcript = tt.toByteArray();
            byte[] hash = sha256(transcript);
            byte[] ke = java.util.Arrays.copyOfRange(hash, 0, 16), ka = java.util.Arrays.copyOfRange(hash, 16, 32);
            byte[] info = concat("ConfirmationKeys".getBytes(StandardCharsets.US_ASCII), aad == null ? new byte[0] : aad);
            byte[] prk = hmac(new byte[32], ka); // HKDF-Extract with no salt: a salt of HashLen zero bytes
            byte[] okm = hmac(prk, concat(info, new byte[] {1})); // HKDF-Expand, L = 32: one block
            byte[] kcA = java.util.Arrays.copyOfRange(okm, 0, 16), kcB = java.util.Arrays.copyOfRange(okm, 16, 32);
            return new Keys(transcript, ke, kcA, kcB, hmac(kcA, transcript), hmac(kcB, transcript));
        }
    }

    /** A uniform scalar in [1, order - 1] by rejection sampling. */
    static BigInteger randomScalar(SecureRandom random) {
        byte[] bytes = new byte[32];
        while (true) {
            random.nextBytes(bytes);
            BigInteger candidate = new BigInteger(1, bytes);
            if (candidate.signum() > 0 && candidate.compareTo(ORDER) < 0) return candidate;
        }
    }

    private static void part(ByteArrayOutputStream out, byte[] value) {
        long length = value.length;
        for (int i = 0; i < 8; i++) out.write((int) (length >>> (8 * i)) & 0xff); // eight bytes, little endian
        out.write(value, 0, value.length);
    }

    private static byte[] concat(byte[] first, byte[] second) {
        byte[] out = new byte[first.length + second.length];
        System.arraycopy(first, 0, out, 0, first.length);
        System.arraycopy(second, 0, out, first.length, second.length);
        return out;
    }

    private static byte[] sha256(byte[] data) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(data);
        } catch (GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static byte[] hmac(byte[] key, byte[] data) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(data);
        } catch (GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    static byte[] fromHex(String hex) {
        byte[] out = new byte[hex.length() / 2];
        for (int i = 0; i < out.length; i++) out[i] = (byte) Integer.parseInt(hex.substring(2 * i, 2 * i + 2), 16);
        return out;
    }

    static String toHex(byte[] bytes) {
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
        return out.toString();
    }

    /** True if the two values are equal; takes the same time whatever they hold. */
    static boolean same(byte[] a, byte[] b) { return a != null && b != null && MessageDigest.isEqual(a, b); }
}
