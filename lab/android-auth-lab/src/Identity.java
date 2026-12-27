package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;

/**
 * A key pair with a self-signed certificate that identifies one side of the phone link (docs/PHONE_CLIENT.md section 2.3).
 * The app's implementation (AndroidIdentity) keeps the private key in Android Keystore; the workstation tests use
 * TestIdentity (tests/), which makes a software key. Everything else in the link is plain Java and never knows which.
 *
 * The key must be usable for TLS 1.3 signatures, which for an Android Keystore EC key means DIGEST_NONE is among its digests
 * (spike of 24 October 2026, PHONE_CLIENT.md section 7.0).
 */
interface Identity {
    /** The private key. For a Keystore key this is a handle, not key material. */
    PrivateKey privateKey() throws IOException;

    /** The self-signed certificate that carries the public key; its dates are never checked by the link. */
    X509Certificate certificate() throws IOException;

    /** The pin of {@link #certificate()}: see {@link Tls#pin}. */
    String pin() throws IOException;

    /**
     * The key or its certificate is definitively not there (a restore, a cleared Keystore), as opposed to a Keystore that cannot be read
     * right now, which is a plain IOException and worth retrying. A pairing whose own key is gone can never work again: the phone
     * must pair again, so PhoneLink treats this as UNPAIRED and not as a network failure (Greptile review).
     */
    final class MissingKeyException extends IOException {
        private static final long serialVersionUID = 1L;

        MissingKeyException(String message) { super(message); }
    }
}
