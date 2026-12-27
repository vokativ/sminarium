package com.vokativ.phoneagent.authlab;

/**
 * Every sentence of "Away from home" on both devices: the phone's guide (AwayActivity), the spare device's guide and card (AwayHostGuide, the Away card of
 * HostActivity) and the phone's Away row. Kept apart from {@link Wording} like {@link PreferencesWording}. Owner, 20 November 2026 (#140 R6-06, R6-48 to R6-54;
 * #141 R7-05 to R7-08): short text for someone used to reading tweets, one idea per line, key words in bold ({@code **bold**}, {@link Marked}), plain
 * consequences instead of settings. Terms follow D61: the paired device is called by its own name, else "your spare phone or tablet"; on the spare device itself
 * "this device". Plain Java, no Android classes.
 */
final class AwayWording {
    private AwayWording() { }

    /** The marks the screens draw: a line break between lines, a check mark, a card's open and closed arrows. */
    static final String LINE = "\n", CHECK = "\u2713", OPEN_MARK = "\u25be", CLOSED_MARK = "\u25b8";

    // --- the phone's home row: a question, and the state under it -----------------------------------------------------------------
    static final String ROW_QUESTION = "Can this work when you're away from home?";
    static final String ROW_NOT_SET_UP = "Not set up yet. Tap to see how.";
    static final String ROW_ONLY_HOME = "Only at home for now. Tap to set it up.";
    static final String ROW_FINISH = "Not yet. Tap to finish the setup.";
    /** The state under the question: the stored answer, or the day the test passed ("Passed the test on 3 Nov": a test of that day, not a promise about now). */
    static String rowState(AwaySetup.Status status, long testedMillis) {
        switch (status) {
            case WORKS: return "Passed the test on " + new java.text.SimpleDateFormat("d MMM", java.util.Locale.ENGLISH).format(new java.util.Date(testedMillis));
            case NOT_TESTED: return ROW_FINISH;
            case ONLY_HOME: return ROW_ONLY_HOME;
            default: return ROW_NOT_SET_UP;
        }
    }

    /** The offer under the row, and on a finished task. The question is already said above it on the row, so the offer has no title there. */
    static String offer(String device) {
        return "**At home** it just works.\n**Away**, it needs **Tailscale**, a free app, on this phone and on " + Wording.spare(device) + ".\nOnce, at home. About **10 minutes**.";
    }

    // --- both screens: what this is ------------------------------------------------------------------------------------------------
    static final String TITLE = "Away from home";
    static String introPhone(String device) { return "At home, your phone reaches **" + Wording.spare(device) + "** over **Wi-Fi**."; }
    static final String INTRO_THIS_DEVICE = "At home, your phone reaches **this device** over **Wi-Fi**.";
    static final String INTRO_AWAY = "Away, it can't. It needs a **private link** back home.";
    static final String INTRO_TAILSCALE = "**Tailscale** makes that link. It's **free**.";
    static final String INTRO_BOTH = "Put it on **both** devices. Use the **same sign-in** on both.";
    static final String JUMP_BUTTON = "Go to the test";
    static final String JUMP_BUTTON_LAST = "Go to the last step";

    static String howTitle(boolean open) { return Wording.disclosure("How it works", open); }
    static String howLines(boolean phone, String device) {
        String spare = phone ? Wording.spare(device) : "this device";
        return "**1.** Tailscale on each device signs in to **your own private network**.\n"
            + "**2.** Your phone asks that network for **" + spare + "**. Tailscale carries the request through.\n"
            + "**3.** The task goes to " + spare + ". It works. You read the result.\n"
            + "Only a phone you **paired** can give tasks. The app **encrypts** everything before Tailscale carries it.";
    }

    static String goodTitle(boolean open) { return Wording.disclosure("Good to know", open); }
    static final String GOOD_ONE_VPN = "**One VPN at a time.** A privacy VPN or ad blocker stops while Tailscale is on. On a work phone, ask your IT team first.";
    static final String GOOD_CONNECTION_REQUEST = "Android asks **Connection request** and shows a key icon. That's normal. Tap **OK**. Your everyday browsing is not affected.";
    static final String GOOD_NOTIFICATIONS = "Tailscale may ask to send **notifications**. Say yes. That is how it tells you to sign in again.";
    static final String GOOD_COMPANY = "Tailscale is **another company**. We don't send them your tasks, only an encrypted tunnel.";

    // --- the steps' titles and the state words ---------------------------------------------------------------------------------------
    static final String STEP_THIS_PHONE = "Tailscale on this phone";
    static final String STEP_THIS_DEVICE = "Tailscale on this device";
    static String stepOther(String device) { return "Tailscale on " + Wording.spare(device); }
    static String stepKeepRunning(boolean phone, String device) { return phone ? "Keep it running on " + Wording.spare(device) : "Keep it running"; }
    /** Step 4's title names the device and the service: "Keep Tablet in Tailscale for good"; on the spare device itself, "this device". */
    static String stepKeyExpiry(boolean phone, String device) {
        String name = !phone ? "this device" : Wording.spare(device).equals(Wording.SPARE_DEVICE) ? "your spare device" : Wording.spare(device);
        return "Keep " + name + " in Tailscale for good";
    }
    static final String STEP_TEST = "Test it";
    static final String STEP_FINISH_ON_PHONE = "Finish on your phone";

    static final String STATE_CHECKED = "Checked by the app";
    static final String STATE_CONFIRMED = "Confirmed by you, not checked by the app";
    static final String STATE_TO_DO = "To do";
    static final String STATE_RECOMMENDED = "Recommended";
    static final String STATE_RECOMMENDED_OPTIONAL = "Recommended, but optional";
    static final String STATE_NOT_CHECKED = "Not checked by the app";
    static final String STATE_ASKING = "Asking\u2026";
    static final String STATE_WAITING = "No answer yet";
    static final String STATE_PASSED = "Passed";
    static final String STATE_SILENT = "Not answering now";

    /** When the test passed, for the words that say it: "24 Nov, 11:29". */
    static String testedOn(long testedMillis) { return new java.text.SimpleDateFormat("d MMM, HH:mm", java.util.Locale.ENGLISH).format(new java.util.Date(testedMillis)); }

    /** The words under a step's title: how it stands. */
    static String state(AwayGuide.Step step, String device) { return state(step, device, 0); }

    /** The same; {@code testedMillis}: when the test passed, so that "Passed" says its day and time (it is an old result, not the state of the connection now). */
    static String state(AwayGuide.Step step, String device, long testedMillis) {
        switch (step.state) {
            case DONE_CHECKED: return step.id == AwayGuide.Id.TEST ? (testedMillis > 0 ? STATE_PASSED + " on " + testedOn(testedMillis) : STATE_PASSED) : STATE_CHECKED;
            case DONE_CONFIRMED: return STATE_CONFIRMED;
            case ASKING: return STATE_ASKING;
            case WAITING: return STATE_WAITING;
            case SILENT: return STATE_SILENT;
            case RECOMMENDED: return step.id == AwayGuide.Id.KEY_EXPIRY ? STATE_RECOMMENDED_OPTIONAL : step.required ? STATE_RECOMMENDED : STATE_RECOMMENDED + ". " + STATE_NOT_CHECKED;
            default: return STATE_TO_DO;
        }
    }

    // --- step: Tailscale on this device ----------------------------------------------------------------------------------------------
    /** Not installed, on the phone: what will happen, in order, before the button hands over to the Play Store. */
    static String getSteps(boolean phone, String device) {
        String same = phone ? "Use the **same sign-in** on " + Wording.spare(device) + "." : "Use the **same sign-in** as on your phone.";
        return "**1.** Tap **Get Tailscale**. Install it and open it.\n"
            + "**2.** Tap **Sign in**. Pick Google, Microsoft, Apple or GitHub.\n"
            + "**3.** Android asks **Connection request**. Tap **OK**.\n"
            + "**4.** Switch Tailscale **on**. Come back here.\n"
            + same;
    }
    static final String SIGN_IN_PICTURE = "Tailscale's sign-in page, with buttons for Google, Microsoft, GitHub, Apple and a passkey";
    static String offSteps(boolean phone) {
        return "Tailscale is installed, but **not on**.\n"
            + "**1.** Open Tailscale. **Sign in** if it asks.\n"
            + "**2.** Switch it **on**. Tap **OK** on the Connection request.\n"
            + "**3.** Come back here.";
    }
    static final String ON_THIS_PHONE = "**On.** This phone is signed in to Tailscale.";
    static final String ON_THIS_DEVICE = "**On.** This device is signed in to Tailscale.";
    static String onNetwork(String domain) { return "Your network: " + domain; }
    static String ownAddress(String address) { return "Address: " + address; }
    static String ownName(String name) { return "Name: " + name; }
    static String sameSignIn(boolean phone, String device) { return phone ? "Not the same sign-in as on " + Wording.spare(device) + "? Sign in again there with this one." : "Your phone needs the **same sign-in**."; }

    static final String GET_TAILSCALE = "Get Tailscale";
    static final String OPEN_TAILSCALE = "Open Tailscale";
    static final String OPEN_TAILSCALE_SETTINGS = "Open Tailscale's settings";

    // --- step: Tailscale on the other device (phone only) ------------------------------------------------------------------------------
    static String otherReady(String device) { return "**" + Wording.capital(Wording.spare(device)) + " has a Tailscale address.** It told this phone."; }
    /** The address is on record, but the device does not answer now (the live check of this screen found nothing): the check mark would claim more than the app knows. */
    static String otherSilent(String device) {
        return "**" + Wording.capital(Wording.spare(device)) + " does not answer now.**\n"
            + "On **" + Wording.spare(device) + "**: open Tailscale and check that it is **on**.\n"
            + "Then check that it has power and internet.\n"
            + "This phone **asks again by itself**.";
    }
    static String otherAsking(String device) { return "Asking " + Wording.spare(device) + " for its Tailscale address.\nKeep **Wi-Fi on** for now."; }
    static String otherWaiting(String device) {
        return Wording.capital(Wording.spare(device)) + " has not answered yet.\n"
            + "On **" + Wording.spare(device) + "**: open Sminarium, tap **Away from home** and follow the same steps.\n"
            + "Use the **same sign-in** as on this phone.\n"
            + "This phone **asks again by itself**. Keep **Wi-Fi on** for now.";
    }

    // --- step: keep it running ----------------------------------------------------------------------------------------------------------
    static String keepWhy(boolean phone, String device) {
        String spare = phone ? Wording.spare(device) : "this device";
        return "Android may stop Tailscale **when the screen is off**. Then " + spare + " **drops off** while you're away.";
    }
    static String keepHow(boolean phone, String device) {
        return "On **" + (phone ? Wording.spare(device) : "this device") + "**: **Settings, Apps, Tailscale, Battery, Unrestricted**.";
    }
    static final String KEEP_PHONE_NOTE = "Sminarium on that device shows whether this is set.";
    static final String KEEP_OK = "**Unrestricted.** Android will not stop Tailscale to save battery.";
    static final String KEEP_NOT_OK = "Tailscale's battery setting is **not Unrestricted**.";
    static final String KEEP_APP_MISSING = "Install Tailscale first (step 1).";

    // --- step: key expiry ----------------------------------------------------------------------------------------------------------------
    static String expiryWhy(boolean phone, String device) {
        String spare = phone ? Wording.spare(device) : "this device";
        return "Tailscale asks every device to **sign in again after 180 days**. Then " + spare + " drops off until someone signs in on it.\n"
            + "**Disable key expiry** switches that off for " + spare + ".\n"
            + "**Recommended, but optional.**";
    }
    static final String EXPIRY_ONE = "**1.** Open the **Machines** page. Sign in with the **same account**.";
    static String expiryTwo(boolean phone, String device) {
        String spare = phone ? Wording.spare(device) : "this device";
        String like = phone ? Wording.tailscaleLike(device) : "";
        boolean named = !like.isEmpty() && !spare.equals(Wording.SPARE_DEVICE) && !like.equalsIgnoreCase(spare);
        return "**2.** Find **" + spare + "** in the list" + (named ? ". Tailscale may call it **" + like + "**." : ".");
    }
    static final String EXPIRY_THREE = "**3.** Tap **\u22ef** next to it, then **Disable key expiry**.";
    static final String EXPIRY_FOUR = "**4.** Its row now shows a grey tag: **Expiry disabled**.";
    static final String EXPIRY_TAGS = "A row that says **Expired** followed by a date has signed out. Sign in again on that device.";
    static final String EXPIRY_SKIP = "Skip it? This app reminds you on **day 150**.";
    static final String EXPIRY_NO_CHECK = "The app cannot see this page, so it cannot check this step.";
    static final String MACHINES_PICTURE = "Tailscale's Machines page: each device is a row; grey tags such as Expiry disabled or Expired sit under its name";
    static final String MENU_PICTURE = "The three-dots menu of one machine, with Disable key expiry fourth in the list";
    static final String OPEN_MACHINES = "Open the Machines page";
    static final String DONE_THIS = "I've done this";
    static final String UNDO_THIS = "Not done yet";

    // --- step: the test (phone) and finishing on the phone (tablet) ------------------------------------------------------------------------
    static String testTwo(String device) { return "The test makes **two checks**:\n**1.** Does this phone reach Tailscale?\n**2.** Does it reach " + Wording.spare(device) + "?"; }
    static String testChecking(String device) { return "Getting ready. Asking " + Wording.spare(device) + " for its Tailscale address.\nKeep **Wi-Fi on** for now."; }
    static final String TEST_NOT_READY = "Not ready yet. Finish the steps above first.\nKeep **Wi-Fi on** for now.";
    static final String TEST_READY = "**Ready.** Check that **mobile data** works. Turn **Wi-Fi off**. Tap **Test**.";
    /** What the test step says about getting ready, for each state of {@link AwayReady}. Wi-Fi is mentioned as something to turn off only once ready. */
    static String readiness(AwayReady.State state, String device) {
        switch (state) {
            case READY: return TEST_READY;
            case WAITING_FOR_DEVICE: return TEST_NOT_READY;
            default: return testChecking(device);
        }
    }
    static final String TEST = "Test";
    static final String TEST_LATER = "Test later";
    static final String TESTING = "Testing\u2026";
    static final String NOT_TESTED = "Away access not yet tested. Home use is not affected.";
    /** The test passed on a day: said as that, never as the state of the connection now (owner review, 27 November 2026). */
    static String worked(long testedMillis) { return "**It passed the test on " + testedOn(testedMillis) + ".** Tailscale may ask you to sign in again now and then. Just do it."; }
    /** The live line under it: what is true now, from a request made while the screen is in front. */
    static final String LIVE_CHECKING = "**Right now:** checking\u2026";
    static String liveYes(String device) { return liveYes(device, ""); }
    /** ... with how it answered, when known ({@link #route}): a second small line, as much as the user wants to know (owner, 28 November 2026). */
    static String liveYes(String device, String routeNote) { return "**Right now:** " + Wording.capital(Wording.spare(device)) + " answers this phone." + (routeNote.isEmpty() ? "" : "\n" + routeNote); }
    static final String ROUTE_DIRECT = "Direct connection", ROUTE_VIA = "Via another Tailscale device";
    /**
     * How the device answered, from the address that did: its own Tailscale address, or its home Wi-Fi address with this phone on that Wi-Fi, is a direct connection; its home address
     * while this phone is away is reached through another Tailscale device that routes the home network (a subnet router). Empty when no address is known. Nothing more is said: the
     * owner, 28 November 2026.
     */
    static String route(String address, boolean awayFromDeviceWifi) {
        if (address == null || address.isEmpty()) return "";
        return Addresses.kind(address) == Addresses.Kind.LAN && awayFromDeviceWifi ? ROUTE_VIA : ROUTE_DIRECT;
    }
    static String liveNo(String device, String lastReached) { return "**Right now:** this phone can't reach " + Wording.spare(device) + "." + (lastReached.isEmpty() ? "" : "\n" + lastReached + "."); }
    static String checkPhone(AwayTest.Side side) { return "This phone reaches Tailscale: " + sideWord(side); }
    static String checkDevice(String device, AwayTest.Side side) { return Wording.capital(Wording.spare(device)) + " answers: " + sideWord(side); }
    private static String sideWord(AwayTest.Side side) { return side == AwayTest.Side.OK ? "**yes**" : side == AwayTest.Side.FAILED ? "**no**" : "not checked"; }

    /** The words for each way the test can end. The failures that blame a side start with it, in bold. */
    static String outcome(AwayTest.Outcome outcome, String device) {
        String spare = Wording.spare(device), capital = Wording.capital(spare);
        switch (outcome) {
            case PASSED: return "**It works.** This phone reached " + spare + " through Tailscale.";
            case NOT_KEPT: return "It works, but this phone could not save the result. Tap **Test** again.";
            case WIFI_ON: return "**Wi-Fi is still on**, so this would not show anything. Turn Wi-Fi **off**. Then tap **Test**.";
            case NO_MOBILE_DATA: return "**Mobile data is off** or not available. Turn it on. Then tap **Test**.\nNo mobile data on this phone? Tap **Test later** and try it when you are away.";
            case NO_ADDRESS: return "This phone does not know " + spare + "'s Tailscale address yet.\nCheck that Tailscale is **on** and **signed in** on " + spare + ".\nTurn **Wi-Fi on** until this app says Connected. Then try again.";
            case NETWORK_CHANGED: return "Your phone's network **changed** during the test, so it does not count.\nCheck that **Wi-Fi is off**. Then tap **Test** again.";
            case NOT_OBSERVING: return "This phone cannot watch its network changes right now, so a test would prove nothing.\nClose this app and open it again. Then tap **Test**.\nStill the same? Tap **Test later**.";
            case UNPAIRED: return Wording.UNPAIRED;
            case PHONE_NO_APP: return "**The problem is on this phone.** Tailscale is **not installed** on it. Do **step 1**, then tap **Test** again.";
            case PHONE_OFF: return "**The problem is on this phone.** Tailscale is installed but **not on**.\nOpen it. **Sign in** if it asks. Switch it **on**. Then tap **Test** again.";
            case PHONE_NO_TUNNEL: return "**The problem is on this phone.** Tailscale says it is on, but nothing gets through.\nOpen Tailscale. Check that it is **connected** and **signed in**. Then tap **Test** again.";
            case DEVICE_OTHER_TAILNET: return "**The problem is on " + spare + ".** This phone is on Tailscale, but your network does not know the address saved for " + spare + ".\nOpen Tailscale on " + spare + ": is it on, and signed in with the **same** account? Then tap **Test** again.";
            default: return "**The problem is on " + spare + ".** This phone is on Tailscale, but " + spare + " did not answer.\nCheck that it has **power** and **internet**, and that Tailscale is **on** there.\nIf its key expired, sign in again on it. Then tap **Test** again.";
        }
    }

    // --- the key-expiry reminder (home row, task card) ----------------------------------------------------------------------------------
    static String reminder(String device, int days) {
        String spare = Wording.spare(device);
        return "It has been about **" + days + " days** since you set up away access.\n"
            + "Tailscale makes each device sign in again, by default every **180 days**. Then " + spare + " drops off until it does. This app cannot see when.\n"
            + "To stop it: open the **Machines** page, find **" + spare + "**, tap **\u22ef**, then **Disable key expiry**.\n"
            + "Or sign in again on " + spare + ".\n"
            + "Set a shorter expiry in Tailscale? This app does not see that. It always reminds you on day " + AwaySetup.REMINDER_AFTER_DAYS + ".";
    }

    // --- the bottom of the phone's guide ---------------------------------------------------------------------------------------------------
    static final String BACK_HOME = "Back to home";
    static final String BACK = "Back";

    // --- the spare device's card and guide ------------------------------------------------------------------------------------------------
    static final String CARD_NOT_INSTALLED = "**Tailscale is not on this device.**";
    static final String CARD_OFF = "**Tailscale is installed, but not on.**";
    static final String CARD_ON = "**Tailscale is on.**";
    static final String CARD_WHY = "It lets your phone reach this device **when you're away from home**.";
    static final String CARD_SET_UP = "Set it up";
    static final String CARD_HOW = "How it works";
    static final String BATTERY_UNRESTRICTED = "Battery: **Unrestricted**";
    static final String BATTERY_LIMITED = "Battery: **not Unrestricted**. Android may stop Tailscale.";

    static final String FINISH_ONE = "**1.** On your phone, open Sminarium.";
    static final String FINISH_TWO = "**2.** Tap **Away from home**.";
    static final String FINISH_THREE = "**3.** Follow the steps. The last one is **Test**.";
    static final String FINISH_WIFI = "Turn **Wi-Fi off** on your phone for the test. It then proves the tunnel works.";
}
