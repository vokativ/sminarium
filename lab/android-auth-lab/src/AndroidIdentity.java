package com.vokativ.phoneagent.authlab;

import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.io.IOException;
import java.security.GeneralSecurityException;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;
import java.security.spec.ECGenParameterSpec;
import javax.security.auth.x500.X500Principal;

/**
 * An {@link Identity} held in Android Keystore (docs/PHONE_CLIENT.md section 2.3): an ECDSA P-256 key that cannot be
 * exported, with the self-signed certificate the Keystore makes for it (valid to 1 January 2048; the link never checks dates).
 * The only class of the phone link that touches Android.
 *
 * The key allows DIGEST_NONE because TLS 1.3 signs with NONEwithECDSA; without it every handshake fails with "connection
 * closed" (spike, 24 October 2026). It needs no user authentication and does not require an unlocked device, so the listener
 * and the phone's requests work while the screen is locked.
 */
final class AndroidIdentity implements Identity {
    static final String LISTENER_ALIAS = "pba-listener", PHONE_ALIAS = "pba-phone";

    private final String alias;

    private AndroidIdentity(String alias) { this.alias = alias; }

    /** The identity under {@code alias}; made on first use. */
    static synchronized AndroidIdentity forAlias(String alias) throws IOException {
        AndroidIdentity identity = new AndroidIdentity(alias);
        if (!identity.exists()) identity.generate();
        return identity;
    }

    /** True if the key exists. */
    static boolean exists(String alias) throws IOException {
        return new AndroidIdentity(alias).exists();
    }

    /** Deletes the key; every phone paired with it must pair again. */
    static synchronized void delete(String alias) throws IOException {
        try {
            KeyStore store = store();
            if (store.containsAlias(alias)) store.deleteEntry(alias);
        } catch (GeneralSecurityException error) {
            throw new IOException("cannot delete the key: " + error, error);
        }
    }

    @Override public PrivateKey privateKey() throws IOException {
        try {
            PrivateKey key = (PrivateKey) store().getKey(alias, null);
            if (key == null) throw new Identity.MissingKeyException("the key " + alias + " is missing");
            return key;
        } catch (GeneralSecurityException error) {
            throw new IOException("cannot read the key: " + error, error);
        }
    }

    @Override public X509Certificate certificate() throws IOException {
        try {
            Certificate certificate = store().getCertificate(alias);
            if (!(certificate instanceof X509Certificate)) throw new Identity.MissingKeyException("the certificate for " + alias + " is missing");
            return (X509Certificate) certificate;
        } catch (GeneralSecurityException error) {
            throw new IOException("cannot read the certificate: " + error, error);
        }
    }

    @Override public String pin() throws IOException { return Tls.pin(certificate()); }

    private boolean exists() throws IOException {
        try {
            return store().containsAlias(alias);
        } catch (GeneralSecurityException error) {
            throw new IOException("cannot open the Keystore: " + error, error);
        }
    }

    private void generate() throws IOException {
        try {
            KeyGenParameterSpec spec = new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_NONE, KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_SHA384,
                    KeyProperties.DIGEST_SHA512)
                .setCertificateSubject(new X500Principal("CN=" + alias))
                .build();
            KeyPairGenerator generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore");
            generator.initialize(spec);
            generator.generateKeyPair();
        } catch (GeneralSecurityException error) {
            throw new IOException("cannot make the key " + alias + ": " + error, error);
        }
    }

    private static KeyStore store() throws GeneralSecurityException, IOException {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        return store;
    }
}
