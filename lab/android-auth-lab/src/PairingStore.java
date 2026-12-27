package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Who is paired with this device, and the one pairing offer that may be open (docs/PHONE_CLIENT.md section 3).
 *
 * Paired phones: id (the first 16 hex characters of the SHA-256 of the pin), name, pin, time. The device stores no secret for
 * a phone, only the pin of its public key (the SSH authorized_keys model). Written atomically (temporary file, sync, rename).
 * Plain Java; the clock and the random source are injected so the workstation can test expiry.
 *
 * The offer: a 128-bit code for the QR, of which only the SHA-256 is kept, in memory, and a short code a person types (ShortCode, Spake2,
 * docs/PHONE_CLIENT.md section 3.1), which is a password and so is kept in memory too. Both last five minutes and one of them works once: a
 * success through either path ends the offer. The QR code is voided after five wrong codes; the short code allows five SPAKE2 runs
 * ({@link #MAX_SHORT_ATTEMPTS}) and the one that follows is refused, counted apart so that someone on the network who burns the short code's
 * runs does not spoil the QR. A service restart voids everything, because nothing about it is written to disk.
 */
final class PairingStore {
    static final long OFFER_MILLIS = 5 * 60_000L;
    static final int MAX_WRONG_CODES = 5, MAX_SHORT_ATTEMPTS = 5, MAX_PHONES = 16, MAX_NAME = 64;
    /** How long a SPAKE2 run may take between its first and its second request. */
    static final long SESSION_MILLIS = 30_000L;

    /** One paired phone. */
    static final class Phone {
        final String id, name, pin;
        final long pairedAtMillis, lastContactMillis; // lastContactMillis: the last successful authenticated exchange; 0 = not recorded

        Phone(String id, String name, String pin, long pairedAtMillis) { this(id, name, pin, pairedAtMillis, 0L); }

        Phone(String id, String name, String pin, long pairedAtMillis, long lastContactMillis) {
            this.id = id; this.name = name; this.pin = pin; this.pairedAtMillis = pairedAtMillis; this.lastContactMillis = lastContactMillis;
        }
    }

    /** At most one stored write of a phone's last contact per this many milliseconds. */
    static final long CONTACT_WRITE_MILLIS = 60_000L;

    /** What {@link #open} returns: the QR's code and the short code go to the screen, never anywhere else. */
    static final class Offer {
        final String code, shortCode; // shortCode: the 6 digits of ShortCode, without the space
        final long expiresAtMillis, generation; // generation: which offer this is; a request is served only by the offer whose port took it

        Offer(String code, String shortCode, long expiresAtMillis, long generation) {
            this.code = code; this.shortCode = shortCode; this.expiresAtMillis = expiresAtMillis; this.generation = generation;
        }
    }

    /** One SPAKE2 run that has had its first request: what the phone's confirmation must be, and whose it is. */
    private static final class Session {
        final String clientPin;
        final byte[] expectedConfirm;
        final long expires;

        Session(String clientPin, byte[] expectedConfirm, long expires) { this.clientPin = clientPin; this.expectedConfirm = expectedConfirm; this.expires = expires; }
    }

    /** The clock, replaceable in tests. */
    interface Clock { long now(); }

    private final File file;
    private final Clock clock;
    private final SecureRandom random;
    private final Map<String, Phone> phones = new LinkedHashMap<>(); // by pin
    private byte[] offerHash;     // the QR's code; null once spent, voided or expired
    private String shortCode;     // the short code; null once spent, used up or expired
    private boolean shortUsedUp;  // the five runs have been made
    private long offerExpires;
    private int wrongCodes, shortAttempts;
    private long generation; // of the offer opened last
    private final Map<String, Session> sessions = new LinkedHashMap<>(); // by session id
    private long offerMillis = OFFER_MILLIS;
    private int lastPort;
    private int pairings;

    PairingStore(File directory, Clock clock, SecureRandom random) throws IOException {
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Cannot create " + directory);
        this.file = new File(directory, "devices.json");
        this.clock = clock;
        this.random = random;
        load();
    }

    PairingStore(File directory) throws IOException {
        this(directory, new Clock() { @Override public long now() { return System.currentTimeMillis(); } }, new SecureRandom());
    }

    /** For tests: a shorter lifetime for offers than the five minutes of the design. */
    synchronized void setOfferMillis(long millis) { offerMillis = millis; }

    /** How long an offer opened now lasts. */
    synchronized long offerMillis() { return offerMillis; }

    // --- the paired list ---------------------------------------------------------------------------------------

    /** True if this pin belongs to a paired phone. Called after every handshake and on every request. */
    synchronized boolean isPaired(String pin) {
        return pin != null && phones.containsKey(pin);
    }

    synchronized List<Phone> phones() { return new ArrayList<>(phones.values()); }

    /** How many pairings have completed since this store was made, a repeat pairing by a phone already on the list included. */
    synchronized int pairings() { return pairings; }

    /**
     * Records an authenticated exchange with the phone of this pin: its "last contact". Written at most once a minute per phone
     * ({@link #CONTACT_WRITE_MILLIS}); in between the call costs a map lookup. False if nothing was written (an unknown pin, a
     * recent write, or a disk that refused: the stored time is then unchanged and the next call tries again).
     */
    synchronized boolean noteContact(String pin) {
        Phone phone = pin == null ? null : phones.get(pin);
        if (phone == null) return false;
        long now = clock.now();
        if (phone.lastContactMillis > 0 && now >= phone.lastContactMillis && now - phone.lastContactMillis < CONTACT_WRITE_MILLIS) return false;
        phones.put(pin, new Phone(phone.id, phone.name, phone.pin, phone.pairedAtMillis, now));
        try {
            save();
            return true;
        } catch (IOException error) {
            phones.put(pin, phone);
            return false;
        }
    }

    /** Removes a phone by id; false if there was none. The caller closes that phone's open connections. */
    synchronized boolean unpair(String id) throws IOException {
        for (Phone phone : phones.values()) {
            if (phone.id.equals(id)) {
                Map<String, Phone> before = new LinkedHashMap<>(phones);
                phones.remove(phone.pin);
                try { save(); } catch (IOException error) { phones.clear(); phones.putAll(before); throw error; }
                return true;
            }
        }
        return false;
    }

    /** Forgets every phone and any open offer ("Reset pairing"). */
    synchronized void reset() throws IOException {
        Map<String, Phone> before = new LinkedHashMap<>(phones);
        phones.clear();
        clearOffer();
        try { save(); } catch (IOException error) { phones.putAll(before); throw error; }
    }

    /** The port the listener bound last, tried first at the next start; 0 if none. */
    synchronized int lastPort() { return lastPort; }

    synchronized void setLastPort(int port) throws IOException {
        int before = lastPort;
        lastPort = port;
        try { save(); } catch (IOException error) { lastPort = before; throw error; }
    }

    // --- the offer ---------------------------------------------------------------------------------------------

    /** Opens an offer, replacing any open one: a new random QR code and a new short code, five minutes. */
    synchronized Offer open() {
        byte[] bytes = new byte[16];
        random.nextBytes(bytes);
        String code = Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
        clearOffer();
        offerHash = sha256(code);
        shortCode = ShortCode.generate(random);
        shortUsedUp = false;
        offerExpires = clock.now() + offerMillis;
        wrongCodes = 0;
        shortAttempts = 0;
        generation++;
        return new Offer(code, shortCode, offerExpires, generation);
    }

    synchronized void close() { clearOffer(); }

    private void clearOffer() {
        offerHash = null;
        shortCode = null;
        sessions.clear();
    }

    /** Ends whatever is left of an offer whose time is up. */
    private void expireIfDue() {
        if ((offerHash != null || shortCode != null || !sessions.isEmpty()) && clock.now() >= offerExpires) clearOffer();
        if (!sessions.isEmpty()) {
            long now = clock.now();
            java.util.Iterator<Session> it = sessions.values().iterator();
            while (it.hasNext()) if (now >= it.next().expires) it.remove();
        }
    }

    /** True while an offer is open and not expired: some way of pairing is still usable, or a run that has begun may still finish. */
    synchronized boolean offerOpen() {
        expireIfDue();
        return offerHash != null || shortCode != null || !sessions.isEmpty();
    }

    /** True while the short code can still start a run: it is not spent, used up or expired. The Pair screen greys the code out when it is not. */
    synchronized boolean shortCodeLive() {
        expireIfDue();
        return shortCode != null;
    }

    /** Result of {@link #pair}, {@link #beginShort} and {@link #finishShort}. */
    enum Result { PAIRED, BEGUN, BAD_CODE, NO_OFFER, USED_UP, FULL, BAD_REQUEST }

    /**
     * Pairs the phone whose handshake certificate had {@code pin}, if the code is the open offer's QR code. The offer is used up by
     * a success and the QR code is voided by the fifth wrong code. An already paired pin is paired again (its name is updated) with the
     * offer used up as well, so a second scan of a fresh QR from the same phone just works.
     */
    synchronized Result pair(String code, String name, String pin) throws IOException {
        if (!offerOpen() || offerHash == null) return Result.NO_OFFER;
        if (!Tls.validPin(pin) || code == null || name == null) return Result.BAD_REQUEST;
        if (!MessageDigest.isEqual(offerHash, sha256(code))) {
            if (++wrongCodes >= MAX_WRONG_CODES) offerHash = null;
            return Result.BAD_CODE;
        }
        return storePhone(name, pin);
    }

    /**
     * {@link #pair}, {@link #beginShort} and {@link #finishShort} for the offer {@code offer} only (review of #162): a connection a pairing port
     * accepted before "Get a new code" replaced its offer is answered NO_OFFER and never spends a try of the new code. The check and the
     * operation are one step under this store's lock.
     */
    synchronized Result pair(long offer, String code, String name, String pin) throws IOException {
        return offer != generation ? Result.NO_OFFER : pair(code, name, pin);
    }

    synchronized Begin beginShort(long offer, String devicePin, String clientPin, byte[] pA) {
        return offer != generation ? new Begin(Result.NO_OFFER, null, null, null) : beginShort(devicePin, clientPin, pA);
    }

    synchronized Result finishShort(long offer, String session, String clientPin, byte[] confirm, String name) throws IOException {
        return offer != generation ? Result.NO_OFFER : finishShort(session, clientPin, confirm, name);
    }

    /** True while the offer {@code offer} is the current one and still open. */
    synchronized boolean offerOpen(long offer) { return offer == generation && offerOpen(); }

    /** What {@link #beginShort} answers: {@code result} BEGUN with the session, the device's message and its confirmation; any other result alone. */
    static final class Begin {
        final Result result;
        final String session;
        final byte[] message, confirm;

        Begin(Result result, String session, byte[] message, byte[] confirm) { this.result = result; this.session = session; this.message = message; this.confirm = confirm; }
    }

    /**
     * The first request of a SPAKE2 run (section 3.1): the phone (client pin {@code clientPin}) sends its message {@code pA}. This counts one
     * attempt, whatever follows, because the device cannot tell a typed wrong code from a right one until the phone's confirmation arrives. The
     * fifth run is allowed and after it the short code is used up; the next request gets USED_UP. The keys come from the code, the two
     * pins and the two messages, so a phone that is talking to someone else's key gets a confirmation that fails.
     */
    synchronized Begin beginShort(String devicePin, String clientPin, byte[] pA) {
        if (!offerOpen()) return new Begin(Result.NO_OFFER, null, null, null);
        if (shortCode == null) return new Begin(shortUsedUp ? Result.USED_UP : Result.NO_OFFER, null, null, null);
        if (!Tls.validPin(clientPin) || !Tls.validPin(devicePin)) return new Begin(Result.BAD_REQUEST, null, null, null);
        shortAttempts++;
        java.math.BigInteger w = Spake2.passwordScalar(shortCode);
        if (shortAttempts >= MAX_SHORT_ATTEMPTS) { shortCode = null; shortUsedUp = true; } // the password is not needed again: the run holds the keys
        try {
            Spake2.Party device = new Spake2.Party(false, w, ShortCode.IDENTITY_PHONE, ShortCode.IDENTITY_DEVICE, random);
            Spake2.Keys keys = device.finish(pA, ShortCode.aad(devicePin, clientPin));
            byte[] id = new byte[16];
            random.nextBytes(id);
            String session = Spake2.toHex(id);
            sessions.put(session, new Session(clientPin, keys.confirmA, clock.now() + SESSION_MILLIS));
            return new Begin(Result.BEGUN, session, device.message(), keys.confirmB);
        } catch (java.security.GeneralSecurityException notAPoint) {
            return new Begin(Result.BAD_REQUEST, null, null, null);
        }
    }

    /**
     * The second request: the phone's confirmation. A run finishes once, right or wrong. Pairs like {@link #pair} if the run is this
     * phone's (same client pin as its first request), still within {@link #SESSION_MILLIS} and the confirmation is the one the keys give.
     */
    synchronized Result finishShort(String session, String clientPin, byte[] confirm, String name) throws IOException {
        expireIfDue();
        Session run = session == null ? null : sessions.get(session);
        if (run == null) return Result.NO_OFFER;
        if (!Tls.validPin(clientPin) || confirm == null || name == null) return Result.BAD_REQUEST;
        sessions.remove(session);
        if (!run.clientPin.equals(clientPin) || !Spake2.same(run.expectedConfirm, confirm)) return Result.BAD_CODE;
        return storePhone(name, clientPin);
    }

    /** Records the phone and ends the offer (both paths). */
    private Result storePhone(String name, String pin) throws IOException {
        String cleaned = clean(name);
        if (!phones.containsKey(pin) && phones.size() >= MAX_PHONES) return Result.FULL;
        Phone phone = new Phone(idOf(pin), cleaned, pin, clock.now(), clock.now()); // the pairing is itself an authenticated exchange
        Phone before = phones.put(pin, phone);
        try {
            save();
        } catch (IOException error) {
            if (before == null) phones.remove(pin); else phones.put(pin, before);
            throw error;
        }
        clearOffer();
        pairings++;
        return Result.PAIRED;
    }

    // --- helpers -----------------------------------------------------------------------------------------------

    static String idOf(String pin) {
        StringBuilder hex = new StringBuilder();
        for (byte b : sha256(pin)) hex.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        return hex.substring(0, 16);
    }

    /** A phone's name for display: printable characters only, at most 64, never empty. */
    static String clean(String name) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < name.length() && out.length() < MAX_NAME; i++) {
            char c = name.charAt(i);
            out.append(c >= 0x20 && c != 0x7f && !Character.isISOControl(c) ? c : ' ');
        }
        String text = out.toString().trim();
        return text.isEmpty() ? "Phone" : text;
    }

    private static byte[] sha256(String text) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
        } catch (java.security.GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    // --- persistence -------------------------------------------------------------------------------------------

    private void load() throws IOException {
        if (!file.isFile()) return;
        Object parsed;
        try {
            parsed = Json.parse(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
        } catch (IllegalArgumentException corrupt) {
            // A damaged list must not pair anyone: it is left on disk for the owner and treated as empty.
            File aside = new File(file.getPath() + ".corrupt");
            Files.move(file.toPath(), aside.toPath(), StandardCopyOption.REPLACE_EXISTING);
            return;
        }
        if (!(parsed instanceof Map)) return;
        Map<?, ?> root = (Map<?, ?>) parsed;
        Object port = root.get("last_port");
        if (port instanceof Number) lastPort = ((Number) port).intValue();
        Object list = root.get("phones");
        if (!(list instanceof List)) return;
        for (Object item : (List<?>) list) {
            if (!(item instanceof Map)) continue;
            Map<?, ?> entry = (Map<?, ?>) item;
            Object pin = entry.get("pin"), name = entry.get("name"), paired = entry.get("paired_at"), contact = entry.get("last_contact");
            if (!(pin instanceof String) || !Tls.validPin((String) pin) || !(name instanceof String)) continue;
            long at = paired instanceof Number ? ((Number) paired).longValue() : 0L;
            long last = contact instanceof Number ? Math.max(0L, ((Number) contact).longValue()) : 0L; // old pairings have none
            phones.put((String) pin, new Phone(idOf((String) pin), clean((String) name), (String) pin, at, last));
        }
    }

    private void save() throws IOException {
        List<Object> list = new ArrayList<>();
        for (Phone phone : phones.values()) {
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("id", phone.id); entry.put("name", phone.name); entry.put("pin", phone.pin);
            entry.put("paired_at", phone.pairedAtMillis);
            if (phone.lastContactMillis > 0) entry.put("last_contact", phone.lastContactMillis);
            list.add(entry);
        }
        Map<String, Object> root = new LinkedHashMap<>();
        root.put("version", 1); root.put("last_port", lastPort); root.put("phones", list);
        byte[] bytes = (Json.write(root) + "\n").getBytes(StandardCharsets.UTF_8);
        File temporary = new File(file.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(temporary)) {
            out.write(bytes);
            out.getFD().sync();
        }
        Files.move(temporary.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
    }
}
