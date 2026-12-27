package com.vokativ.phoneagent.authlab;

/** The words of the agent download ({@link AgentsActivity}), the Play build only. No Android classes. */
final class PartsWording {
    static final String TITLE_FIRST = "Which subscriptions do you have?";
    static final String INTRO_FIRST = "Pick the ones you pay for. Only their agents download to this device. You can add more later.";
    static final String TITLE_LATER = "Agents on this device";
    static final String INTRO_LATER = "Pick an agent to add. It downloads from Google Play.";
    static final String ROLE_DOWNLOAD = "Medium download. You pick your agents next.";
    static final String TOOLS = "Tools every agent uses";
    static final String TOOLS_INCLUDED = "Always included";
    static final String HERE = "On this device";
    static final String PICK_ONE = "Pick at least one";
    static final String WIFI = "Use Wi-Fi. Google Play may ask you to confirm the download.";
    static final String DOWNLOADING_TITLE = "Downloading your agents";
    static final String KEEP_OPEN = "Keep this screen open until it is done. New tasks wait until then.";
    static final String CONFIRM = "Google Play asks you to confirm this download.";
    static final String CONFIRM_BUTTON = "Open the question";
    static final String WAITING = "Waiting for Google Play";
    static final String INSTALLING = "Installing";
    static final String PLACING = "Google Play has the files and is putting them in place. This can take a minute.";
    static final String NOT_PLACED = "Google Play downloaded the agents, but Android did not put them in place. Restart this device, open the app and try again. Your tasks and sign-ins stay as they are.";
    static final String CANCEL = "Cancel the download";
    static final String CANCELING = "Cancelling";
    static final String NOT_SAVED = "This device could not save what it is about to download. Free some space and try again.";
    static final String CANCELED = "The download was cancelled.";
    static final String READY_TITLE = "Your agents are here";
    static final String READY = "Next, set up this device. You sign in to each agent later, from the phone you carry.";
    static final String READY_LATER = "Sign in to the new agent from the phone you carry.";
    static final String BUSY = "A task is running. Wait until it is done, or stop it, then add the agent.";
    static final String SETTINGS_ROW = "Add an agent";
    static final String SETTINGS_NOTE = "Download another agent to this device.";
    /** On the phone you carry: the agent's tile, and what a tap on it explains. */
    static final String TILE_NOT_HERE = "Not downloaded";
    static final String NOT_HERE_HOW = "On your spare device, open Settings and about, then Add an agent.";

    private PartsWording() { }

    static String roleCaption(String caption) { return caption + "\n" + ROLE_DOWNLOAD; }
    static String agent(String name) { return "Agent: " + name; }
    static String megabytes(long bytes) { return bytes <= 0 ? "" : AgentParts.megabytes(bytes) + " MB"; }
    static String total(long bytes) { return bytes <= 0 ? "" : "Download now: about " + megabytes(bytes); }
    static String button(long bytes) { return bytes <= 0 ? "Download" : "Download " + megabytes(bytes); }
    static String progress(long done, long total) { return total <= 0 ? WAITING : AgentParts.megabytes(done) + " of " + megabytes(total); }
    static String notHere(String name) { return name + " is not downloaded to your spare device"; }
    /** One line for an error answer of the host (a sign-in or a task for an agent that is not there). */
    static String notHereError(String name) { return notHere(name) + ". " + NOT_HERE_HOW; }

    /** What went wrong, and what to do; the numbers are Play's SplitInstallErrorCode. */
    static String failed(int code) {
        switch (code) {
            case -6: return "No connection to Google Play. Check the Wi-Fi and try again.";
            case -10: return "Not enough free space on this device. Free some space and try again.";
            case -1: case -8: return "Another download of this app is still running. Wait for it, then try again.";
            case -7: return "Google Play refused because the app was not on the screen. Keep this screen open and try again.";
            case -5: case -14: case -15: return "Google Play cannot download for this copy of the app. Install the app from Google Play, with the account you use there.";
            case -2: case -3: return "Google Play does not have this agent for this version of the app. Update the app and try again.";
            default: return "The download did not finish (Google Play error " + code + "). Try again.";
        }
    }
}
