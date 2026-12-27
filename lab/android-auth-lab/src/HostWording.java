package com.vokativ.phoneagent.authlab;

import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;

/**
 * Every sentence the spare device's own screens show: the dashboard (HostActivity), the Pair screen (PairActivity) and Settings and about
 * (HostSettingsActivity). Kept apart from {@link Wording}, which holds the first run's and the phone's words (note 34 sections 5.2 and 6, built in the
 * host dashboard PR). Terms follow D61: the home device is called by its own name, else "your spare phone or tablet"; "this device" and "this phone"
 * for the one in hand; "agent" only for the AI program. Plain Java, no Android classes, so the workstation tests read it. Where a sentence is also the first
 * run's or the phone's, the screens keep using {@link Wording}'s constant instead of copying it.
 */
final class HostWording {
    private HostWording() { }
    /** The marks on screen: a back arrow, a chevron after a value that opens a page, and the "!" inside an amber disc. */
    static final String BACK_ARROW = "\u2190", CHEVRON = "\u203a", PROBLEM_MARK = "!";

    static String withChevron(String value) { return value + "  " + CHEVRON; }

    // --- the dashboard ------------------------------------------------------------------------------------------------------------
    static final String SETTINGS = "Settings";
    static final String BACK = "Back";
    /** The visible Back button of the first run and of the pages the dashboard opens (R5-04: Back goes to the previous step, never out of the app). */
    static final String BACK_BUTTON = BACK_ARROW + " " + BACK;

    /** The title: the device's own name, else "Your spare phone or tablet". */
    static String title(String device) { return Wording.capital(Wording.spare(device)); }

    /** The battery on the title line: "82 % · charging", "41 % · not charging"; "" when the level cannot be read. */
    static String battery(Integer level, Boolean charging) {
        if (level == null) return "";
        if (charging == null) return level + " %";
        return level + " % \u00b7 " + (charging ? "charging" : "not charging");
    }

    /** The verdict's first line; {@code agent} names the working agent (null: unknown), {@code since} is when it started (0: unknown). */
    static String verdict(HostStatus.Kind kind, String agent, int waiting, Integer battery, long since, ZoneId zone) {
        switch (kind) {
            case ANDROID_LIMITING: return "Android is limiting this app.";
            case LOW_POWER_STANDBY: return "Low Power Standby is pausing this app.";
            case START_REFUSED: return "Always on could not start.";
            case NOT_RUNNING: return "Always on is not running.";
            case ALWAYS_OFF: return "Always on is off.";
            case WAITING: return waiting == 1 ? "A task is waiting for your answer." : waiting + " tasks are waiting for your answer.";
            case CHECKING_SIGN_IN: return "Checking a sign-in";
            case WORKING: {
                String who = agent == null ? "A task" : agent;
                return since > 0 ? who + " is working \u00b7 since " + time(since, zone) : who + " is working";
            }
            case NOTIFICATIONS_OFF: return "Notifications are off.";
            case BATTERY_LOW: return battery == null ? "The battery is low." : "Battery is at " + battery + " %.";
            case NO_PHONE: return "No phone is paired yet.";
            case NOTHING_SIGNED_IN: return "Ready, but no agent is signed in.";
            case STARTING: return "Getting ready\u2026";
            default: return "Ready for tasks";
        }
    }

    /** The verdict's second line: what it means, or what to do. */
    static String verdictDetail(HostStatus.Kind kind) {
        switch (kind) {
            case ANDROID_LIMITING: return "Your agents may stop.";
            case LOW_POWER_STANDBY: return "It pauses apps when the screen is off. Your agents may stop.";
            case START_REFUSED: return "Android refused it, or this app could not get ready. Try Start again.";
            case NOT_RUNNING: return "The setting is on, but nothing is running. Your agents are not ready.";
            case ALWAYS_OFF: return "This device does not keep your agents ready.";
            case WAITING: return "Answer on your phone.";
            case CHECKING_SIGN_IN: return "This takes a moment.";
            case WORKING: return "";
            case NOTIFICATIONS_OFF: return "You won't be told when it stops.";
            case BATTERY_LOW: return "Plug this device in.";
            case NO_PHONE: return "Pair the phone you carry, then send tasks from it.";
            case NOTHING_SIGNED_IN: return "Sign in from your phone.";
            case STARTING: return "";
            default: return "Send one from the phone you carry.";
        }
    }

    static String verdictCapacity(HostStatus.Kind kind, long freeKb) {
        return (kind == HostStatus.Kind.READY || kind == HostStatus.Kind.WORKING) ? freeMemory(freeKb) : "";
    }

    static String freeMemory(long freeKb) {
        if (freeKb <= 0) return "";
        if (freeKb >= 1_000_000L) return String.format(Locale.US, "%.1f GB RAM free", freeKb / 1_048_576.0);
        return Math.max(1L, freeKb / 1024) + " MB RAM free";
    }

    /** The one filled button's label for a fix; "" for none. */
    static String fix(HostStatus.Fix fix) {
        switch (fix) {
            case TURN_ON: return "Turn on Always on";
            case START: return "Start";
            case APP_SETTINGS: return Wording.OPEN_APP_SETTINGS;
            case BATTERY_SETTINGS: return "Open battery settings";
            case NOTIFICATION_SETTINGS: return "Open notification settings";
            case PAIR: return PAIR_A_PHONE;
            default: return "";
        }
    }

    private static String time(long millis, ZoneId zone) {
        return DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT).format(ZonedDateTime.ofInstant(Instant.ofEpochMilli(millis), zone));
    }

    // --- Tasks ---------------------------------------------------------------------------------------------------------------------
    static final String TASKS = "Tasks";

    /**
     * The number on one tile of the Tasks card; "?" when it could not be read (never 0). The tiles are the phone's four groups with the same words
     * ({@link AcpWording#groupName}) and the same numbers, finished tasks included (owner, 20 November 2026, #141 R7-02).
     */
    static String tileNumber(Integer count) { return count == null ? "?" : Integer.toString(count); }

    /** A tile for a screen reader: "Done, 5"; "Needs you, unknown". */
    static String tileSpoken(String label, Integer count) { return described(label, count == null ? "unknown" : Integer.toString(count)); }

    /** Under the tiles: how many of "Working on it" are waiting in line; "" for none. */
    static String inLineNote(Integer inLine) {
        if (inLine == null || inLine == 0) return "";
        return inLine == 1 ? "1 is waiting in line." : inLine + " are waiting in line.";
    }

    /** Under the tiles: what the numbers cover. Linux mode is mentioned only where it is offered and the device can have it. */
    static String taskNote(boolean mentionLinux, boolean linuxCounted) {
        String titles = "Task titles are on your phone, not here.";
        if (!mentionLinux) return titles;
        return linuxCounted ? "Linux mode is included. " + titles : "Linux mode: not counted. " + titles;
    }

    /** "2 active · 1 in line · up to 3 at once": {@code active} is every task that holds a slot (working, or waiting for an approval), as the broker counts them. */
    static String tasksCapacity(Integer active, Integer inLine, int maxTasks) {
        if (maxTasks <= 0) return "";
        String cap = "up to " + maxTasks + " at once";
        if (active == null || inLine == null || (active == 0 && inLine == 0)) return cap;
        return active + " active \u00b7 " + inLine + " in line \u00b7 " + cap;
    }

    static final String TASKS_UNREADABLE = "This device could not read its tasks just now.";

    // --- Phones --------------------------------------------------------------------------------------------------------------------
    static final String PHONES = "Phones";
    static final String EMULATOR_NAME = "Android Emulator";
    private static boolean isEmulatorModel(String name) {
        if (name == null) return false;
        String low = name.trim().toLowerCase(Locale.ROOT);
        return low.startsWith("sdk_gphone") || low.startsWith("android sdk built for") || low.matches("emu\\d+.*");
    }
    static String phoneDisplayName(String raw) {
        if (raw == null || raw.trim().isEmpty()) return Wording.PHONE_NAME_FALLBACK;
        return isEmulatorModel(raw) ? EMULATOR_NAME : raw.trim();
    }
    static String phoneModelTag(String raw) { return isEmulatorModel(raw) ? "(" + raw.trim() + ")" : ""; }
    static final String PAIR_A_PHONE = "Pair a phone";
    static final String NOT_RECORDED_YET = "Not recorded yet";
    static final String UNPAIRED_LAST = "Unpairing removes this phone's access. Sign-ins and task history stay on this device.";

    static String phonesCount(int paired) { return paired == 0 ? "none paired" : paired + " paired"; }

    /**
     * A phone's last contact: the last successful, authenticated exchange (not "online", not "a task worked). "last contact just now", "… 5 min ago",
     * "… 3 h ago" within the day, "… yesterday", else the date ("last contact 3 Nov"). {@link #NOT_RECORDED_YET} for an older pairing (0).
     */
    static String lastContact(long contactMillis, long nowMillis, ZoneId zone, Locale locale) {
        if (contactMillis <= 0) return NOT_RECORDED_YET;
        long seconds = Math.max(0, (nowMillis - contactMillis) / 1000);
        if (seconds < 60) return "last contact just now";
        long minutes = seconds / 60;
        LocalDate then = Instant.ofEpochMilli(contactMillis).atZone(zone).toLocalDate(), today = Instant.ofEpochMilli(nowMillis).atZone(zone).toLocalDate();
        if (minutes < 60) return "last contact " + minutes + " min ago";
        if (then.equals(today)) return "last contact " + minutes / 60 + " h ago";
        if (then.equals(today.minusDays(1))) return "last contact yesterday";
        return "last contact " + DateTimeFormatter.ofPattern(then.getYear() == today.getYear() ? "d MMM" : "d MMM yyyy", locale).format(then);
    }

    // --- Sign-ins ------------------------------------------------------------------------------------------------------------------
    static final String SIGN_INS = "Sign-ins";
    static final String SIGN_IN_CONFIRMED = "Signed in";
    static final String SIGN_IN_NOT_CONFIRMED = "Not confirmed yet";
    static String described(String label, String value) { return label + ", " + value; }
    static final String SIGN_IN_UNREADABLE = "Unreadable";
    static final String SIGN_INS_UNREADABLE = "This device could not read its sign-ins just now.";
    static final String LEGEND_CONFIRMED = "signed in";
    static final String LEGEND_NOT_CONFIRMED = "not confirmed yet";
    static final String LEGEND_NOT_SIGNED_IN = "not signed in";
    static final String LINUX_SIGN_INS = "Agents signed in inside Linux mode are not listed here.";

    /** "2 signed in · 1 not confirmed", "none signed in". */
    static String signInSummary(int confirmed, int notConfirmed) {
        if (confirmed == 0 && notConfirmed == 0) return "none signed in";
        return notConfirmed == 0 ? confirmed + " signed in" : confirmed + " signed in \u00b7 " + notConfirmed + " not confirmed";
    }

    /** The folded agents that are not signed in: "3 more: sign in from your phone"; "No agent is signed in. Sign in from your phone." when none is listed above. */
    static String signInFold(int hidden, boolean anyListed) {
        return anyListed ? hidden + " more: sign in from your phone" : "No agent is signed in. Sign in from your phone.";
    }

    // --- Staying on ----------------------------------------------------------------------------------------------------------------
    static final String STAYING_ON = "Staying on";
    static final String ALWAYS_ON = "Always on";
    static final String START = "Start";
    static final String NOTIFICATIONS = "Notifications";
    static final String BATTERY_AND_MEMORY = "Battery and memory";
    static final String SCREEN_LOCK = "Screen lock";
    static final String OK_ALLOWED = "Allowed";
    static final String NOTIFICATIONS_BLOCKED = "Off";
    static final String UNKNOWN = "Unknown";
    static final String NOT_LIMITED = "Not limited";
    static final String LIMITED = "Limited";
    static final String LOW_POWER_STANDBY = "Low Power Standby";
    static final String LOCK_SET = "Set";
    static final String LOCK_UNSET = "Not set";
    static final String ANDROID_STOP = "Android's own Stop button, in the notification list on Android 13 and later, closes the app and leaves this switch as it is.";
    static final String NOTIFICATIONS_OFF_HELP = "You won't be told when your agents stop. Open Android's notification settings for this app.";
    static final String RESTRICTED_HELP = "Android is limiting this app in the background. Open the app's settings, then Battery, and choose Unrestricted.";
    static final String LOW_POWER_STANDBY_HELP = "Low Power Standby pauses this app when the screen is off. Open Android's battery settings to change it.";
    static final String LOCK_UNSET_HELP = "Anyone who picks this device up can use your agents' sign-ins.";

    /** The Always on row's sentence for its state. */
    static String alwaysOn(HostStatus.AlwaysOnState state, boolean switchOn) {
        switch (state) {
            case OFF: return "Off. This device does not keep your agents ready.";
            case STARTING: return "Starting\u2026";
            case READY: return "On. Your agents stay ready when no task is running.";
            case WORKING: return switchOn ? "On. A task is working now." : "Off. The task now running will finish; after that this device no longer keeps your agents ready.";
            case REFUSED: return "Start refused. Android or this app could not start it.";
            default: return "Not running. The setting is on, but nothing is running.";
        }
    }

    static final String TURN_OFF_WHILE_WORKING = "A task is working now. If you turn Always on off, it finishes first. After that this device no longer keeps your agents ready.";
    static final String TURN_OFF = "Turn off";

    /** The Staying on count: "4 of 4 fine" when all rows are fine, else "3 of 4". */
    static String stayingCount(int fine, int rows) { return fine == rows ? fine + " of " + rows + " fine" : fine + " of " + rows; }

    // --- Away from home ------------------------------------------------------------------------------------------------------------
    static final String AWAY = "Away from home";

    // --- the Pair screen -----------------------------------------------------------------------------------------------------------
    static final String PAIR_TITLE = "Pair a phone";
    static final String DONT_HAVE_APP = "Don't have the app yet?";
    static final String PAIRED_DONE = "Done";

    /** The end state: "Paired with Alex's Pixel 9"; a phone with no name is "your phone". */
    static String pairedWith(String phoneName) {
        String name = phoneName == null ? "" : phoneName.trim();
        return "Paired with " + (name.isEmpty() ? "your phone" : name);
    }

    // --- Settings and about --------------------------------------------------------------------------------------------------------
    static final String SETTINGS_TITLE = "Settings and about";
    static final String AGENTS_ON_DEVICE = "Agents on this device";
    static final String LICENCES = "Licences";
    static final String PRIVACY = "Privacy policy";
    static final String PRIVACY_NOTE = "What leaves your devices, and what reaches us. Opens in the browser.";
    /** Under the Licences row (the owner's own sentence, 13 November 2026; the same words as the phone's Settings, which keeps its own copy). */
    static final String LICENCES_NOTE = "Based on a lot of good work from the open source community. Here are the licences.";
    static final String CHANGE_PURPOSE = "Change what this device is for";
    /** Under that row, like the Licences note under its row (R7-13: two separate rows, each with its own line). */
    static final String CHANGE_PURPOSE_NOTE = "Choose again: spare phone or tablet, or the phone you carry.";
    static final String LINUX_MODE = "Linux mode";
    static final String LINUX_ENROLLED = "Set up";
    static final String LINUX_NOT_ENROLLED = "Not set up";
    static final String UPDATES_PLAY = "Updated with the app, through Google Play.";
    static final String UPDATES_OTHER = "Updated when you install a newer version of the app.";
    static final String VERSION_UNKNOWN = "not known";
    static final String CHANGE_PURPOSE_ASK = "Change what this device is for? Sminarium will ask again whether this is your spare phone or tablet, or the phone you carry. "
        + "Nothing is signed out, and phones that are paired stay paired until you unpair them.";
    static final String CHANGE = "Change";

    static String appVersion(String version) { return "Sminarium version " + (version == null || version.isEmpty() ? VERSION_UNKNOWN : version); }

    static String agentVersion(String version) { return version == null || version.isEmpty() ? VERSION_UNKNOWN : version; }

    // Tasks at once (D86)
    static final String TASKS_LESS = "\u2212", TASKS_PLUS = "+", TASKS_FEWER = "One task fewer at once", TASKS_MORE = "One task more at once";
    static final String TASKS_TITLE = "Tasks at once";
    static final String TASKS_NOTE = "More tasks at once use more memory and battery. A task past the number waits in line.";
    static final String TASKS_TOO_MUCH = "This may be too much for this device.";
    static String tasksSuggested(int suggested) { return "Suggested for this device: " + suggested + "."; }
    static String tasksChosen(int chosen, boolean isSuggestion) { return chosen + (isSuggestion ? " (suggested)" : ""); }
}
