package com.vokativ.phoneagent.authlab;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * What the daily phone remembers about "use it away from home" (D31, docs/flow-research/19-tailscale-explainer-proposal.md section 3):
 * whether the first task has succeeded (the card appears then), the user's answer to the card, the two checklist rows only the user can
 * confirm, the result of the at-home test, and the key-expiry reminder. No Android classes: the screens are views over it and the
 * workstation runs it (tests/AwaySetupCheck.java), like {@link TaskRecord}.
 *
 * One record per agent device, tied to the device's pin: a phone paired with another device starts again from nothing, because
 * Tailscale's setup and its key belong to a device.
 *
 * The app never claims what it cannot see. Whether Tailscale is installed and connected on THIS phone it reads from Android ({@link TailscaleState}: the package, and a
 * VPN network with a Tailscale address; a 100.x address on a plain network is not proof, carriers use the range); whether the other device is on Tailscale it knows
 * only when that device has told this phone its address ({@link AwayReady}). The guide's steps for the battery setting on the other device and for key expiry in the
 * Tailscale console are "confirmed by you, not checked by the app"; the test step ticks only when a request really reached the device at its Tailscale address
 * (see {@link PhoneLink#reachViaTailscale}) and, when it did not, says which side is broken ({@link AwayTest#diagnose}).
 */
final class AwaySetup {
    /** Where the screens send the user. The console has no documented link to one device's page (D31), so the reminder points to the list. */
    static final String MACHINES_URL = "https://console.tailscale.com/admin/machines";
    static final String TAILSCALE_PACKAGE = "com.tailscale.ipn";
    static final String TAILSCALE_PLAY_URL = "https://play.google.com/store/apps/details?id=com.tailscale.ipn";

    /** Durable storage: {@code commit} replaces everything kept (an empty map clears) and says whether it was written. Same shape as {@link TaskRecord.Store}. */
    interface Store {
        String get(String name);
        boolean commit(Map<String, String> values);
    }

    /** The user's answer to the card. ONLY_HOME is a stored answer: it can be changed from the entry on the home screen. */
    enum Choice { NONE, ONLY_HOME, STARTED }

    /** The checklist rows only the user can confirm. */
    enum Row { BATTERY, EXPIRY }

    /** Where the away setup stands, for the home screen's entry. */
    enum Status {
        /** No task has succeeded yet: the card is not offered, the entry only explains. */
        NOT_OFFERED,
        /** The first task succeeded and the user has not answered the card. */
        OFFER,
        ONLY_HOME,
        /** Started, and the test has not passed: "Away access not yet tested". */
        NOT_TESTED,
        /** The at-home test passed. */
        WORKS
    }

    /** The key-expiry reminder starts after this many days (flow-research/19 sage 17: day 150 of the 180 Tailscale gives by default). */
    static final int REMINDER_AFTER_DAYS = 150;
    /** "Remind me later" hides the reminder for this long. */
    static final long SNOOZE_MILLIS = 24L * 60 * 60 * 1000;
    private static final long DAY_MILLIS = 24L * 60 * 60 * 1000;

    /** What is kept. A zero time means "not yet". */
    static final class Snapshot {
        final String pin, address;
        final Choice choice;
        final long firstTask, battery, expiry, tested, keyFrom, snoozedUntil;

        Snapshot(String pin, Choice choice, long firstTask, long battery, long expiry, long tested, String address, long keyFrom, long snoozedUntil) {
            this.pin = pin; this.choice = choice; this.firstTask = firstTask; this.battery = battery; this.expiry = expiry;
            this.tested = tested; this.address = address; this.keyFrom = keyFrom; this.snoozedUntil = snoozedUntil;
        }

        Map<String, String> toMap() {
            Map<String, String> values = new HashMap<>();
            if (pin == null) return values;
            values.put("pin", pin);
            values.put("choice", choice.name());
            put(values, "task", firstTask);
            put(values, "battery", battery);
            put(values, "expiry", expiry);
            put(values, "tested", tested);
            put(values, "key_from", keyFrom);
            put(values, "snooze", snoozedUntil);
            if (address != null) values.put("address", address);
            return values;
        }

        private static void put(Map<String, String> values, String name, long value) { if (value > 0) values.put(name, Long.toString(value)); }
    }

    private static final Snapshot EMPTY = new Snapshot(null, Choice.NONE, 0, 0, 0, 0, null, 0, 0);

    private final Store store;
    private Snapshot now;

    AwaySetup(Store store) {
        this.store = store;
        this.now = read(store);
    }

    private static Snapshot read(Store store) {
        String pin = store.get("pin");
        if (pin == null || pin.isEmpty()) return EMPTY;
        Choice choice;
        try { choice = Choice.valueOf(store.get("choice")); } catch (RuntimeException unreadable) { return EMPTY; } // no choice, or one this build does not know
        return new Snapshot(pin, choice, time(store, "task"), time(store, "battery"), time(store, "expiry"), time(store, "tested"),
            store.get("address"), time(store, "key_from"), time(store, "snooze"));
    }

    private static long time(Store store, String name) {
        String text = store.get(name);
        if (text == null) return 0;
        try { return Math.max(0, Long.parseLong(text)); } catch (NumberFormatException unreadable) { return 0; }
    }

    synchronized Snapshot get() { return now; }

    /** The record for this device, or an empty one: what was kept for another device is not this device's. */
    private Snapshot of(String pin) { return pin != null && pin.equals(now.pin) ? now : new Snapshot(pin, Choice.NONE, 0, 0, 0, 0, null, 0, 0); }

    private boolean replace(Snapshot next) {
        if (!store.commit(next.toMap())) return false;
        now = next;
        return true;
    }

    // --- the card ------------------------------------------------------------------------------------------------------------------

    /**
     * A task of this device ended well (exit 0). The first one is when the card is offered (D31: "after the first task succeeds"); later
     * ones change nothing. A record kept for another device is dropped. False if it could not be saved (the card then shows no more
     * than it did).
     */
    synchronized boolean taskSucceeded(String pin, long nowMillis) {
        if (pin == null) return false;
        Snapshot before = of(pin);
        if (before.firstTask > 0) return true;
        return replace(new Snapshot(pin, before.choice, nowMillis, before.battery, before.expiry, before.tested, before.address, before.keyFrom, before.snoozedUntil));
    }

    synchronized Status status(String pin) {
        Snapshot s = of(pin);
        if (s.tested > 0) return Status.WORKS;
        if (s.choice == Choice.STARTED) return Status.NOT_TESTED;
        if (s.choice == Choice.ONLY_HOME) return Status.ONLY_HOME;
        return s.firstTask > 0 ? Status.OFFER : Status.NOT_OFFERED;
    }

    /** The card shows on the home screen and under a finished task: a task has succeeded and the user has not answered yet. */
    synchronized boolean cardVisible(String pin) { return status(pin) == Status.OFFER; }

    /** True once the user has finished the setup (the test passed): "set up" for the failure wording. */
    synchronized boolean setUp(String pin) { return of(pin).tested > 0; }

    /** True while the stored answer is "Only at home". */
    synchronized boolean onlyAtHome(String pin) { return of(pin).choice == Choice.ONLY_HOME && of(pin).tested == 0; }

    /** "Only at home": a stored answer, not a refusal for ever. */
    synchronized boolean chooseOnlyAtHome(String pin) {
        if (pin == null) return false;
        Snapshot s = of(pin);
        if (s.choice == Choice.STARTED || s.tested > 0) return true; // never undoes a started setup
        return replace(new Snapshot(pin, Choice.ONLY_HOME, s.firstTask, s.battery, s.expiry, s.tested, s.address, s.keyFrom, s.snoozedUntil));
    }

    /** "Show me" or the entry's button: the setup is started. Kept so that "Away access not yet tested" shows until the test passes. */
    synchronized boolean start(String pin) {
        if (pin == null) return false;
        Snapshot s = of(pin);
        if (s.choice == Choice.STARTED) return true;
        return replace(new Snapshot(pin, Choice.STARTED, s.firstTask, s.battery, s.expiry, s.tested, s.address, s.keyFrom, s.snoozedUntil));
    }

    // --- the checklist -------------------------------------------------------------------------------------------------------------

    /** The state of one row of the checklist screen. */
    enum Mark {
        /** Rows 1, 2 and 5 before the test passes: nothing can be shown yet. */
        WAITING,
        /** Ticked by the app: a request reached the device at its Tailscale address. */
        CHECKED_BY_APP,
        /** A manual row the user has not confirmed. */
        TO_DO,
        /** A manual row the user confirmed: not checked by the app. */
        CONFIRMED_BY_USER
    }

    synchronized Mark battery(String pin) { return of(pin).battery > 0 ? Mark.CONFIRMED_BY_USER : Mark.TO_DO; }

    synchronized Mark expiry(String pin) { return of(pin).expiry > 0 ? Mark.CONFIRMED_BY_USER : Mark.TO_DO; }

    /** Rows 1 (agent device), 2 (this phone) and 5 (the test): the app ticks them together, only when the test has passed. */
    synchronized Mark tested(String pin) { return of(pin).tested > 0 ? Mark.CHECKED_BY_APP : Mark.WAITING; }

    synchronized boolean confirm(String pin, Row row, long nowMillis) {
        if (pin == null) return false;
        Snapshot s = of(pin);
        if (row == Row.BATTERY) return replace(new Snapshot(pin, s.choice == Choice.NONE ? Choice.STARTED : s.choice, s.firstTask, nowMillis, s.expiry, s.tested, s.address, s.keyFrom, s.snoozedUntil));
        // Expiry turned off: the reminder is not needed any more.
        return replace(new Snapshot(pin, s.choice == Choice.NONE ? Choice.STARTED : s.choice, s.firstTask, s.battery, nowMillis, s.tested, s.address, s.keyFrom, s.snoozedUntil));
    }

    /** The user says the confirmation was wrong (or expiry was turned back on): the row is to do again. */
    synchronized boolean unconfirm(String pin, Row row) {
        if (pin == null || !pin.equals(now.pin)) return false;
        Snapshot s = now;
        return replace(new Snapshot(pin, s.choice, s.firstTask, row == Row.BATTERY ? 0 : s.battery, row == Row.EXPIRY ? 0 : s.expiry, s.tested, s.address, s.keyFrom, s.snoozedUntil));
    }

    /**
     * The at-home test passed: a fresh authenticated request reached the device at {@code address}, with Wi-Fi off. The first pass starts
     * the reminder's clock (the key is about as old as the setup; the app cannot see the real date, so the words say "about").
     */
    synchronized boolean testPassed(String pin, String address, long nowMillis) {
        if (pin == null) return false;
        Snapshot s = of(pin);
        // The key-expiry clock is the device's Tailscale key: it starts only on a pass at the device's own Tailscale address, not on one through another Tailscale device (review of #199).
        boolean ownKey = address != null && Addresses.kind(address) == Addresses.Kind.TAILSCALE;
        return replace(new Snapshot(pin, Choice.STARTED, s.firstTask, s.battery, s.expiry, nowMillis, address, s.keyFrom > 0 ? s.keyFrom : ownKey ? nowMillis : 0, s.snoozedUntil));
    }

    // --- the key-expiry reminder ---------------------------------------------------------------------------------------------------

    /**
     * Whether the reminder shows now: the away setup was tested, the user has not said key expiry is off for the agent device, it is at
     * least {@link #REMINDER_AFTER_DAYS} days since the clock began, and it is not snoozed. Counted from the first passed test, or from
     * "I signed in again".
     */
    synchronized boolean reminderDue(String pin, long nowMillis) {
        Snapshot s = of(pin);
        if (s.tested <= 0 || s.expiry > 0 || s.keyFrom <= 0) return false;
        return nowMillis - s.keyFrom >= REMINDER_AFTER_DAYS * DAY_MILLIS && nowMillis >= s.snoozedUntil;
    }

    /** Whole days since the reminder's clock began (0 if it never did). */
    synchronized int daysSinceKeyStart(String pin, long nowMillis) {
        Snapshot s = of(pin);
        return s.keyFrom <= 0 ? 0 : (int) Math.max(0, (nowMillis - s.keyFrom) / DAY_MILLIS);
    }

    synchronized boolean snoozeReminder(String pin, long nowMillis) {
        if (pin == null || !pin.equals(now.pin)) return false;
        Snapshot s = now;
        return replace(new Snapshot(pin, s.choice, s.firstTask, s.battery, s.expiry, s.tested, s.address, s.keyFrom, nowMillis + SNOOZE_MILLIS));
    }

    /** "I signed in again": the 180 days start over. */
    synchronized boolean signedInAgain(String pin, long nowMillis) {
        if (pin == null || !pin.equals(now.pin)) return false;
        Snapshot s = now;
        return replace(new Snapshot(pin, s.choice, s.firstTask, s.battery, s.expiry, s.tested, s.address, nowMillis, 0));
    }

    /** Forgets everything (the phone was paired with another device, or a test run starts clean). */
    synchronized boolean clear() { return replace(EMPTY); }

    // --- rules that need no state --------------------------------------------------------------------------------------------------

    /** What the test needs before it may count. */
    enum Gate { OPEN, WIFI_ON, NO_MOBILE_DATA }

    /** An IPv4 address of this phone with the prefix length its network really has (from Android's LinkProperties, not assumed). */
    static final class Addr {
        final String ip;
        final int prefix;

        Addr(String ip, int prefix) { this.ip = ip; this.prefix = prefix; }
    }

    /**
     * One of the phone's networks that is not a VPN (Tailscale's own network is left out: it is the thing under test). {@code internet} is
     * Android's INTERNET capability: only a cellular network that has it counts as "mobile data". A Wi-Fi network counts as Wi-Fi whether or
     * not it has it, so a Wi-Fi network that only reaches the home LAN still stops the test. {@code validated} is Android's
     * NET_CAPABILITY_VALIDATED: the system probed the network and found real access to the internet (a captive portal or a Wi-Fi with no
     * route out does not have it). It decides whether the failure wording may blame the road to the device or must say that this phone
     * itself is offline ({@link #outage}).
     */
    static final class Net {
        final boolean wifi, cellular, internet, validated;
        final List<Addr> addresses;

        Net(boolean wifi, boolean cellular, boolean internet, boolean validated, List<Addr> addresses) {
            this.wifi = wifi; this.cellular = cellular; this.internet = internet; this.validated = validated; this.addresses = addresses;
        }
    }

    /** The phone's network, as far as the app can see it. Android's is {@link AndroidNetwork}; tests and the scripted link give canned ones. */
    interface Network {
        /** The phone's non-VPN networks now. */
        List<Net> networks();

        /** How many times a Wi-Fi or cellular network has appeared or gone since the app began watching. Two equal readings: no change between. */
        long changes();

        /** True only if the watching behind {@link #changes} is really running (every registration worked). If false, equal readings mean nothing. */
        boolean observing();

        /** Tailscale on this phone: installed or not, and whether a VPN carries a Tailscale address. A quick local read. */
        TailscaleState tailscale();

        /** A reverse lookup of {@code ipv4} at Tailscale's own resolver ({@link MagicDns}). Waits on the network: a worker thread only. */
        MagicDns.Reply reverse(String ipv4);
    }

    static boolean wifiPresent(List<Net> networks) {
        for (Net each : networks) if (each.wifi) return true;
        return false;
    }

    static boolean mobileData(List<Net> networks) {
        for (Net each : networks) if (each.cellular && each.internet) return true;
        return false;
    }

    /** True if any of the phone's own (non-VPN) networks has validated internet. No network at all (airplane mode, no signal) is false. */
    static boolean phoneHasInternet(List<Net> networks) {
        for (Net each : networks) if (each.validated) return true;
        return false;
    }

    /**
     * The at-home test only proves "away" when this phone is not on Wi-Fi at all and has mobile data: a request over Wi-Fi proves nothing about
     * the trip. Wi-Fi first (turning it off is the user's step), then mobile data.
     */
    static Gate gate(List<Net> networks) {
        if (wifiPresent(networks)) return Gate.WIFI_ON;
        if (!mobileData(networks)) return Gate.NO_MOBILE_DATA;
        return Gate.OPEN;
    }

    /** Where this phone is, as far as the app can tell. It cannot tell "home" from another network that uses the same private addresses. */
    enum Place {
        /** No Wi-Fi at all, or a Wi-Fi network whose addresses do not include any private address of the device's: not the device's Wi-Fi. */
        NOT_HOME,
        /** On Wi-Fi whose subnet (its real prefix) holds a private address of the device, or the app cannot see enough to say otherwise. Unsure, not proof of home. */
        MAYBE_HOME
    }

    static Place place(List<Net> networks, List<String> deviceAddresses) {
        boolean anyWifi = false;
        boolean deviceHasLan = false;
        if (deviceAddresses != null) for (String device : deviceAddresses) if (Addresses.kind(device) == Addresses.Kind.LAN) deviceHasLan = true;
        for (Net each : networks) {
            if (!each.wifi) continue;
            anyWifi = true;
            if (!deviceHasLan || each.addresses == null || each.addresses.isEmpty()) return Place.MAYBE_HOME; // not enough to say it is another network
            for (Addr mine : each.addresses) {
                for (String device : deviceAddresses) {
                    if (Addresses.kind(device) == Addresses.Kind.LAN && sameSubnet(mine.ip, mine.prefix, device)) return Place.MAYBE_HOME;
                }
            }
        }
        return Place.NOT_HOME; // no Wi-Fi, or only Wi-Fi networks that do not hold the device's address
    }

    /** True if {@code other} is in the network of {@code ip} with the given prefix length. False for anything that is not an IPv4 address. */
    static boolean sameSubnet(String ip, int prefix, String other) {
        if (prefix < 0 || prefix > 32 || !Addresses.wellFormed(ip) || !Addresses.wellFormed(other)) return false;
        long mask = prefix == 0 ? 0 : (0xFFFFFFFFL << (32 - prefix)) & 0xFFFFFFFFL;
        return (toInt(ip) & mask) == (toInt(other) & mask);
    }

    private static long toInt(String dotted) {
        long out = 0;
        for (String part : dotted.split("\\.")) out = (out << 8) | Integer.parseInt(part);
        return out;
    }

    /** Which sentence the connection state shows when the phone has not reached the device for a while. */
    enum Failure {
        /** The ordinary "check that it has power and Wi-Fi" wording: on the device's Wi-Fi (or unsure), and nothing to point to. */
        ORDINARY,
        /** Unsure whether it is home, never set up and not "Only at home": the ordinary wording and one conditional line pointing to the setup. */
        ORDINARY_WITH_SETUP_HINT,
        /** Unsure whether it is home, and set up: the ordinary wording and one conditional line pointing to Tailscale on this phone, with Open Tailscale. */
        ORDINARY_WITH_TAILSCALE_HINT,
        /** Not on the device's Wi-Fi, never set up, and the user has not said "Only at home": point to the setup. */
        AWAY_NEVER_SET_UP,
        /** Not on the device's Wi-Fi, and the stored answer is "Only at home". */
        AWAY_ONLY_HOME,
        /** Not on the device's Wi-Fi, and set up (the test passed once): check Tailscale on this phone first. */
        AWAY_SET_UP,
        /**
         * Not on the device's Wi-Fi, set up, and this phone's own Tailscale is on: the phone side is fine, so the device is the one to look at (owner, 25 November
         * 2026). Only after the same wait as the other away sentences, and only while
         * a screen of the app is open: this app sends no notification and runs nothing in the background.
         */
        AWAY_DEVICE_TAILSCALE,
        /** Not on the device's Wi-Fi, and this phone itself has no validated internet: say so, and point to nothing else (owner, 28 October 2026). Never for a phone that may be on the device's Wi-Fi. */
        NO_INTERNET
    }

    /** How long a phone that is plainly not at home (and online) waits before the away sentence: long enough for a brief loss, short enough to be useful. */
    static final long AWAY_WAIT_MILLIS = 30_000;
    /** How long any other phone waits before the "still can't reach" sentence: on the device's Wi-Fi or unsure, a longer wait is expected (a restart, a lease). */
    static final long HOME_WAIT_MILLIS = 5 * 60_000L;

    /**
     * What the connection state shows after {@code waitedMillis} of RECONNECTING, or null while it is too early for a long-outage sentence.
     * Owner, 28 October 2026: away from the home Wi-Fi (on mobile data or another network) the sentence may come after about 30 seconds, but
     * only if this phone really has internet (validated); with none, the sentence says so. On the device's Wi-Fi, or when the app cannot tell,
     * the wait stays 5 minutes and internet is not looked at (see {@link #failure}).
     */
    Failure outage(String pin, long waitedMillis, List<Net> networks, List<String> deviceAddresses) {
        return outage(pin, waitedMillis, networks, deviceAddresses, null);
    }

    /**
     * The same, knowing this phone's own Tailscale ({@code phone}, null when it was not read): an away, set-up phone whose Tailscale is on (CONNECTED) gets
     * {@link Failure#AWAY_DEVICE_TAILSCALE} (the device's side) instead of {@link Failure#AWAY_SET_UP} (this phone's side first). Any other state keeps AWAY_SET_UP.
     */
    Failure outage(String pin, long waitedMillis, List<Net> networks, List<String> deviceAddresses, TailscaleState.Presence phone) {
        Place place = place(networks, deviceAddresses);
        if (waitedMillis < (place == Place.NOT_HOME ? AWAY_WAIT_MILLIS : HOME_WAIT_MILLIS)) return null;
        Failure failure = failure(pin, place, phoneHasInternet(networks));
        return failure == Failure.AWAY_SET_UP && phone == TailscaleState.Presence.CONNECTED ? Failure.AWAY_DEVICE_TAILSCALE : failure;
    }

    /**
     * D31: the failure message "should point to it if it's not on the home network". A phone that is plainly not on the device's Wi-Fi and has no
     * validated internet of its own is told so instead of being pointed to Tailscale. A phone that may be on the device's Wi-Fi keeps the ordinary
     * checks whatever Android says about internet: a home network can reach the device without reaching the public internet (review of
     * 28 October 2026, fix check 2), so "no internet" would blame the wrong thing and hide "check that it has power and Wi-Fi".
     */
    Failure failure(String pin, Place place, boolean phoneHasInternet) {
        if (place == Place.NOT_HOME && !phoneHasInternet) return Failure.NO_INTERNET;
        return choose(pin, place);
    }

    private Failure choose(String pin, Place place) {
        if (place == Place.MAYBE_HOME) {
            if (setUp(pin)) return Failure.ORDINARY_WITH_TAILSCALE_HINT; // a visited network that resembles home must not hide the Tailscale check
            return onlyAtHome(pin) ? Failure.ORDINARY : Failure.ORDINARY_WITH_SETUP_HINT;
        }
        if (setUp(pin)) return Failure.AWAY_SET_UP;
        if (onlyAtHome(pin)) return Failure.AWAY_ONLY_HOME;
        return Failure.AWAY_NEVER_SET_UP;
    }
}
