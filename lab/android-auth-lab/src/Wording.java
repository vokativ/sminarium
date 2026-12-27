package com.vokativ.phoneagent.authlab;

/**
 * Every sentence the phone client shows (docs/PHONE_CLIENT.md section 6.1 and docs/PHONE_FLOW.md), in one place so the owner can
 * review and edit the wording without touching a screen. The activities and views (FirstRunActivity, PhoneActivity, ScanActivity,
 * QrView) hold no user-visible text of their own: tests/test_wording.py fails if one does. Plain Java, no Android classes.
 *
 * The numbered drafts of section 6.1 keep their text word for word; the strings under "Added" are what a screen needs that the
 * drafts do not give (buttons, small states, errors) and are as open to the owner's review as the drafts. What a harness or the
 * job server sends (a link, a device code, an account state) is data, not wording, and is shown as it arrives.
 */
final class Wording {
    private Wording() { }

    // --- Shared buttons ---------------------------------------------------------------------------------------------------------
    static final String CONTINUE = "Continue";
    static final String CANCEL = "Cancel";
    static final String DONE = "Done";

    // --- 6.1 item 1: role (A1) ----------------------------------------------------------------------------------------------------
    static final String ROLE_TITLE = "What is this phone or tablet for?";
    static final String ROLE_DEVICE = "This is my spare phone or tablet";
    static final String ROLE_PHONE = "This is the phone I carry";
    /** R1-01: what the whole thing is for, for someone who has never used an agent. */
    static final String ROLE_GLOSS = "Sminarium puts an **AI agent** to work on a **spare phone or tablet**.\n"
        + "It stays **at home, plugged in**, and works through your tasks while you are away.\n"
        + "You give it tasks from **the phone you carry**.\n"
        + "An agent is a helper, like ChatGPT.";
    static final String ROLE_DEVICE_CAPTION = "Stays at home, plugged in. Your agents run here.";
    static final String ROLE_PHONE_CAPTION = "Goes with you. You give your agents tasks from here.";
    /** R1-01: the two-role pictures (Art, docs/ART_STYLE.md), for the screen reader. */
    static final String ROLE_ART_DEVICE = "Picture of a spare tablet plugged in at home";
    static final String ROLE_ART_PHONE = "Picture of the phone you carry, with a tasks bubble and a dotted line to home";

    // --- 6.1 items 2 and 3: Always on and notifications (A2) ---------------------------------------------------------------------
    static final String ALWAYS_ON_TITLE = "Keep your agents working when the screen is off";
    /** The turn-on screen's title (step 1 after the intro screen). */
    static final String ALWAYS_ON_SWITCH_TITLE = "Turn on keep running";
    /** On the home device's own screen (owner, 20 November 2026, #139 R5-05/R5-06: short lines, the consequence first). {@code device} is its own name. */
    static final String ALWAYS_ON_HOME = "Leave this device **plugged in at home**.";
    /** Why this device must stay on: the phone is not a server, it reaches this device only while the app is open there. */
    static final String ALWAYS_ON_PHONE = "Your phone connects to this device **only while Sminarium is open** on your phone.";
    /** "Step N of 4" over the first-run steps of the spare phone or tablet (Always on, Screen lock, Get the app, Pair). */
    static String stepOf(int step) { return "Step " + step + " of 4"; }
    /** The four step labels drawn under the step circles, in order (R1-07: "steps drawn, text more elevated"). */
    static final String STEP_NAME_1 = "Keep running";
    static final String STEP_NAME_2 = "Screen lock";
    static final String STEP_NAME_3 = "Get the app";
    static final String STEP_NAME_4 = "Pair";
    static final String ALWAYS_ON = "**Agents keep working** when the screen is off.";
    static final String ALWAYS_ON_WITHOUT = "Without this, **Android stops them** to save power.";
    static final String ALWAYS_ON_SWITCH = "Keep running when the screen is off (recommended)";
    /** R5-09/R5-11: the notice at the switch itself, where the choice is made. */
    static final String ALWAYS_ON_SWITCH_NOTE = "Turning this on makes **Android ask to allow notifications**.";
    static final String ALWAYS_ON_NOW_ON = "On: your agents keep working when the screen is off.";
    static final String ALWAYS_ON_NOW_OFF = "Off: Android may stop your agents when the screen is off.";
    /** R1-03, R5-08, R5-10 (owner, 11 and 20 November 2026): says before Android's pop-up that it is coming, bold, and what Allow does. */
    static final String NOTIFICATION_REASON = "**Android will ask to allow notifications.** Tap **Allow**. "
        + "It lets Sminarium show one small notice while your agents work, so you can see they are running.";
    static final String NOTIFICATION_TECH_TITLE = "Why Android asks (technical)";
    static final String NOTIFICATION_TECH = "To keep running with the screen off, an app must run as a foreground service, and Android requires a foreground service to show a notification "
        + "for as long as it runs. Since Android 13 an app must also ask your permission to post notifications. If you decline, Android may hide the notice, but the work can still run.";
    static final String ALWAYS_ON_FAILED = "Always on could not be saved. Try again.";

    // --- 6.1 item 4: screen lock (A3), asked as a question (owner, 11 November 2026, R1-04) ---
    static final String SCREEN_LOCK_TITLE = "Do you want a screen lock on this device?";
    static final String SCREEN_LOCK = "We recommend yes. Without a screen lock, anyone who picks this device up can use your agents' sign-ins. "
        + "Say no only if nothing else of yours is on it. After a restart you will need to unlock it once; your agents start by "
        + "themselves after that.";
    static final String LOCK_IS_SET = "A screen lock is set.";
    static final String LOCK_NOT_SET = "No screen lock is set.";
    static final String SET_SCREEN_LOCK = "Set a screen lock";
    static final String LOCK_DECLINE = "No, I don't want one";
    static final String LOCK_NO_SETTINGS = "This device would not open its screen-lock settings. Open Android's Settings, then Security, and set a lock there.";

    // --- 6.1 item 5: battery, only when the app finds a limit; item 16: autostart, only when suspected -------------------------------
    static final String BATTERY_LIMIT = "This device may stop your agents to save battery. Open Settings, then Apps, then this app, then Battery, "
        + "and choose Unrestricted.";
    static final String OPEN_APP_SETTINGS = "Open settings for this app";
    static final String AUTOSTART = "Sminarium may not have started by itself after the last restart. Open the app on this device once. "
        + "If it happens again, check the battery setting for this app.";

    // --- 6.1 items 6, 8, 9: network, reach, pairing (A4) -------------------------------------------------------------------------
    static final String PAIR_ON_DEVICE = "Open Sminarium on the phone you carry, choose \"This is the phone I carry\", and scan this code, or type the short code under it. It works once and for 5 minutes.";
    /** The short code under the QR (docs/PHONE_CLIENT.md section 3.1), above the code itself. */
    static final String TYPE_CODE_ON_PHONE = "Or type this code on your phone:";
    /** Said when the five tries of the typed code are used up; the QR code still works. */
    static final String CODE_USED_UP = "The typed code has had its tries. Scan the QR code, or tap \u201cGet a new code\u201d.";
    /**
     * Under the short code: where to look if the phone cannot find this device on its own. {@code places} are like 192.168.1.20:41234, the
     * Wi-Fi one first; a phone away from home uses the Tailscale one (100.x).
     */
    static String addressHint(java.util.List<String> places) {
        return "If your phone cannot find this device, tap \u201cType the address\u201d in Sminarium and enter " + String.join(" or ", places) + ".";
    }
    // R1-07 (owner, 11 November 2026): the step before the QR. The code opens the website, which links to the store (owner, 15 December 2026).
    static final String APP_PAGE = "https://sminarium.com/";
    static final String APP_TITLE = "Get the app on your phone";
    static final String APP_WHY = "The phone you carry needs Sminarium too. Scan this code with its camera: it opens sminarium.com, where you can get Sminarium from Google Play. Then come back here to pair.";
    static final String APP_QR_DESCRIPTION = "QR code that opens sminarium.com, where you can get Sminarium for your phone";
    static final String APP_ADDRESS = "Or open sminarium.com on that phone.";
    static final String APP_DONE = "Sminarium is on my phone";
    /** {@code phoneName} is the phone being unpaired (blank: "that phone"); {@code device} is the home device. */
    static String unpairConfirm(String phoneName, String device) {
        String phone = phoneName == null || phoneName.trim().isEmpty() ? "that phone" : phoneName.trim();
        return "Unpair " + phone + "? It will not reach " + spare(device) + " until it scans a new code.";
    }
    static final String UNPAIR = "Unpair";
    static final String GET_NEW_CODE = "Get a new code";
    static final String CODE_EXPIRED = "This code has expired. Tap \u201cGet a new code\u201d.";
    static final String CODE_FAILED = "This device could not make a pairing code. Try again.";
    static final String QR_DESCRIPTION = "Pairing code for your phone to scan";
    static final String LISTENER_STARTING = "Getting this device ready to pair…";

    // --- 6.1 item 7: away from home. The pairing screen no longer carries it (owner, 11 November 2026, R1-08 while you are only pairing): the phone's home screen and AwayActivity hold it. -------------------------------

    // --- 6.1 items 10, 11, 12: sign-in -----------------------------------------------------------------------------------------
    /** The title of the list of sign-ins (R6-19, R6-35, owner, 20 November 2026). */
    static final String SIGN_IN_LIST_TITLE = "Sign in";
    /** Under the list's title: one idea per line (R6-04). */
    static final String SIGN_IN_CHOICES = "Tap the account you have.\n**One is enough.** Some have free plans with small limits.";
    /** The one card home holds until a sign-in has worked (R2-07, "home sign-in first"). */
    static final String SETUP_SIGN_IN_TITLE = "Sign in to get started";
    static final String SETUP_SIGN_IN_WHY = "**One account is enough.**\nChatGPT, Claude, Google or Mistral.\nSome have free plans with small limits.";
    static final String SIGN_IN = "Sign in";
    static final String SHOW_MORE_AGENTS = "Show more agents";
    /** Under "Show more agents" the sign-in list says who makes Pi: {@link #MAKER_PI} (R6-08, R6-09, owner, 20 November 2026; no partnership is claimed). */
    static final String BACK_TO_HOME = "Back to home";
    /**
     * The sign-in screen's sentences carry Marked's mark-up (issue #125, R4-04, the owner): one thing per line, the action in **bold**. PhoneActivity shows them through Ui.marked.
     */
    static final String PROMPT_PASTE = "**Approve on the page.** It then shows a code.\n**Copy the code**, come back and paste it here.";
    static String busy(String device) { return capital(spare(device)) + " is busy with a task. Try again when it is done."; }
    /** R3-02 (owner's live check, 12 November 2026): a sign-in left open on the device holds it, and the phone said "busy with a task". It says what holds the device and offers to stop it. */
    static String signInRunning(String device) { return "Another sign-in is still running on " + spare(device) + "."; }
    /** The same, naming the agent when the device said which (owner, 12 November 2026, 6b). */
    static String signInRunning(String agent, String device) { return agent == null ? signInRunning(device) : "The " + agent + " sign-in is still running on " + spare(device) + "."; }
    /** 6b: what the phone says while it stops the other sign-in, after it, and when it could not. */
    static String stopping(String agent, String device) { return "Stopping the " + (agent == null ? "other" : agent) + " sign-in on " + spare(device) + "…"; }
    static String stoppedStarting(String agent) { return "Stopped. Starting the " + agent + " sign-in…"; }
    static String stopFailed(String agent, String device) {
        return "Could not stop the " + (agent == null ? "other" : agent) + " sign-in on " + spare(device) + ", so nothing new was started. Try again in a moment.";
    }
    static final String STOP_AND_START = "Stop it and start this one";

    /**
     * Card names (R2-10, owner, 11 November 2026): the agent's own name, and
     * the account it signs in with in that style. Pi with Claude has no card (R2-11): Anthropic bills it as extra usage, so a plain subscription fails.
     */
    static final String CODEX = "Codex";
    static final String CODEX_WITH = "ChatGPT from OpenAI";
    static final String CLAUDE_CODE = "Claude Code";
    static final String CLAUDE_WITH = "Claude from Anthropic";
    static final String ANTIGRAVITY = "Antigravity";
    static final String ANTIGRAVITY_WITH = "Gemini from Google";
    static final String PI = "Pi";
    static final String PI_WITH = "ChatGPT from OpenAI";
    static final String OH_MY_PI = "Oh My Pi";
    static final String OH_MY_PI_WITH = "ChatGPT from OpenAI";
    static final String MISTRAL_VIBE = "Mistral Vibe";
    static final String MISTRAL_VIBE_WITH = "Le Chat from Mistral AI";
    static final String PROMPT_OPEN_LINK = "**Open the link and sign in to Mistral.**\nNothing to paste back.";

    /**
     * Who makes the agent, said on the agent's own sign-in screen (R6-09, owner, 20 November 2026; Pi is made by
     * Earendil and OpenAI lists it as an official "Sign in with ChatGPT" open-source integration, learn.chatgpt.com/docs/sign-in-with-chatgpt, read
     * 20 November 2026). No partnership with Sminarium is claimed anywhere.
     */
    static final String MAKER_CODEX = "**Codex is made by OpenAI.**";
    static final String MAKER_CLAUDE = "**Claude Code is made by Anthropic.**";
    static final String MAKER_ANTIGRAVITY = "**Antigravity is made by Google.**";
    static final String MAKER_PI = "**Pi is made by Earendil.** OpenAI lists it as an official \u201cSign in with ChatGPT\u201d app, so your plan works.";
    static final String MAKER_VIBE = "**Mistral Vibe is made by Mistral AI.**";

    /** The maker line of a harness id, or null for one this phone has no line for. */
    static String maker(String harness) {
        switch (harness) {
            case "codex": return MAKER_CODEX;
            case "claude": return MAKER_CLAUDE;
            case "agy": return MAKER_ANTIGRAVITY;
            case "pi": return MAKER_PI;
            case "vibe": return MAKER_VIBE;
            default: return null;
        }
    }

    /** "Open this page and enter the code: ABCD-EFGH." */
    static final String PROMPT_DEVICE_CODE = "**This is your code.**\nTap \u201cI'm ready\u201d: it is **copied for you** and the page opens.";

    /** "Waiting for you. 18 minutes left." */
    static String waiting(int minutes) { return "Waiting for you. " + minutes + (minutes == 1 ? " minute" : " minutes") + " left."; }

    // --- 6.1 item 13: Linux mode (Advanced) ---------------------------------------------------------------------------------------
    static final String LINUX_MODE = "Linux mode runs a fuller Linux system on some phones (Android 15 and later). Most people do not need it.";

    // --- 6.1 item 14: the optional first task (not shown by this build: PHONE_FLOW.md parks it) -----------------------------------
    static final String FIRST_TASK = "Want to try a first task? It takes a minute and shows you what your agent does.";
    static final String FIRST_TASK_TRY = "Try one";
    static final String FIRST_TASK_SKIP = "Skip, I know what I'm doing";

    // --- 6.1 items 9 and 15: the phone's pairing and connection states (section 3A.4) ----------------------------------------------
    static String pairedWith(String device) { return "Paired with " + spare(device) + ". Paired phones can give it tasks."; }

    static String reconnecting(String device) { return "Reconnecting to " + spare(device) + "… I will keep trying."; }

    /** After 5 minutes of RECONNECTING (3A.4 and 3A.5 point 4: a reset device needs a new code). */
    static String stillCannotReach(String device) {
        return "Can't reach " + spare(device) + ". Check it has power and Wi-Fi. I'll keep trying.";
    }

    /** The device line of home while the app asks again after the last answer has grown too old to be the present state ({@link HomeRows#FRESH_MILLIS}). */
    static final String DEVICE_CHECKING = "Checking\u2026";

    /**
     * When the device last answered, said where the device cannot be reached now (owner review, 27 November 2026: home said "Ready" with the tablet's Tailscale off): "Last reached just now",
     * "Last reached 5 min ago", "Last reached at 11:29" (today), "Last reached 20 Nov, 11:29"; empty when no answer is on record (a pairing kept by a build from before 27 November 2026 has none,
     * and "never reached" would be false: the screens then leave the line out).
     */
    static String lastReached(long answeredMillis, long nowMillis) {
        if (answeredMillis <= 0) return "";
        long ago = Math.max(0, nowMillis - answeredMillis);
        if (ago < 60_000L) return "Last reached just now";
        if (ago < 60L * 60_000L) return "Last reached " + (ago / 60_000L) + " min ago";
        java.util.Calendar then = java.util.Calendar.getInstance(), today = java.util.Calendar.getInstance();
        then.setTimeInMillis(answeredMillis);
        today.setTimeInMillis(nowMillis);
        boolean sameDay = then.get(java.util.Calendar.YEAR) == today.get(java.util.Calendar.YEAR) && then.get(java.util.Calendar.DAY_OF_YEAR) == today.get(java.util.Calendar.DAY_OF_YEAR);
        return "Last reached " + new java.text.SimpleDateFormat(sameDay ? "'at' HH:mm" : "d MMM, HH:mm", java.util.Locale.ENGLISH).format(new java.util.Date(answeredMillis));
    }

    static final String UNPAIRED = "This phone was unpaired. Pair it again.";
    static final String PAIR = "Pair";
    static final String TRY_NOW = "Try now";

    // --- Added: the phone's pairing screen and the scanner --------------------------------------------------------------------------
    /** The home screen's title: the paired home device's name; "Sminarium" when this phone is not paired ({@code device} null). */
    static String phoneTitle(String device) { return device == null ? "Sminarium" : capital(spare(device)); }
    /** This phone's own name when Android gives none; it is sent when pairing and another phone may show it. */
    static final String PHONE_NAME_FALLBACK = "Unnamed phone";
    static final String PAIR_PHONE_TITLE = "Pair with your spare phone or tablet";
    /** R2-02 (owner, 11 November 2026): the other device must already show a code; otherwise the user goes there first. */
    static final String PAIR_PHONE_FIRST = "**First, set up the spare phone or tablet.**\nInstall Sminarium on it and choose \u201cThis is my spare phone or tablet\u201d.\nFollow its steps until it shows a **code**.";
    static final String PAIR_PHONE_STEPS = "**Then scan that code** with this phone, or type the 6-digit code shown under it.\nNot ready yet? Go to your spare phone or tablet first, then come back.";
    /** The button on the phone's pairing screen: both ways in are said up front (owner, 27 November 2026). */
    static final String SCAN_OR_TYPE = "Scan the code or type the 6-digit code";
    /** The title of the camera popup. */
    static final String SCAN_CODE = "Scan the code";
    /** The scan screen's title: the camera and the six boxes are both on it. */
    static final String SCAN_TITLE = "Scan or type the code";
    /** Said in the camera popup before Android's own question, so the next dialog is expected. */
    static final String ANDROID_WILL_ASK = "Android will ask you to allow it.";
    /** R2-04 (owner, 11 November 2026: the note did not say why): what the camera is for, said before Android's own question. */
    static final String CAMERA_REASON = "To scan the code, this app needs the camera. It is used only on this screen to read the code, and no picture is saved.";
    static final String CAMERA_NOT_ALLOWED = "The camera is not allowed. You can type the code below instead.";
    static final String CAMERA_UNAVAILABLE = "The camera is not available. You can type the code below instead.";
    /** Above the six boxes. */
    static final String CODE_LABEL = "Or type the 6-digit code from your spare phone or tablet";
    /** What the six boxes are called for a screen reader (and for the tests): the field's name and how many digits are in, never the digits, which stay off every dump. */
    static final String CODE_FIELD = "6-digit code";
    static String codeProgress(int typed) { return CODE_FIELD + ", " + typed + " of 6 entered"; }
    static final String TRY_AGAIN = "Try again";
    /** A paste into the six boxes is refused (critical pairing review, 11 December 2026; owner, 12 December 2026: people need to know why). */
    static final String CODE_NOT_PASTED = "For your security, the code can\u2019t be pasted. Type the 6 digits you see on your spare phone or tablet: this stops another app from pairing your phone with a device of its own.";
    static final String TYPE_ADDRESS = "Type the address";
    static final String ADDRESS_HINT = "192.168.1.20:41234";
    static final String ADDRESS_HELP = "Only if this phone cannot find your spare phone or tablet by itself. The address is shown under the code.";
    static final String FINDING = "Looking for your spare phone or tablet\u2026";
    static final String NOT_FOUND = "This phone could not find your spare phone or tablet. Check that both are on the same Wi-Fi, or tap \u201cType the address\u201d and enter the address shown under the code.";
    static final String BAD_ADDRESS = "The address is numbers with dots, a colon and the port, like 192.168.1.20:41234.";
    /** A plain reason from the link, as a sentence for the screen. */
    static String sentence(String reason) {
        String text = reason == null ? "" : reason.trim();
        if (text.isEmpty()) return PAIR_FAILED;
        return Character.toUpperCase(text.charAt(0)) + text.substring(1) + (text.endsWith(".") ? "" : ".");
    }
    static final String NOT_OUR_CODE = "This is not a pairing code for this app.";
    static final String PAIRING = "Pairing…";
    static final String PAIR_FAILED = "Check that this phone and your spare phone or tablet are on the same Wi-Fi and that the code is less than "
        + "5 minutes old, then try again.";
    /** R2-03 (owner, 11 November 2026): the phone's pairing screen goes back to the role question. */
    static final String BACK_TO_ROLE = "\u2190 Back";
    static final String BACK_TO_ROLE_DESCRIPTION = "Back to the choice of what this phone is for";

    // --- Added: connection and health on the phone -------------------------------------------------------------------------------------
    static final String STATE_CONNECTED = "Connected";
    static final String STATE_RECONNECTING = "Reconnecting";
    static final String STATE_UNPAIRED = "Unpaired";
    static final String SIGN_INS_TITLE = "Sign-ins";
    /**
     * The Sign-ins row's words (R4-03, owner, 13 November 2026) or "None signed in".
     * Never "of N": Pi counts only when it is signed in or was tried, so a total would mislead. "Not confirmed" counts only an agent whose sign-in was started (R6-56).
     */
    static String signInCount(int signedIn, int notConfirmed) {
        if (signedIn == 0 && notConfirmed == 0) return "None signed in";
        if (notConfirmed == 0) return signedIn + " signed in";
        if (signedIn == 0) return notConfirmed + " not confirmed";
        return signedIn + " signed in, " + notConfirmed + " not confirmed";
    }
    /** The code on a harness's tile (a monogram, not a logo). The rule (owner, 10 November 2026): a sign only where the harness's name denotes it -
     *  Pi is the pi symbol, Mistral Vibe's wind is drawn by the tile (no Unicode wind is monochrome on Android) - and letters everywhere else;
     *  Codex and Claude Code both start with C, so the pairs differ. */
    static String markLetters(String harness) {
        switch (harness) {
            case "codex": return "CX";
            case "claude": return "CL";
            case "agy": return "AG";
            case "vibe": return "";
            case "pi": return "\u03C0";
            case "omp": return "OM";
            default: return "?";
        }
    }
    /** Under every list that names these companies: the colours and names are theirs, the app is not. */
    static final String BRAND_DISCLAIMER = "Sminarium is not made by, or connected to, these companies. Their names belong to them.";
    static String healthUnknown(String device) { return capital(spare(device)) + " did not answer yet."; }
    static String healthServiceOff(String device) { return "Always on is off on " + spare(device) + "."; }
    static String healthServiceDegraded(String device) { return "Android is limiting " + spare(device) + ". Open the app on it."; }

    /** The start of a battery warning: the home device's name, or "Spare phone or tablet" when it has none. */
    private static String batteryOf(String device) { String name = spare(device); return name.equals(SPARE_DEVICE) ? "Spare phone or tablet" : name; }

    /** The device line under its name (R4-18): the state in one word and the battery in the same line, "Ready \u00b7 battery 82 %, charging". Either part may be null. */
    static String deviceLine(String stateWord, Integer batteryPercent, boolean charging) {
        String battery = batteryPercent == null ? null : "battery " + batteryPercent + " %, " + (charging ? "charging" : "unplugged");
        if (stateWord == null) return battery == null ? "" : capital(battery);
        return battery == null ? stateWord : stateWord + " \u00b7 " + battery;
    }
    static final String DEVICE_READY = "Ready";
    static final String DEVICE_WORKING = "Working";
    static final String DEVICE_STARTING = "Starting";

    static String hostLow(String device, int percent) { return batteryOf(device) + " battery low (" + percent + " %). Plug it in."; }

    // --- Added: sign-in cards and states -------------------------------------------------------------------------------------------
    static final String ACCOUNT_SIGNED_IN = "Signed in";
    static final String ACCOUNT_SIGNED_IN_UNVERIFIED = "Signed in, not confirmed yet";
    static final String NO_STATUS = "Signed in. This app cannot check this sign-in yet, so its state shows as unknown until a task has run.";
    static final String ACCOUNT_SIGNED_OUT = "Not signed in";
    static final String ACCOUNT_UNKNOWN = "Not checked yet";

    static String checkedAgo(long seconds) {
        if (seconds < 60) return "Checked just now";
        long minutes = seconds / 60;
        if (minutes < 60) return "Checked " + minutes + (minutes == 1 ? " minute" : " minutes") + " ago";
        long hours = minutes / 60;
        if (hours < 48) return "Checked " + hours + (hours == 1 ? " hour" : " hours") + " ago";
        long days = hours / 24;
        return "Checked " + days + " days ago";
    }

    /** "Signed in. Checked 2 hours ago", or just "Signed in" when the device has no check time (null). */
    static String signedIn(Long secondsAgo) { return secondsAgo == null ? ACCOUNT_SIGNED_IN : ACCOUNT_SIGNED_IN + ". " + checkedAgo(secondsAgo); }

    /** The signed-in agent's own screen (R6-59, owner, 20 November 2026). */
    static String signedInChecked(Long secondsAgo) { return secondsAgo == null ? ACCOUNT_SIGNED_IN : ACCOUNT_SIGNED_IN + ", " + checkedAgo(secondsAgo).substring(0, 1).toLowerCase(java.util.Locale.ENGLISH) + checkedAgo(secondsAgo).substring(1); }
    static final String CHECK_AGAIN = "Check again";
    static final String CHECK_STILL_SIGNED_IN = "Still signed in.";
    static final String CHECK_NOT_SIGNED_IN = "Not signed in any more. Sign in again.";
    static final String CHECK_COULD_NOT = "Couldn't check just now. Try again in a moment.";
    /** Antigravity has no status command: only a task shows it works. */
    static final String CANT_CHECK_AGY = "**This agent can't be checked from here.**\nA finished task confirms it.";
    static final String SIGN_IN_AGAIN = "Sign in again";
    static final String ONE_ACCOUNT = "One account per agent: signing in again replaces this one.";

    // --- Added: sign out of an agent (docs/PHONE_CLIENT.md 5.5; owner, 23 November 2026, D-entry in docs/DECISIONS.md) --------------------
    static final String SIGN_OUT = "Sign out";
    static final String SIGNING_OUT = "Signing out\u2026";
    /** "Sign out of Codex?" */
    static String signOutTitle(String agent) { return "Sign out of " + agent + "?"; }
    /** The consequence first, in bold. */
    static String signOutConsequence(String agent, String device) { return "**" + agent + " stops working on " + spare(device) + " until you sign in again.**"; }
    /** "Your ChatGPT account": {@code with} is the card's account line ("ChatGPT from OpenAI"). */
    static String signOutKeeps(String device, String account) { return "Your tasks and files stay on " + spare(device) + ". Your " + account + " account and plan are not touched."; }
    /** Q1 (owner, 23 November 2026: no cancelling at the provider in v1, for all five). */
    static String signOutLocal(String device, String company) { return "The sign-in is deleted from " + spare(device) + " only. It is not cancelled at " + company + "."; }
    /** Mistral Vibe: the key Mistral minted stays valid at Mistral. */
    static final String SIGN_OUT_VIBE_KEY = "Delete the key in your Mistral account to cancel it.";
    /** Codex and Pi share ChatGPT: each has its own sign-in. */
    static String signOutOther(String other) { return other + " has its own sign-in and is not affected."; }
    static String signOutButton(String agent) { return "Sign out of " + agent; }
    /** Q2 (owner, 23 November 2026): the sheet says a running task will be stopped. */
    static String signOutStopsTask(String agent) { return "**" + agent + " has a task running. Signing out stops it.** Other agents' tasks keep running."; }
    /** The second confirm, only when a task of that agent runs. */
    static final String STOP_AND_SIGN_OUT_TITLE = "Stop the task?";
    static String stopAndSignOutBody(String agent) { return "**The task " + agent + " is working on stops now** and cannot be resumed. Then " + agent + " is signed out."; }
    static final String STOP_AND_SIGN_OUT = "Stop the task and sign out";
    /** The filled button after a sign-out (mockup of 23 November 2026, screen 3). */
    static String signInToAgent(String agent) { return "Sign in to " + agent; }
    static String signedOutDone(String agent, String device) { return "Signed out of " + agent + " on " + spare(device) + ". Your tasks and files are still there."; }
    static String signedOutAccount(String account) { return "Your " + account + " account and plan were not touched."; }
    static final String SIGN_OUT_FAILED = "Couldn't sign out. Nothing was changed. Try again in a moment.";
    static final String SIGN_OUT_UNPROVEN = "Couldn't sign out fully. Check again.";
    static final String SIGN_OUT_TASK_LEFT = "The task did not stop, so nothing was signed out. Try again in a moment.";
    /** A 404 from the device: its app is older than this phone's and has no sign-out route, so nothing ran there (24 November 2026: the tablet ran an older build). */
    static String signOutNotOnDevice(String device) { return "The app on " + spare(device) + " is older and can't sign out yet. Update it, then try again. Nothing was changed."; }

    /**
     * The whole confirm sheet's text: the task line first when a task of that agent runs, the consequence, what stays, that it is local only (Vibe:
     * where to cancel the key), and for Codex and Pi that the other keeps its own sign-in ({@code other}: its name, or null).
     */
    static String signOutSheet(String agent, String harness, String device, boolean task, String other) {
        StringBuilder text = new StringBuilder();
        if (task) text.append(signOutStopsTask(agent)).append("\n\n");
        text.append(signOutConsequence(agent, device)).append("\n\n");
        text.append(signOutKeeps(device, account(harness))).append("\n\n");
        text.append(signOutLocal(device, company(harness)));
        if ("vibe".equals(harness)) text.append(' ').append(SIGN_OUT_VIBE_KEY);
        if (other != null) text.append("\n\n").append(signOutOther(other));
        return text.toString();
    }

    /** The account an agent signs in with, for "Your ChatGPT account". */
    static String account(String harness) {
        switch (harness) {
            case "codex": case "pi": case "omp": return "ChatGPT";
            case "claude": return "Claude";
            case "agy": return "Google";
            case "vibe": return "Mistral";
            default: return "";
        }
    }

    /** The company of an agent's account, for "It is not cancelled at OpenAI." */
    static String company(String harness) {
        switch (harness) {
            case "codex": case "pi": case "omp": return "OpenAI";
            case "claude": return "Anthropic";
            case "agy": return "Google";
            case "vibe": return "Mistral AI";
            default: return "the provider";
        }
    }

    /** The celebration after a sign-in worked (R6-16). {@code agy}: the app cannot confirm this one yet. */
    static final String SUCCESS_TITLE = "You're signed in!";
    static String successLine(String agent, String device) { return "**" + agent + "** is ready to work for you on " + spare(device) + "."; }
    static final String SUCCESS_AGY = "The app can't check Antigravity itself.\nYour first task will confirm it.";

    /** Under a card's name: the agent it signs in ("Agent: Codex"). */
    static String agentLine(String name) { return "Agent: " + name; }

    /** The card's button, so each button on the screen has its own words: "Sign in to Codex with ChatGPT from OpenAI". */
    static String signInTo(String name, String with) { return "Sign in to " + name + " with " + with; }

    /** The tile of an agent that is signed in (R6-57): its tap opens that agent's own screen, not the sign-in. */
    static String openSignIn(String name, String with) { return "Open " + name + " with " + with; }
    /** A sign-in tile read aloud (R4-03): what a tap does, then the state. */
    static String tileDescription(String action, String state) { return action + ". " + state; }

    /** The guide, before anything starts (R2-12, R2-13): the steps are read first, and the browser opens only on "I'm ready". */
    static final String GUIDE = "**Sign in on the page, then come back here.**\nNothing you type there comes to this app.";
    /** R4-05 (owner, 12 November 2026): the guide's button. The first run keeps CONTINUE. */
    static final String GOT_IT_CONTINUE = "Got it, continue";
    /** R2-13 (owner, 11 November 2026): the one button that leaves for the browser. */
    static final String OPEN_PAGE = "I'm ready, open the page";
    /** R2-17: the paste button says when to tap it; a picture above it shows the page's Copy button. */
    /** 6c (owner, 12 November 2026): once the page was opened, Paste is the main button, with one line above it, and the page is a text button. */
    static final String PASTE = "Paste the code";
    static final String PASTE_ADDRESS = "Paste the address";
    static final String PASTE_LINE = "Copied it in the browser? Tap Paste.";
    static final String OPEN_PAGE_AGAIN = "Open the page again";
    /** R2-14 (D62): the code is shown in the app the whole time, and this button copies it again. */
    static final String COPY_CODE = "Copy the code again";
    /** Under the code, once the page was opened (R6-13): it is already copied, and how to paste it. */
    static final String CODE_PASTE_HELP = "**Copied.** On the page, **press and hold** the field, then tap **Paste**.";
    static final String CODE_COPIED = "Copied. On the page, press and hold the field, then tap Paste.";
    static final String CODE_CLIP_LABEL = "Sign-in code";
    /** R2-15: after the page has opened. */
    static final String COME_BACK = "**When you are done in the browser, come back to this app.**";
    /** R2-18: a login that shows nothing for about 25 seconds (the device stops it after about 90). */
    static final String STILL_STARTING = "Still waiting for the sign-in to start. This can take a minute. If nothing shows soon, it stops by itself and you can start again.";
    /** R2-16: after \u201cSigned in.\u201d. */
    static final String USE_NOW = "Use this agent now";
    static final String SIGN_IN_ANOTHER = "Sign in to another";
    /** R2-19: where the way out of a cancelled or failed sign-in goes. */
    static final String BACK_TO_SIGN_INS = "Back to the sign-ins";
    /** R6-14: what each screenshot of a sign-in guide shows, for the screen reader (the pictures carry no words of ours; {@link SignInGuide}). */
    static String shotDescription(String shot) {
        switch (shot) {
            case "codex-code": return "Screenshot: the OpenAI page with empty boxes for the code";
            case "codex-done": return "Screenshot: the OpenAI page saying Signed in to Codex";
            case "claude-login": return "Screenshot: the Claude log-in page";
            case "claude-authorize": return "Screenshot: the Claude page asking you to authorize Claude Code";
            case "claude-code": return "Screenshot: the Claude page that shows the code, with a Copy code button";
            case "agy-account": return "Screenshot: Google asking you to choose an account for Antigravity";
            case "agy-download": return "Screenshot: Google asking you to make sure you downloaded this app from Google, with a Sign in button";
            case "agy-copied": return "Screenshot: the Antigravity page that shows the code, just after its Copy button was tapped";
            case "pi-account": return "Screenshot: ChatGPT asking you to choose an account to sign in to Pi";
            case "pi-connect": return "Screenshot: ChatGPT asking you to connect Pi, with a Continue button";
            case "pi-error": return "Screenshot: the browser's page saying This site can't be reached, which is the right result here";
            case "howto-address": return "Picture: the address bar of the browser with an arrow, and the three dots menu with Share and Copy";
            case "vibe-login": return "Screenshot: the Mistral log-in page";
            case "vibe-authorize": return "Screenshot: the Mistral page asking you to authorize Mistral Vibe Code, with an Authorize button";
            default: return "Screenshot of a page of this sign-in";
        }
    }
    static final String STEP_OPEN = "**Tap \u201cI'm ready\u201d.** Your browser opens the sign-in page.";
    static final String STEP_OPEN_CODE = "**Tap \u201cI'm ready\u201d.** Your browser opens the sign-in page. The code is copied for you.";
    static final String STEP_CODE = "**Paste the code.** Press and hold the code field on the page, then tap Paste.";
    static final String STEP_CONTINUE = "**Tap Continue** on the page. It then says \u201cSigned in to Codex\u201d.";
    static final String STEP_CLAUDE = "**Sign in, then tap Authorize.** If you are signed in already, just tap Authorize.";
    static final String STEP_ANTIGRAVITY = "**Choose your Google account.** The page may say \u201cMake sure that you downloaded this app from Google\u201d. That is normal: tap **Sign in**.";
    static final String STEP_PI = "**Sign in, then tap Continue.** If you are signed in already, just tap Continue.";
    static final String STEP_COPY_CODE = "**Tap the page's Copy button.** It changes for a moment to show it worked.";
    static final String STEP_PI_ERROR = "**The next page will not load.** \u201cThis site can't be reached\u201d is the **right result**: it means the approval worked.";
    static final String STEP_COPY_ADDRESS = "**Copy that page's address.** Tap the three dots, then Share, then Copy.";
    static final String STEP_SIGN_IN_MISTRAL = "**Sign in to Mistral, then tap Authorize.** Nothing to copy.";
    static final String STEP_BACK = "**Come back** to this app.";
    static final String STEP_BACK_PASTE = "**Come back and tap Paste.**";
    static final String STEP_BACK_AUTO = "**Come back** to this app. It finishes by itself.";

    static String step(int number, String text) { return number + ". " + text; }

    /** The steps of a flow (the device's mode name) of one agent, in order; {@link SignInGuide} gives each its picture. */
    static String[] signInSteps(String mode, String harness) {
        if ("device_code".equals(mode)) return new String[] {STEP_OPEN_CODE, STEP_CODE, STEP_CONTINUE, STEP_BACK};
        if ("paste_code".equals(mode)) return new String[] {STEP_OPEN, "agy".equals(harness) ? STEP_ANTIGRAVITY : STEP_CLAUDE, STEP_COPY_CODE, STEP_BACK_PASTE};
        if ("paste_url".equals(mode)) return new String[] {STEP_OPEN, STEP_PI, STEP_PI_ERROR, STEP_COPY_ADDRESS, STEP_BACK_PASTE};
        return new String[] {STEP_OPEN, STEP_SIGN_IN_MISTRAL, STEP_BACK_AUTO}; // open_link: nothing to copy or paste
    }

    /** Oh My Pi ends on http://localhost and Pi on http://127.0.0.1:1455 (R2-20); the user sees the address in the browser, so it is named. */
    static final String PROMPT_PASTE_URL = "**Approve in the browser.**\n**The next page will not load. That is the right result.**\n**Copy its address** (it starts with http://localhost), come back and paste it here.";
    static final String PROMPT_PASTE_URL_PI = "**Approve in the browser.**\n**The next page will not load. That is the right result.**\n**Copy its address** (it starts with http://127.0.0.1:1455), come back and paste it here.";
    static final String CLIPBOARD_EMPTY = "There is nothing to paste. Copy it in the browser first.";
    static final String CLIPBOARD_TOO_LONG = "That is too long to be the code. Copy only the code from the page.";
    /** The address flows (Pi, Oh My Pi) never say "code" (owner, 12 November 2026, item 2). */
    static final String CLIPBOARD_EMPTY_ADDRESS = "There is nothing to paste. Copy the whole address from Chrome's address bar, then tap Paste.";
    static final String ADDRESS_TOO_LONG = "That is far longer than an address. Copy the whole address from Chrome's address bar, then tap Paste.";
    /** The device refused the text (it holds a line break or another control character): what happened and what to do, per flow. */
    static final String ADDRESS_REFUSED = "That doesn't look like what the browser shows. Copy the whole address from Chrome's address bar, then tap Paste.";
    static final String CODE_REFUSED = "That doesn't look like the code from the page. Copy only the code, then tap Paste.";
    /** R4-06 (owner, 12 November 2026): beside a moving ring, until the link comes. */
    static String asking(String device, String agent) { return "Asking " + spare(device) + " to start the " + agent + " sign-in…"; }
    static String sending(String device) { return "Sending it to " + spare(device) + "…"; }
    static final String CHECKING = "Checking that the sign-in worked.";
    static final String SIGNED_IN = "Signed in.";
    static final String CANCELLED = "Sign-in cancelled.";
    static final String TIMED_OUT = "The time ran out. Start again.";
    static final String FAILED = "Sign-in did not finish. Try again.";
    static String lost(String device) { return "This sign-in was lost, for example because " + spare(device) + " restarted. Start again."; }
    static final String START_AGAIN = "Start again";
    static String unreachable(String device) { return "Could not reach " + spare(device) + ". Check the connection above and try again."; }
    static final String BROWSER_MISSING = "No browser was found on this phone.";

    /** Whole minutes left of a sign-in that expires in {@code seconds} seconds, at least 1 while any time is left. */
    static int minutesLeft(long seconds) { return (int) Math.max(1, (seconds + 59) / 60); }

    // --- Added: sign-in state that the phone checks by itself --------------------------------------------------------------------
    static final String ACCOUNT_CHECKING = "Checking…";
    /** What a screen reader says for a row of the agent list: the name, then its sign-in state. */
    static String nameAndState(String name, String state) { return name + ", " + state; }
    static final String ACCOUNT_NOT_CONFIRMED = "Not confirmed yet";
    /** The heading of the New task group of agents whose sign-in the phone cannot confirm. */
    static final String NOT_SURE_YET = "Not sure yet";
    /** The heading of the New task group of Linux-mode agents a check found signed out: listed, never chosen. */
    static final String NOT_SIGNED_IN_GROUP = "Not signed in";
    // The sign-in check of Linux mode (owner, 13 November 2026): a button per row, never automatic.
    static final String CHECK_BUTTON = "Check";
    static final String CHECK_NOTE = "Checking starts the agent for a second or two.";
    static String checkDescription(String name) { return "Check the sign-in of " + name; }
    static final String CHECK_FAILED = "Couldn't check just now";
    static String signedOutOnDevice(String device) { return "Not signed in. Sign in on " + spare(device) + ", then check again."; }
    static final String NO_SIGNED_IN = "No agent is signed in yet. Sign in to one first, and it will show up here.";

    // --- Added: the task screen (TaskActivity). A task is one-shot: no follow-ups (D28). -----------------------------------------
    static final String NEW_TASK = "New task";
    static final String TASK_TITLE = "Task for your agent";
    static final String TASK_WHICH_AGENT = "Which agent?";

    static final String TASK_PROMPT_LABEL = "What should your agent do?";
    static final String TASK_PROMPT_HINT = "Write the task here";
    static final String TASK_EMPTY = "Write what your agent should do first.";
    static final String SEND = "Send";
    static String taskSending(String device) { return "Sending your task to " + spare(device) + "…"; }
    static String taskRetrying(String device) { return capital(spare(device)) + " did not answer. I will try again."; }
    static String taskSendUnknown(String device) {
        return capital(spare(device)) + " did not answer for an hour. Your task may or may not have reached it. Look at " + spare(device) + " before you send it again.";
    }
    static String taskNotSent(String device) { return capital(spare(device)) + " did not take this task. Change it and try again."; }
    static final String TASK_NOT_KEPT = "This phone could not save your task safely, so it was not sent. Try again.";
    static String taskConflict(String device) {
        return capital(spare(device)) + " already holds a different task from this send. Look at " + spare(device) + " before you send anything again.";
    }
    /** {@code device} is the home device this phone is paired with now. */
    static String taskOtherDevice(String device) {
        return "The task kept on this phone belongs to a different phone or tablet. It is not sent or followed here. Start a new task to send one to " + spare(device) + ".";
    }
    static final String TASK_OLD_DEVICE_NOTE = "The earlier task may still be running on your old spare phone or tablet, and its result cannot be followed from here. Start a new task to leave it.";
    static String taskUnknownAfterRevoke(String device) {
        return "This phone was unpaired while your task was being sent. We could not tell whether " + spare(device) + " received the task. Look at " + spare(device)
            + " before you send it again.";
    }
    static final String TASK_STAGING_LEFT = "A leftover download could not be removed from this phone's private storage.";
    static final String TASK_NOT_CLEARED = "This phone could not remove the old task. Try again.";
    static String taskWaiting(String device) { return "Waiting for " + spare(device) + " to start."; }
    static final String TASK_WORKING = "Your agent is working.";
    static final String TASK_STOPPING = "Stopping your agent…";
    static final String TASK_FINISHED = "Done. Your agent finished.";
    static final String TASK_STOPPED = "Stopped. This task was stopped.";
    static final String TASK_RAN_OUT = "Your agent ran out of time and did not finish.";
    static final String TASK_ERROR = "Your agent stopped with an error. The text below may say why.";
    /** The home device by its own name, or {@link #SPARE_DEVICE} when the name is not known; {@link #capital} for the start of a sentence. */
    static final String SPARE_DEVICE = "your spare phone or tablet";
    static String spare(String device) {
        if (device == null) return SPARE_DEVICE;
        String name = device.trim();
        return name.isEmpty() || "Device".equals(name) ? SPARE_DEVICE : name; // "Device" is the name stored when the home device sent none
    }
    static String capital(String text) { return text.isEmpty() ? text : text.substring(0, 1).toUpperCase(java.util.Locale.ROOT) + text.substring(1); }
    static String taskCouldNotRun(String device) { return capital(spare(device)) + " could not run this task. Check that it is on and has Wi-Fi, then tap New task to try again."; }
    static String taskLost(String device) { return capital(spare(device)) + " restarted, so we don't know if this task finished. Check it before you send the task again."; }
    /** A retained task whose device is not the one paired now: the name of the old device is not kept, so it is not guessed. */
    static final String TASK_COULD_NOT_RUN_OLD = "The phone or tablet that took this task could not run it. Tap New task to try again.";
    static final String TASK_LOST_OLD = "The phone or tablet that took this task restarted, so we don't know if it finished. Tap New task to send it again.";
    static final String TASK_LOG_TITLE = "What your agent did";
    static final String TASK_NO_OUTPUT = "Nothing was printed.";

    /** "3 min 5 s so far", "12 s so far". */
    static String taskElapsed(long seconds) {
        long minutes = seconds / 60;
        return (minutes > 0 ? minutes + " min " : "") + (seconds % 60) + " s so far";
    }

    // --- Added: the files of a task. The phone saves one .tar file and does not open it (JOB_API: unpacking safely is open). --------
    static final String SAVE_FILES = "Save the results to this phone";
    static final String TASK_FILES_SAVING = "Saving the files…";
    static final String TASK_FILES_ABOUT = "Saved as one .tar file. Open it on a computer.";
    static final String TASK_FILES_INCOMPLETE = "The download was not complete, so nothing was kept. Try again.";
    static final String TASK_FILES_LEFT = "The download was not complete, and the unfinished file could not be removed. Delete it yourself.";
    static final String TASK_FILES_FAILED = "The files could not be saved. Try again.";
    static String taskFilesGone(String device) { return capital(spare(device)) + " does not have the files of this task any more."; }
    static final String TASK_FILES_TOO_BIG = "These files are too big to save here.";
    static final String TASK_FILES_NO_PICKER = "This phone has no app to choose where to save files.";

    static String filesSaved(int count) { return "Saved. The archive holds " + count + (count == 1 ? " item:" : " items:"); }

    static String moreFiles(int count) { return "and " + count + " more"; }

    /** The name the file picker suggests for the saved files of one task. */
    static String filesName(String jobId) { return "agent-task-" + jobId + ".tar"; }

    /** A line of the file list: the name, and the size of a file. */
    static String fileLine(String name, long size) { return size < 0 ? name : name + "  " + fileSize(size); }

    static String fileSize(long bytes) {
        if (bytes < 1024) return bytes + (bytes == 1 ? " byte" : " bytes");
        if (bytes < 1024 * 1024) return (bytes + 512) / 1024 + " KB";
        return (bytes + 512 * 1024) / (1024 * 1024) + " MB";
    }

    // --- Added: what was asked (task screen) and when a phone was paired (paired list) ----------------------------------------------
    static String taskAsked(String agent) { return "You asked " + agent + ":"; }
    static final String TASK_ASKED_UNNAMED = "You asked:";
    static final int ASKED_LIMIT = 2000;

    /** The prompt as shown on the task screen: at most {@link #ASKED_LIMIT} characters, then an ellipsis. */
    static String askedExcerpt(String prompt) {
        if (prompt.length() <= ASKED_LIMIT) return prompt;
        int end = ASKED_LIMIT;
        if (Character.isHighSurrogate(prompt.charAt(end - 1))) end--;
        return prompt.substring(0, end) + "…";
    }

    // --- Added: away from home on the daily phone (D31; docs/flow-research/19-tailscale-explainer-proposal.md section 3) -----------------
    // The card, after the first task succeeds.
    static final String AWAY_CARD_TITLE = "Use it when you're out?";
    static final String AWAY_SHOW = "Show me";
    static final String AWAY_ONLY_HOME = "Only at home";

    static final String AWAY_PHONE_TITLE = "Use it away from home";
    // The Set-up area of home (R4-18, owner, 13 November 2026): three rows of one shape, name and state in words. The away row's state.
    static final String SETUP_TITLE = "Set up";
    static final String TAB_TASKS = "Tasks";
    static final String TAB_DEVICE = "Device & Setup";
    static String tabDescription(String name, boolean selected, boolean attention) { return name + (selected ? ", selected" : "") + (attention ? ". " + OFFER_PENDING : ""); }
    /** The Preferences row's state: how many are on ("9 on"), "All off" when there are lines and none is on, "Not set yet" when there is no list. */
    static String preferencesState(int on, int lines) { return on > 0 ? on + " on" : lines > 0 ? "All off" : "Not set yet"; }
    static final String PREFERENCES_ROW = "Preferences";
    /** The dot of a row whose offer waits behind the open one, read aloud. */
    static final String OFFER_PENDING = "Waiting for your answer";

    // The home's task area (R4-18): what is said when no row shows.
    static final String NOTHING_NEEDS_YOU = "Nothing needs you.";
    static final String CANT_READ_TASKS = "Can't read your tasks right now.";
    static String cantCheckTasks(String device) { return "Can't check your tasks until " + spare(device) + " answers."; }

    // Settings (R4-18, owner, 13 November 2026: licences move to a settings screen).
    static final String SETTINGS = "Settings";
    static final String SETTINGS_TITLE = "Settings";
    /** The owner's own sentence (13 November 2026), on this screen and on the spare device's Settings; the Licences item keeps its name. */
    static final String LICENCES_NOTE = "Based on a lot of good work from the open source community. Here are the licences.";
    static final String ABOUT_TITLE = "About";
    static String aboutVersion(String version) { return "Sminarium, version " + version; }
    static final String CHANGE_ROLE = "Change what this phone is for";
    static final String CHANGE_ROLE_NOTE = "Go back to the first question: is this your spare phone or tablet, or the phone you carry?";
    static final String CHANGE_ROLE_TITLE = "Change what this phone is for?";
    /** R6-47 (owner, 20 November 2026): the risk first, in bold, then what stays. */
    static final String CHANGE_ROLE_RISK = "**If you now pick \u201cspare phone or tablet\u201d, this phone starts running agents itself and no longer gives tasks to the one you paired.**";
    static final String CHANGE_ROLE_SAFE = "Nothing is deleted. Your pairing and sign-ins stay.\nChoose \u201cThis is the phone I carry\u201d again to come back.";
    static final String CHANGE_ROLE_YES = "Change it";
    static final String CHANGE_ROLE_NO = "Keep it as it is";
    static final String REFRESH_SETTING = "Refresh and go to home";
    static String refreshNote(String device) { return "**Ask " + spare(device) + " again** for its sign-ins and tasks.\nYou land on home."; }
    static String refreshed(String device) { return "Asked " + spare(device) + " again."; }

    // The folded rows' title with its open or closed marker (the first run's and the away guide's).
    /** A folded row's title with its open or closed marker. */
    static String disclosure(String title, boolean open) { return (open ? "\u25be " : "\u25b8 ") + title; }
    static final String NOT_NOW = "Not now";
    /** How Tailscale usually writes a device name: lower case, runs of anything but letters and digits as one hyphen ("Pixel Tablet" becomes "pixel-tablet"). */
    static String tailscaleLike(String device) {
        String slug = device == null ? "" : device.trim().toLowerCase(java.util.Locale.ROOT).replaceAll("[^a-z0-9]+", "-").replaceAll("^-+|-+$", "");
        return slug;
    }
    static final String AWAY_NOT_PAIRED = "This phone is not paired with your spare phone or tablet.";

    // The failure wording (D31: it points to the setup when the phone is not on the home network).
    static String awayNeverSetUp(String device) {
        return "This phone can't reach " + spare(device) + ". If you're away from home, that needs a one-time setup, done at home: Use it away from home.";
    }

    static String awayOnlyHome(String device) { return "This phone can't reach " + spare(device) + ". It works on your home Wi-Fi."; }

    static String awaySetUp(String device) {
        return "This phone can't reach " + spare(device) + ". Open Tailscale on this phone and check that it is on and signed in with the same account. "
            + "If it is, " + spare(device) + " may have lost power or Wi-Fi at home, or its Tailscale sign-in may have expired.";
    }

    /** Unsure whether this phone is at home, and the setup is not done: the ordinary sentence, then this one. */
    static final String AWAY_IF_NOT_HOME = "Away from home? Use the button below.";

    /** Unsure whether this phone is at home, and the setup is done: the ordinary sentence, then this one. */
    static final String AWAY_IF_NOT_HOME_SET_UP = "Away from home? Open Tailscale on this phone and check it is on and signed in with the same account.";

    /** This phone has no validated internet (owner, 28 October 2026): it says so, and does not point to Tailscale. */
    static String awayNoInternet(String device) {
        return "This phone has no internet connection, so it cannot reach " + spare(device) + ". Turn on mobile data or join a Wi-Fi network. "
            + "This app keeps trying and will connect by itself.";
    }

    /** The reconnecting line followed by the device-Tailscale sentence (a running one-shot task, D82). */
    static String reconnectingWarned(String device, String warning) { return reconnecting(device) + " " + warning; }

    /**
     * The device's Tailscale, said when this phone's own Tailscale is on and the device is still out of reach away from home (owner, 25 November 2026,
     * after a Play update left the tablet's Tailscale off for 14 hours unnoticed, #43).
     * {@code hostOff}: the last time the device answered it said its Tailscale was off or not installed.
     */
    static String awayDeviceTailscale(String device, boolean hostOff) {
        return capital(spare(device)) + " can't be reached away from home: open Tailscale on it."
            + (hostOff ? " Tailscale was off on it when this phone last saw it." : "");
    }

    /** The sentence the connection state shows after the long wait, for each case of {@link AwaySetup.Failure}. */
    static String longOutage(AwaySetup.Failure failure, String device) { return longOutage(failure, device, false); }

    /** The same, with what the device last said about its own Tailscale (only the {@code AWAY_DEVICE_TAILSCALE} sentence uses it). */
    static String longOutage(AwaySetup.Failure failure, String device, boolean hostTailscaleOff) {
        switch (failure) {
            case AWAY_NEVER_SET_UP: return awayNeverSetUp(device);
            case AWAY_ONLY_HOME: return awayOnlyHome(device);
            case AWAY_SET_UP: return awaySetUp(device);
            case AWAY_DEVICE_TAILSCALE: return awayDeviceTailscale(device, hostTailscaleOff);
            case NO_INTERNET: return awayNoInternet(device);
            case ORDINARY_WITH_SETUP_HINT: return stillCannotReach(device) + " " + AWAY_IF_NOT_HOME;
            case ORDINARY_WITH_TAILSCALE_HINT: return stillCannotReach(device) + " " + AWAY_IF_NOT_HOME_SET_UP;
            default: return stillCannotReach(device);
        }
    }

    /** A button of the away cards or the checklist was tapped and the answer could not be written to this phone's storage: nothing changed. */
    static final String AWAY_NOT_SAVED = "This phone could not save your answer, so nothing changed. Tap it again.";

    // The key-expiry reminder (D31), on the daily phone.
    static final String AWAY_REMINDER_TITLE = "Check your Tailscale sign-in";
    static final String AWAY_REMINDER_EXPIRY_OFF = "I turned key expiry off";
    static final String AWAY_REMINDER_SIGNED_IN = "I signed in again";
    static final String AWAY_REMINDER_LATER = "Remind me tomorrow";

    // The licences screen (RELEASE_PLAN.md item 6): the programs this app ships, their licences, source and notices.
    static final String LICENCES_BUTTON = "Licences";
    static final String PRIVACY_BUTTON = "Privacy policy";  // beside each Licences link: Play wants the privacy policy linked "within your app"; opens the browser
    static String privacyNoBrowser(String address) { return "No browser found. The privacy policy is at " + address + "."; }
    static final String LICENCES_TITLE = "Licences";
    static final String LICENCES_INTRO = "This app ships with the programs listed here. Tap one to read its licence, where its source code is, and any source offer that comes with it.";
    static final String LICENCES_MISSING = "The list of licences is not in this build.";
    static final String LICENCES_BACK = "Back";
    static final String LICENCE_NO_SOURCE = "No source address is recorded for this program.";
    static final String LICENCE_NO_NOTICE = "No notice came with this program.";
    static final String LICENCE_NOT_PACKAGED = "This text is not in the build.";
    static final String LICENCE_NOTICE = "Notice that came with the program";

    static final String LICENCE_OFFER_TEXT = "For at least three years after this app was last distributed, we will give anyone who asks a complete copy of this source on a physical medium, at no more than our cost of doing so. To ask, write to info@vulcanusholdings.com.";
    static final String LICENCE_TRUNCATED = "The notice is longer than this screen shows. The full text is in the app.";
    static String licenceTruncated(String shown) { return shown + "\n" + LICENCE_TRUNCATED; }

    static String licenceRow(String name, String version, String licence) {
        return name + (version.isEmpty() ? "" : " " + version) + " (" + licence + ")";
    }

    static String licenceLine(String licence) { return "Licence: " + licence; }
    static String licenceSource(String url) { return url == null ? LICENCE_NO_SOURCE : "Source code: " + url; }
    static String licenceOffer(String url) {
        return "Source offer: " + LICENCE_OFFER_TEXT + (url == null ? " " + LICENCE_NO_SOURCE : " Source code: " + url);
    }
    static String licenceText(String id) { return "Licence text: " + id; }
    static String licencePatch(String kind, String file, String sha256, String url) {
        String what = "recipe".equals(kind) ? "Build script (recipe): "
                : "cross-build".equals(kind) ? "Patch applied to upstream source in cross builds only: "
                : "Patch applied to upstream source: ";
        return what + file + " (SHA-256 " + sha256 + "), " + url;
    }
    static final String LICENCE_INFERRED = " (inferred)";
    static String licenceDownload(String url) { return "Downloaded from: " + url; }
    static final String LICENCE_PACKAGES = "Packages in this group and their licences:";
    static final String LICENCE_NO_ADDRESS = "No download or source address is recorded for this program.";
    static String packageList(String text, String group) {
        StringBuilder rows = new StringBuilder();
        for (String line : text.split("\n")) {
            String[] cells = line.split("\t");
            if (cells.length == 4 && cells[0].equals(group)) {
                rows.append(licenceRow(cells[1], cells[2], cells[3])).append("\n");
            }
        }
        return rows.toString();
    }
}
