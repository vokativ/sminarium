package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.FileAttribute;
import java.nio.file.attribute.PosixFilePermission;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * The app's way to get agentd's token (docs/ACP.md section 12, "enrollment"). The VM's own token stays root-only; the user runs
 * {@code sudo agentd-enroll} in the Terminal app, reads a 12-character code from the screen and types it into this app, which sends
 * it to agentd at 127.0.0.1:8765 and receives a token of its own, once. The token is stored in the app's private files
 * ({@code files/linuxmode/agentd-token}) and read afresh on each request by the phone listener (PhoneListener.VmUpstream); it is never
 * logged, printed, put in an error text or sent to a phone.
 *
 * Plain Java, no Android classes, so the workstation tests run it against a stub agentd. The directory is given by the caller.
 * The request is plain HTTP/1.0 on a socket, as the listener's relay does: the app's network policy for cleartext traffic need not be
 * touched, and the answer is read with a size limit.
 */
final class AgentdEnrollment {
    static final int PORT = 8765;
    static final String FILE = "agentd-token";
    static final int CONNECT_MILLIS = 3000, READ_MILLIS = 10_000, MAX_REPLY = 16 * 1024;
    /** What a token and an id may look like: they go into a header line and a file name on agentd's side. */
    private static final Pattern TOKEN = Pattern.compile("[A-Za-z0-9_-]{16,128}"), ID = Pattern.compile("[A-Za-z0-9_-]{1,64}");
    /** A code as typed: letters and digits, after spaces and dashes are dropped. The alphabet is agentd's to judge. */
    private static final Pattern CODE = Pattern.compile("[A-Z0-9]{8,32}");

    /** Why an enrollment failed, so the screen can say what to do. */
    enum Reason { BAD_INPUT, BAD_CODE, NO_OFFER, UNREACHABLE, UNEXPECTED, STORAGE }

    /** A failure with a plain message that never holds the code or a token. */
    static final class EnrollmentException extends IOException {
        private static final long serialVersionUID = 1L;
        final Reason reason;

        EnrollmentException(Reason reason, String message) { super(message); this.reason = reason; }
    }

    private final File directory;
    private final int port;
    /** How long to wait for agentd's next bytes; a test shortens it to reach the silent-agentd path. */
    volatile int readMillis = READ_MILLIS;

    /** @param directory where the token lives (the app's files/linuxmode); @param port agentd's port, {@link #PORT} in the app */
    AgentdEnrollment(File directory, int port) {
        this.directory = directory;
        this.port = port;
    }

    private File tokenFile() { return new File(directory, FILE); }

    /** agentd's token for this app, or null if not enrolled or the file is not a token. Read on each call, never kept. */
    String token() {
        File file = tokenFile();
        try {
            if (!file.isFile() || file.length() > 4096) return null;
            String text = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).trim();
            return TOKEN.matcher(text).matches() ? text : null;
        } catch (IOException unreadable) {
            return null;
        }
    }

    boolean enrolled() { return token() != null; }

    /** Removes the token. The agent side stays valid until {@code sudo agentd-enroll --revoke} removes it there. */
    synchronized void forget() throws IOException {
        File file = tokenFile();
        Files.deleteIfExists(file.toPath());
        Files.deleteIfExists(new File(directory, FILE + ".tmp").toPath());
    }

    /**
     * Enrolls with the code the user read from the Terminal screen. Returns the token's id (not a secret: it names the token for
     * {@code agentd-enroll --revoke}). On any failure the stored token, if there was one, is left as it was and no temporary file
     * remains.
     */
    synchronized String enroll(String code, String deviceName) throws EnrollmentException {
        String clean = code == null ? "" : code.replaceAll("[\\s-]", "").toUpperCase(Locale.ROOT);
        if (!CODE.matcher(clean).matches()) {
            throw new EnrollmentException(Reason.BAD_INPUT, "enter the code that sudo agentd-enroll printed in the Terminal app");
        }
        Map<String, Object> request = new LinkedHashMap<>();
        request.put("code", clean);
        request.put("name", cleanName(deviceName));
        byte[] body = Json.write(request).getBytes(StandardCharsets.UTF_8);
        int status;
        byte[] answer;
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(InetAddress.getByAddress(new byte[] {127, 0, 0, 1}), port), CONNECT_MILLIS);
            socket.setSoTimeout(readMillis);
            OutputStream out = socket.getOutputStream();
            out.write(("POST /v1/enroll HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: " + body.length
                + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.ISO_8859_1));
            out.write(body);
            out.flush();
            byte[] reply = readAll(socket.getInputStream());
            int split = indexOfHeaderEnd(reply);
            if (split < 0) throw unexpected("the reply had no header");
            String head = new String(reply, 0, split, StandardCharsets.ISO_8859_1);
            if (!head.startsWith("HTTP/1.") || head.length() < 12) throw unexpected("the reply was not HTTP");
            try { status = Integer.parseInt(head.substring(9, 12)); } catch (NumberFormatException bad) { throw unexpected("the reply had no status"); }
            answer = java.util.Arrays.copyOfRange(reply, split + 4, reply.length);
            java.util.regex.Matcher declared = Pattern.compile("(?im)^content-length:[ \\t]*([0-9]{1,10})[ \\t]*$").matcher(head);
            if (declared.find() && Long.parseLong(declared.group(1)) != answer.length) throw unexpected("the reply was cut short");
        } catch (EnrollmentException failed) {
            throw failed;
        } catch (IOException failed) {
            // Never the exception's text: a socket error holds nothing secret, but a plain sentence is what a screen needs.
            throw new EnrollmentException(Reason.UNREACHABLE, "could not reach agentd on 127.0.0.1:" + port + "; is the Terminal app running?");
        }
        if (status == 401) throw new EnrollmentException(Reason.BAD_CODE, "wrong code; check it against the Terminal screen");
        if (status == 404) throw new EnrollmentException(Reason.NO_OFFER, "no enrollment is open (it may have expired or been used up); run sudo agentd-enroll again");
        if (status != 200) throw unexpected("status " + status);
        Object parsed;
        try { parsed = Json.parse(new String(answer, StandardCharsets.UTF_8)); } catch (IllegalArgumentException bad) { throw unexpected("the reply was not JSON"); }
        if (!(parsed instanceof Map)) throw unexpected("the reply was not an object");
        Object token = ((Map<?, ?>) parsed).get("token"), id = ((Map<?, ?>) parsed).get("id");
        if (!(token instanceof String) || !TOKEN.matcher((String) token).matches()) throw unexpected("the reply held no usable token");
        if (!(id instanceof String) || !ID.matcher((String) id).matches()) throw unexpected("the reply held no usable id");
        try {
            store((String) token);
        } catch (IOException failed) {
            throw new EnrollmentException(Reason.STORAGE, "could not save the token on this device");
        }
        return (String) id;
    }

    private static EnrollmentException unexpected(String what) {
        return new EnrollmentException(Reason.UNEXPECTED, "agentd answered in a way this app does not understand (" + what + ")");
    }

    /** At most 64 characters, no control characters: the name only helps the user recognise the entry in {@code agentd-enroll --list}. */
    private static String cleanName(String name) {
        String text = name == null ? "" : name.replaceAll("[\\p{Cntrl}]", " ").trim();
        if (text.isEmpty()) text = "Android app";
        return text.length() > 64 ? text.substring(0, 64) : text;
    }

    private static byte[] readAll(InputStream in) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        byte[] buffer = new byte[2048];
        int n;
        try {
            while ((n = in.read(buffer)) > 0) {
                if (all.size() + n > MAX_REPLY) throw unexpected("the reply was too large");
                all.write(buffer, 0, n);
            }
        } catch (SocketTimeoutException quiet) {
            throw new EnrollmentException(Reason.UNREACHABLE, "agentd did not answer in time");
        }
        return all.toByteArray();
    }

    private static int indexOfHeaderEnd(byte[] data) {
        for (int i = 0; i + 3 < data.length; i++) {
            if (data[i] == '\r' && data[i + 1] == '\n' && data[i + 2] == '\r' && data[i + 3] == '\n') return i;
        }
        return -1;
    }

    /**
     * Writes the token so that no reader sees a half-written or world-readable file: a temporary file created owner-only, written,
     * synced, then renamed over the old one. The temporary file is removed on any failure. The app's own directory is private to its
     * UID on Android anyway; the explicit mode keeps the workstation tests, and any other host, honest.
     */
    private void store(String token) throws IOException {
        Set<PosixFilePermission> ownerOnly = PosixFilePermissions.fromString("rwx------");
        if (!directory.isDirectory()) {
            try {
                Files.createDirectories(directory.toPath(), PosixFilePermissions.asFileAttribute(ownerOnly));
            } catch (UnsupportedOperationException notPosix) {
                if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("cannot create the directory");
            }
        }
        tighten(directory, "rwx------");
        File temporary = new File(directory, FILE + ".tmp");
        Files.deleteIfExists(temporary.toPath()); // left by a crash; a stale one must not keep its old, possibly looser mode
        boolean done = false;
        try {
            try {
                Files.createFile(temporary.toPath(), PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            } catch (UnsupportedOperationException notPosix) {
                if (!temporary.createNewFile()) throw new IOException("cannot create the temporary file");
                temporary.setReadable(false, false);
                temporary.setWritable(false, false);
                temporary.setReadable(true, true);
                temporary.setWritable(true, true);
            }
            try (FileOutputStream out = new FileOutputStream(temporary)) {
                out.write((token + "\n").getBytes(StandardCharsets.UTF_8));
                out.getFD().sync();
            }
            Files.move(temporary.toPath(), tokenFile().toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            done = true;
        } finally {
            if (!done) try { Files.deleteIfExists(temporary.toPath()); } catch (IOException ignored) { }
        }
    }

    private static void tighten(File file, String mode) {
        try {
            Files.setPosixFilePermissions(file.toPath(), PosixFilePermissions.fromString(mode));
        } catch (IOException | UnsupportedOperationException unchanged) { // not POSIX: the sandbox is the protection
        }
    }
}
