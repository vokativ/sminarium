package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;

/**
 * A software {@link Identity} for the workstation tests: an ECDSA P-256 key and self-signed certificate made with the JDK's
 * keytool into a PKCS12 file. Not shipped. The certificate is valid for 100 years; the link never checks dates anyway.
 */
final class TestIdentity implements Identity {
    private final PrivateKey key;
    private final X509Certificate certificate;

    private TestIdentity(PrivateKey key, X509Certificate certificate) {
        this.key = key;
        this.certificate = certificate;
    }

    /** Makes a new identity in {@code directory}. */
    static TestIdentity make(File directory, String name) throws Exception {
        File store = new File(directory, name + ".p12");
        String keytool = new File(System.getProperty("java.home"), "bin/keytool").getPath();
        Process process = new ProcessBuilder(keytool, "-genkeypair", "-keystore", store.getPath(), "-storetype", "PKCS12",
            "-storepass", "changeit", "-keypass", "changeit", "-alias", "k", "-keyalg", "EC", "-groupname", "secp256r1",
            "-sigalg", "SHA256withECDSA", "-validity", "36500", "-dname", "CN=" + name).redirectErrorStream(true).start();
        byte[] output = readAll(process.getInputStream());
        if (process.waitFor() != 0) throw new IOException("keytool failed: " + new String(output));
        return load(directory, name);
    }

    /** Loads an identity {@link #make} wrote earlier, so one key serves several runs. */
    static TestIdentity load(File directory, String name) throws Exception {
        File store = new File(directory, name + ".p12");
        KeyStore loaded = KeyStore.getInstance("PKCS12");
        try (FileInputStream in = new FileInputStream(store)) { loaded.load(in, "changeit".toCharArray()); }
        return new TestIdentity((PrivateKey) loaded.getKey("k", "changeit".toCharArray()), (X509Certificate) loaded.getCertificate("k"));
    }

    private static byte[] readAll(java.io.InputStream in) throws IOException {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int n;
        while ((n = in.read(buffer)) > 0) out.write(buffer, 0, n);
        return out.toByteArray();
    }

    @Override public PrivateKey privateKey() { return key; }
    @Override public X509Certificate certificate() { return certificate; }
    @Override public String pin() { return Tls.pin(certificate); }
}
