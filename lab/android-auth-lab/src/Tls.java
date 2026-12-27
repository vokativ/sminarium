package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.Principal;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.Base64;
import javax.net.ssl.KeyManager;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;
import javax.net.ssl.SSLSession;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509ExtendedKeyManager;
import javax.net.ssl.X509ExtendedTrustManager;

/**
 * TLS 1.3 for the phone link (docs/PHONE_CLIENT.md section 2.3). Both sides hold a key and a self-signed certificate; a side
 * is identified by its pin, the SHA-256 of the certificate's public key (DER SubjectPublicKeyInfo), base64url, no padding.
 *
 * The server lets any certificate through the handshake and the listener checks the peer's pin straight afterwards, before
 * it reads a request byte (so a refused phone can be told why). The phone accepts exactly one server pin. Certificate dates
 * and names are never checked: the pin is the identity. A phone with its clock past 2048 still connects.
 */
final class Tls {
    static final String PROTOCOL = "TLSv1.3";

    private Tls() {}

    /** The pin of a certificate: base64url (no padding) of the SHA-256 of its public key's DER encoding. 43 characters. */
    static String pin(X509Certificate certificate) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(certificate.getPublicKey().getEncoded());
            return Base64.getUrlEncoder().withoutPadding().encodeToString(digest);
        } catch (GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** The pin of the peer's certificate in an established session, or null if the peer sent none. */
    static String peerPin(SSLSession session) {
        try {
            java.security.cert.Certificate[] chain = session.getPeerCertificates();
            if (chain == null || chain.length == 0 || !(chain[0] instanceof X509Certificate)) return null;
            return pin((X509Certificate) chain[0]);
        } catch (javax.net.ssl.SSLPeerUnverifiedException none) {
            return null;
        }
    }

    /** True for a well-formed pin: 43 characters of the base64url alphabet. */
    static boolean validPin(String pin) {
        return pin != null && pin.matches("[A-Za-z0-9_-]{43}");
    }

    /**
     * The server context: presents the identity and asks for a client certificate (the caller sets wantClientAuth), accepting
     * any through the handshake. The caller checks {@link #peerPin} afterwards.
     */
    static SSLContext server(Identity identity) throws IOException {
        return context(identity, new AcceptAny());
    }

    /** The phone's context: presents its identity and accepts only the server certificate whose pin is {@code serverPin}. */
    static SSLContext client(Identity identity, String serverPin) throws IOException {
        if (!validPin(serverPin)) throw new IOException("not a valid device pin");
        return context(identity, new PinTrust(serverPin));
    }

    /**
     * The phone's context for the first request of a short-code pairing (docs/PHONE_CLIENT.md section 3.1): presents its identity and lets any
     * server certificate through, because at that point the phone does not know the device's key. What makes the key trustworthy is the
     * SPAKE2 confirmation, whose key schedule includes the pin of the certificate this handshake saw ({@link #peerPin}); the pairing is stored
     * only after that confirmation verified, and the second request is pinned to it ({@link #client}). Never use it for anything else.
     */
    static SSLContext clientTrustingAnyServer(Identity identity) throws IOException {
        return context(identity, new AcceptAny());
    }

    /** A client context with no certificate of its own, for tests of a client that sends none. */
    static SSLContext clientWithoutIdentity(String serverPin) throws IOException {
        try {
            SSLContext context = SSLContext.getInstance(PROTOCOL);
            context.init(null, new TrustManager[] {new PinTrust(serverPin)}, new SecureRandom());
            return context;
        } catch (GeneralSecurityException error) {
            throw new IOException(error);
        }
    }

    private static SSLContext context(Identity identity, X509ExtendedTrustManager trust) throws IOException {
        try {
            SSLContext context = SSLContext.getInstance(PROTOCOL);
            context.init(new KeyManager[] {new Single(identity.privateKey(), identity.certificate())},
                new TrustManager[] {trust}, new SecureRandom());
            return context;
        } catch (GeneralSecurityException error) {
            throw new IOException(error);
        }
    }

    /** Offers exactly one key and certificate, so the key manager cannot choose anything else. */
    private static final class Single extends X509ExtendedKeyManager {
        private static final String ALIAS = "pba";
        private final PrivateKey key;
        private final X509Certificate[] chain;

        Single(PrivateKey key, X509Certificate certificate) {
            this.key = key;
            this.chain = new X509Certificate[] {certificate};
        }

        @Override public String[] getClientAliases(String type, Principal[] issuers) { return new String[] {ALIAS}; }
        @Override public String chooseClientAlias(String[] types, Principal[] issuers, Socket socket) { return ALIAS; }
        @Override public String chooseEngineClientAlias(String[] types, Principal[] issuers, SSLEngine engine) { return ALIAS; }
        @Override public String[] getServerAliases(String type, Principal[] issuers) { return new String[] {ALIAS}; }
        @Override public String chooseServerAlias(String type, Principal[] issuers, Socket socket) { return ALIAS; }
        @Override public String chooseEngineServerAlias(String type, Principal[] issuers, SSLEngine engine) { return ALIAS; }
        @Override public X509Certificate[] getCertificateChain(String alias) { return chain.clone(); }
        @Override public PrivateKey getPrivateKey(String alias) { return key; }
    }

    /**
     * Lets any certificate through the handshake. This is not a mistake: the identity is the pin, checked by the listener
     * straight after the handshake and again on every request. The peer's signature in the handshake still proves it holds
     * the private key of the certificate it sent. On the phone side only for the first request of a short-code pairing ({@link #clientTrustingAnyServer}).
     */
    private static final class AcceptAny extends X509ExtendedTrustManager {
        @Override public void checkClientTrusted(X509Certificate[] chain, String type) {}
        @Override public void checkServerTrusted(X509Certificate[] chain, String type) {}
        @Override public void checkClientTrusted(X509Certificate[] chain, String type, Socket socket) {}
        @Override public void checkServerTrusted(X509Certificate[] chain, String type, Socket socket) {}
        @Override public void checkClientTrusted(X509Certificate[] chain, String type, SSLEngine engine) {}
        @Override public void checkServerTrusted(X509Certificate[] chain, String type, SSLEngine engine) {}
        @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }

    /** Accepts the server certificate whose pin is the one pinned, and nothing else. */
    private static final class PinTrust extends X509ExtendedTrustManager {
        private final byte[] pinned;

        PinTrust(String pin) { this.pinned = pin.getBytes(StandardCharsets.US_ASCII); }

        private void check(X509Certificate[] chain) throws CertificateException {
            if (chain == null || chain.length == 0) throw new CertificateException("the device sent no certificate");
            // Constant-time compare: the pin is not secret, but there is no reason to leak how much of it matched.
            if (!MessageDigest.isEqual(pinned, pin(chain[0]).getBytes(StandardCharsets.US_ASCII)))
                throw new CertificateException("this is not the device that was paired");
        }

        @Override public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException { check(chain); }
        @Override public void checkServerTrusted(X509Certificate[] chain, String type, Socket socket) throws CertificateException { check(chain); }
        @Override public void checkServerTrusted(X509Certificate[] chain, String type, SSLEngine engine) throws CertificateException { check(chain); }
        @Override public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException { throw new CertificateException("not a server"); }
        @Override public void checkClientTrusted(X509Certificate[] chain, String type, Socket socket) throws CertificateException { throw new CertificateException("not a server"); }
        @Override public void checkClientTrusted(X509Certificate[] chain, String type, SSLEngine engine) throws CertificateException { throw new CertificateException("not a server"); }
        @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }
}
