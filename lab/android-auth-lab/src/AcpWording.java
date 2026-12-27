package com.vokativ.phoneagent.authlab;

import java.util.Locale;

/**
 * Every sentence the ACP screens show (the board, the session, "New task", the files), in one place like {@link Wording}: the screens
 * hold no words of their own. Plain Java, no Android classes. What an agent or the device sends (a message, a title, a file name, an error
 * text) is data and is shown as it arrives; the words here only frame it.
 */
final class AcpWording {
    private AcpWording() { }

    /** The home device (the spare phone or tablet that runs the agents) by its own name, else {@link Wording#SPARE_DEVICE}; {@code device} may be null. */
    private static String spare(String device) { return Wording.spare(device); }

    private static String capSpare(String device) { return Wording.capital(Wording.spare(device)); }

    // --- board ------------------------------------------------------------------------------------------------------------------------
    static final String BOARD_TITLE = "All tasks";
    static final String BOARD_HINT = "Tap a task to open its conversation.";
    static final String LINUX_MODE_TAG = "Linux mode";
    static final String OPEN_BOARD = "All tasks";
    static final String REFRESH = "Refresh";
    static final String REFRESH_DESCRIPTION = "Refresh the board";
    static final String NEW_TASK = "New task";
    static final String LOADING = "Loading\u2026";
    /** What New task waits for while it asks the device which agents are signed in (the capability probe; R2-22). */
    static String checkingAgents(String device) { return "Checking which agents " + spare(device) + " can use\u2026"; }
    /** What All tasks says while the device has not answered yet (R6-43, owner, not a blank screen). */
    static String boardLoading(String device) { return "Loading your tasks from " + spare(device) + "\u2026"; }
    static final String IMPORT_LOADING = "Getting ready\u2026";
    static final String UNTITLED = "Untitled";
    static final String ONE_SHOT_TITLE = "One task (no conversation)";
    static final String BOARD_EMPTY = "No tasks yet. Tap New task to start one.";
    static String groupsExplained(String device) { return "Needs you: only you can move it. Working on it: " + spare(device) + " has it. Didn't finish: it ended some other way. Done: it finished."; }
    static String noAcpOnDevice(String device) { return capSpare(device) + " cannot hold a conversation yet. New task still sends one task at a time."; }
    static final String UNOPENED = "Not opened yet";
    static final String RUNNING_MARK = "Working";
    static final String OPEN = "Open";
    static final String BOARD_SEARCH_HINT = "Search tasks\u2026";
    static final String BOARD_SEARCH_CLEAR = "Clear search";
    static final String BOARD_SEARCH_CLEAR_SYMBOL = "\u00d7";
    static final String BOARD_NO_MATCH = "No matching tasks.";
    static final String BOARD_NO_MATCH_PARTIAL = "No matching tasks among the ones that could be read.";
    static final String BOARD_CLEAR_FILTERS = "Clear filters";
    static String filterAll(int count) { return "All (" + count + ")"; }
    static String filterChipDescription(String label, boolean selected) { return label + (selected ? ", selected" : ""); }

    // --- asks: the flag for "this turn is waiting for you" (docs/ACP.md 8A) ----------------------------------------------------------------
    /** The label of the sub-lane inside Needs you that holds the rows the host only thinks are waiting (tier 2); shown only when the promotion switch is on. */
    static final String ASKS_LANE = "May be waiting for you";
    /** On a finished row the host did not flag: the user says it was waiting for them. Shadow review tap (the long-press menu of a row). */
    static final String TAP_MISSED = "You missed one";
    /** On a row the host flagged: the user says it was not waiting for them. Shadow review tap. */
    static final String TAP_UNNEEDED = "This didn't need me";
    static final String TAP_NOTED = "Noted. This phone keeps the tap and the rule names, never the message.";
    static final String TAP_FAILED = "Could not save that on this phone.";

    static String groupName(AcpBoard.Group group) {
        switch (group) {
            case NEEDS_YOU: return "Needs you";
            case WORKING: return "Working on it";
            case DIDNT_FINISH: return "Didn't finish";
            default: return "Done";
        }
    }

    static String groupDescription(AcpBoard.Group group, int count, boolean canCollapse, boolean open) {
        return groupName(group) + ", " + count + (count == 1 ? " task" : " tasks") + (canCollapse ? (open ? ". Expanded. Tap to collapse." : ". Collapsed. Tap to expand.") : "");
    }

    static String backendProblem(boolean vm, String device) { return vm ? "Can't reach Linux mode right now." : "Can't read the sessions on " + spare(device) + " right now."; }

    static String finishedAgo(String relative) { return "finished " + relative; }

    /** The line under a working row that has messages waiting behind the running turn. */
    static String waiting(int count) { return count == 1 ? "1 message waiting" : count + " messages waiting"; }

    static String reason(AcpBoard.Reason reason, String harness, String detail, String device) {
        switch (reason) {
            case PERMISSION: return "Asks your permission";
            case QUESTION: case ASKED: return "Has a question for you";
            case MAYBE_WAITING: return "Seems to wait for you";
            case SIGN_IN: return "Sign in to " + harness;
            case NOT_SENT: return "Not sent yet";
            case UNKNOWN_TASK: return "May have started: check the details";
            case IN_LINE: return "In line";
            case STARTING: return "Starting";
            case FAILED: return detail.isEmpty() ? "Could not start" : "Could not start: " + detail;
            case STOPPED: case ONE_SHOT_CANCELLED: return "Stopped";
            case REFUSED: return "The agent refused";
            case OUT_OF_ROOM: return "Ran out of room to answer";
            case TOO_MANY_STEPS: return "Stopped after too many steps";
            case DEVICE_RESTARTED: return capSpare(device) + " restarted";
            case AGENT_QUIT: return "The agent quit";
            case AGENT_STUCK: return "The agent stopped answering";
            case ERROR_ENDED: case ONE_SHOT_FAILED: return "Didn't finish";
            case EMPTY: return "No messages yet";
            default: return ""; // working and finished rows carry no extra line: the group says it
        }
    }

    static String rowAction(AcpBoard.Reason reason) {
        switch (reason) {
            case PERMISSION: case QUESTION: case ASKED: return "Answer";
            case SIGN_IN: return "Sign in";
            case NOT_SENT: case UNKNOWN_TASK: return "Details";
            default: return "";
        }
    }

    /** As below, naming the agent too (the row shows its shield when more than one agent has tasks, R6-38). */
    static String rowDescription(String title, String agent, String group, String reason, String time, boolean unseen) {
        return title + ". " + agent + ". " + group + (reason.isEmpty() ? "" : ". " + reason) + (unseen ? ". Not opened yet" : "") + ". " + time + ".";
    }

    static String rowDescription(String title, String group, String reason, String time, boolean unseen) {
        return title + ". " + group + (reason.isEmpty() ? "" : ". " + reason) + (unseen ? ". Not opened yet" : "") + ". " + time + ".";
    }

    static String spokenAge(double seconds, boolean unseen) {
        long s = (long) Math.max(0, seconds);
        String age;
        if (s < 60) age = "just now";
        else if (s < 3600) age = plural(s / 60, "minute") + " ago";
        else if (s < 86400) age = plural(s / 3600, "hour") + " ago";
        else if (s < 7 * 86400) age = plural(s / 86400, "day") + " ago";
        else age = plural(s / (7 * 86400), "week") + " ago";
        return unseen ? "Finished " + age : "Last action " + age;
    }

    private static String plural(long n, String unit) { return n + " " + unit + (n == 1 ? "" : "s"); }

    // --- new task -----------------------------------------------------------------------------------------------------------------------
    static final String WHICH_AGENT = "Pick an agent for this task";
    static final String WHERE_TITLE = "Where should it run?";
    static String vmNotSetUp(String device) { return "Linux mode is on " + spare(device) + " but not set up for this phone yet. Open the app on " + spare(device) + " to set it up."; }
    static String noAgentForConversation(String device) { return "No agent on " + spare(device) + " can hold a conversation right now. You can still give it one task."; }
    /** The empty conversation's message box (R2-23): the owner's own words for what to type. */
    static final String NEW_TASK_HINT = "Describe the task in your own words";
    static final String NEW_TASK_TITLE = "New task";
    static String opening(String agent, String device) { return "Opening a conversation with " + agent + " on " + spare(device) + "\u2026"; }
    static String gaveUp(String device) { return capSpare(device) + " did not answer for an hour, so the task was not sent."; }
    static final String CANNOT_SAVE = "Could not save the task on this phone. Try again.";
    /** Shown only when conversations are not available on the device (packaging, vault, ACP off; D44): the one-task path is all there is (R2-24). */
    static String oneShotExplained(String device) { return capSpare(device) + " cannot hold a conversation right now. You can still give an agent one task: it runs once and you get the result."; }
    static final String ONE_SHOT_BUTTON = "Give one task";
    static String sending(String device) { return "Sending to " + spare(device) + "\u2026"; }

    static String fileTooBig(long room) { return "Those files are too large to send in one message (at most about " + size(room) + " together)."; }

    static String uploadRefused(String code, String message, String device) {
        switch (code) {
            case "too_large": return "Those files are too large for " + spare(device) + " to take in one message.";
            case "not_controller": return SEND_NEEDS_TAKEOVER;
            default: return capSpare(device) + " would not take the files" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    static String attachedFile(String name, long bytes, boolean mention) {
        return (mention ? "Mentioned file " : "Attached file ") + name + ", " + size(bytes) + ". Tap to remove it.";
    }

    static String sentFile(String name, long bytes) { return "File: " + name + (bytes >= 0 ? " \u00b7 " + size(bytes) : ""); }

    static String attachedPhoto(int number) { return "Attached picture " + number + ". Tap to remove it."; }

    /** A command in the picker. Some agents describe a command in a whole paragraph: the list shows the first 160 characters so that more than one command fits on the screen. */
    static String commandLabel(String name, String description, String hint) {
        String detail = commandDetail(description, hint);
        return "/" + name + (detail.isEmpty() ? "" : "\n" + detail);
    }

    /** The lines under a command's bold name: its description cut to 160 characters, then its argument hint in brackets. */
    static String commandDetail(String description, String hint) {
        String shown = description.length() > 160 ? description.substring(0, 160).replaceAll("\\s+\\S*$", "") + "\u2026" : description;
        String tail = hint.isEmpty() ? "" : "(" + (hint.length() > 80 ? hint.substring(0, 80) + "\u2026" : hint) + ")";
        return shown.isEmpty() ? tail : tail.isEmpty() ? shown : shown + "\n" + tail;
    }

    /**
     * The Linux-mode choice of "Where should it run?". The owner's own words of 13 November 2026 (D61 had ruled out "home device"; he is
     * confirming the final form). One constant, so the final string is one edit.
     */
    static final String BACKEND_LINUX = "Linux mode on your home device";
    static String backendName(boolean vm) { return vm ? BACKEND_LINUX : "In the app"; }

    // The "What is Linux mode?" modal (owner, 13 November 2026: a tooltip that on a tap shows a modal explaining the Debian mode, with links to Wikipedia).
    static final String LINUX_INFO_TITLE = "What is Linux mode?";
    static final String LINUX_INFO_BUTTON = "What is Linux mode?";
    static String linuxInfoBody(String device) {
        return "Linux mode is a second, separate system that lives inside " + spare(device) + ". Technically it is a virtual machine: a pretend computer made by software. "
            + "It runs Debian, a free version of Linux. Your agents work in it the way they would on a laptop, and it is kept apart from the rest of the device.\n\n"
            + "Most people never need it, but it offers easier automatic upgrades of the harnesses (the programs that run an agent's AI model).";
    }
    static final String LINUX_INFO_MORE = "Read more:";
    static final String LINUX_INFO_CLOSE = "Close";
    static final String LINUX_INFO_NO_BROWSER = "This phone has no browser to open that page.";
    /** The Wikipedia pages of the modal, checked by reading them on 13 November 2026: {label, address}. There is no page for the Android Virtualization Framework. */
    static final String[][] LINUX_INFO_LINKS = {
        {"Virtual machine", "https://en.wikipedia.org/wiki/Virtual_machine"},
        {"Debian", "https://en.wikipedia.org/wiki/Debian"},
        {"Linux", "https://en.wikipedia.org/wiki/Linux"},
        {"Agent harness", "https://en.wikipedia.org/wiki/Agent_harness"},
        {"Linux on Android 16 (its \"Linux terminal\" section)", "https://en.wikipedia.org/wiki/Android_16#Linux_terminal"},
    };

    static String tryingAgain(String device) { return capSpare(device) + " did not answer. Trying again\u2026"; }

    static String createRefused(String code, String message, String device) {
        switch (code) {
            case "unknown_harness": return "That agent is not available on " + spare(device) + " any more.";
            case "too_many_sessions": return capSpare(device) + " keeps too many sessions. Delete an old one first.";
            default: return capSpare(device) + " would not start it" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    static String harnessName(String id) {
        switch (id) {
            case "codex": return Wording.CODEX;
            case "claude": return Wording.CLAUDE_CODE;
            case "agy": return Wording.ANTIGRAVITY;
            case "pi": return Wording.PI;
            case "omp": return "An earlier agent"; // paused (D65): never offered, so only an old task of it can name it
            case "vibe": return "Mistral Vibe";
            case "": return "";
            default: return id.startsWith("test-acp") ? (id.length() > 9 ? "Test agent (" + id.substring(9) + ")" : "Test agent") : Character.toUpperCase(id.charAt(0)) + id.substring(1);
        }
    }

    // --- the session ----------------------------------------------------------------------------------------------------------------------
    static final String BACK = "Back";
    static final String BACK_TO_BOARD = "Back";
    /** The session screen's menu button: it says what it holds (R2-28). */
    static final String OPTIONS = "Options";
    static final String FILES = "Files from the session";
    static final String SEND = "Send";
    static final String STOP = "Stop";
    static final String COMPOSER_HINT = "Message";
    static final String COMPOSER_BUSY_HINT = "Wait for the agent, or stop it";
    static final String COMPOSER_NEXT_HINT = "Message for after this answer";
    static final String SEND_NEXT = "Send next";
    static final String STEER = "Steer now";
    static final String STEER_DESCRIPTION = "Send this into what the agent is doing now";
    static final String NEXT_HELP = "The agent is working. \u201cSend next\u201d keeps your message and sends it when the agent has finished.";
    static final String STEER_HELP = "The agent is working. \u201cSend next\u201d keeps your message and sends it when the agent has finished. \u201cSteer now\u201d tells the agent right away, while it works, and it may change what it does.";
    static final String STEER_TEXT_ONLY = "Steering takes text only. Take the pictures and files off, or use Send next.";
    static final String NEXT_UP = "Next up";
    static final String REMOVE_NEXT = "Remove";
    static final String PUT_BACK = "Put back in the message box";
    static final String STEER_SENDING = "Sending into the agent's work\u2026";
    static final String YOU_STEER = "You, to the work in progress";
    static final String STEER_INJECTED = "The agent took it into what it is doing.";
    static final String STEER_LATE = "The agent had just finished, so this was sent as a normal message.";
    static final String STEER_LATE_SENDING = "The agent had just finished. Sending this as a normal message\u2026";
    static final String STEER_LATE_FAILED = "The agent had just finished, but this could not be sent as a normal message. It may still have arrived: look before you send it again.";

    /** What a steering message says after the adapter answered {@code promptRequired}: only "sent" once the host took the ordinary message. */
    static String steerLate(String fallback) {
        return "sent".equals(fallback) ? STEER_LATE : "failed".equals(fallback) ? STEER_LATE_FAILED : STEER_LATE_SENDING;
    }
    static final String STEER_FAILED = "The agent could not take this into its work. Send it as a normal message if you still want it.";
    static final String STEER_NOT_RUNNING = "The agent is not working on anything now. Use Send.";
    static final String STEER_UNSUPPORTED = "This agent cannot take a message while it works.";
    static final String QUEUE_FULL = "Eight messages are already waiting. Wait for the agent or remove one.";
    static final String KEEP_GOING = "Keep going";
    static final String STOP_AND_DROP = "Stop and drop the waiting messages";
    static final String PROMPT_TOO_BIG_TAIL = " Remove a picture or a file, or shorten the text, and send again.";
    static String promptTooBig(long bytes, long limit, String device) { return "This message is too big for " + spare(device) + ": it is about " + size(bytes) + " and " + spare(device) + " takes at most " + size(limit) + "." + PROMPT_TOO_BIG_TAIL; }
    static String answerUnconfirmed(String device) { return capSpare(device) + " did not say whether your answer arrived. Checking what it holds now."; }
    /** {@code device} is the phone or tablet this phone is paired with now: the task was meant for a different one. */
    static String pendingOtherDevice(String device) { return "A task you started was meant for a different phone or tablet than the one this phone is paired with now. It has not been sent to " + spare(device) + "."; }
    static String pendingMove(String device) { return "Send it to " + spare(device); }
    static final String PENDING_DROP = "Discard it";
    static final String PENDING_CREATED_THERE = "That task was already made on a different phone or tablet, so it cannot be moved. You can discard it.";
    static String cancelledAfterCreate(String device) { return "Cancelled. The task was already made on " + spare(device) + ", so it is on your board without your message. Your message is still here."; }
    static final String DELETE_NEEDS_TAKEOVER = "Another phone is controlling this task, so it was not deleted. Take over to delete it.";
    static final String TAKE_OVER_AND_DELETE = "Take over and delete";
    static final String STOP_TITLE = "Stop the agent?";
    static final String IMPORTED_NOTE = "This conversation was loaded from the agent's own history. What you wrote then is shown; the agent's earlier answers follow.";
    static final String COMPOSER_DESCRIPTION = "Message to the agent";
    static final String SEND_FAILED = "Not sent. Your message is still here: tap Send to try again.";
    static final String STOP_FAILED = "Could not stop it. Try again.";
    static final String ANSWER_FAILED = "Your answer was not sent. Try again.";
    static final String SETTING_FAILED = "Could not change that. Try again.";
    static final String SEND_NEEDS_TAKEOVER = "Another phone is controlling this session. Take over to continue.";
    static final String TAKE_OVER = "Take over";
    static final String TAKE_OVER_FAILED = "Could not take over. Try again.";
    static final String SHOW_EARLIER = "Show earlier messages";
    static final String EARLIER_FAILED = "Could not load earlier messages.";
    static final String JUMP_TO_LATEST = "Jump to latest";
    static String sessionGone(String device) { return "This session was deleted on " + spare(device) + "."; }
    static final String START_FAILED = "The agent could not start.";
    static final String RETRY_BY_MESSAGE = "Send a message to try again.";
    static final String OPEN_SIGN_IN = "Open sign-in";
    static final String CONTEXT_RESET = "The agent lost its memory of the earlier conversation. What you see here is kept, but the agent starts fresh.";
    static final String YOU = "You";
    static final String ANOTHER_PHONE = "Another phone";
    static final String THINKING = "Thinking\u2026";
    static final String THOUGHT = "Thought";
    static final String SHOW_THOUGHT = "Show the agent's thoughts";
    static final String HIDE_THOUGHT = "Hide the agent's thoughts";
    static final String PLAN = "Plan";
    static final String CODE = "code";
    static final String COPY = "Copy";
    static final String COPY_CODE = "Copy this code";
    static final String COPIED = "Copied";
    static final String SHOW_LESS = "Show less";
    static final String MODE_TITLE = "Mode";
    static final String IMPORT_BUTTON = "Bring in an earlier conversation";
    static final String IMPORT_TITLE = "Bring in an earlier conversation";
    /** What the import screen is, in three short lines (R6-45: not laptops or other devices, only the agents on the spare device; its use is a reinstall or a task missing here). */
    static String importExplain(String device) {
        return "**These are past conversations your agents already have on " + spare(device) + ".**\n"
            + "Use this after you reinstall the app, or when a task is missing here.\n"
            + "Pick one to carry on. It opens paused, and your next message wakes the agent.";
    }
    static final String IMPORT_WHICH = "Which agent's conversations?";
    static final String IMPORT_CAPTION = "Your agents keep their own past conversations on the spare device. Bring one back here, for example after you reinstall the app.";
    /**
     * The board's line when the device holds earlier conversations that are not on the board (owner, 13 November 2026): how many, where, and the way in. One reads "Found 1 earlier conversation
     * on X \u00b7 Bring it in"; {@code more} (the device read only its first pages) says "at least".
     */
    static String importFound(long count, boolean more, String device) {
        boolean one = count == 1 && !more;
        return "Found " + (more ? "at least " : "") + count + (one ? " earlier conversation on " : " earlier conversations on ") + spare(device) + " \u00b7 " + (one ? "Bring it in" : "Bring them in");
    }
    static String importNoAgent(String device) { return "No agent on " + spare(device) + " can show its earlier conversations."; }
    static final String IMPORT_SHOW = "Show its conversations";
    static final String IMPORT_MORE = "Show more";
    static String importNone(String device) { return "This agent has no saved conversations on " + spare(device) + "."; }
    static final String IMPORT_ONE = "Import";
    static final String IMPORT_OPEN = "Already here: open";
    static final String IMPORT_ASKING = "Asking the agent for its conversations\u2026 this can take a little while.";
    static final String IMPORTING = "Importing\u2026 the agent is loading the conversation.";
    static String importSlow(String device) { return capSpare(device) + " did not answer in time. Try again."; }
    static final String IMPORT_FAILED = "The import did not work. Try again.";
    static final String DELETE_CHECKING = "Checking what can be deleted\u2026";
    static final String BRANCH = "Branch from here";
    static final String BRANCH_TITLE = "Branch this conversation?";
    static final String BRANCH_EXPLAIN = "This makes a new session that starts with the conversation so far. The original stays as it is.";
    static final String BRANCHING = "Making a branch\u2026";
    static final String BRANCH_FAILED = "Could not make a branch. Try again.";
    static final String ATTACH_FILE = "Attach a document";
    static final String TOO_MANY_FILES = "At most 8 files in one message.";
    static final String FILE_FAILED = "That file could not be read.";
    static final String VOICE_NOT_YET = "Voice notes aren't supported yet.";
    static String uploadFailed(String device) { return "The files did not reach " + spare(device) + ". Your message is still here: tap Send to try again."; }
    static String mentionUnknown(String device) { return capSpare(device) + " did not say where this session keeps its files, so the file cannot be named. Refresh and try again."; }
    static final String MENTION = "Mention in the next message";
    static final String MENTIONED = "Mentioned. It goes with your next message.";
    static final String AGENT_IMAGE = "A picture from the agent";
    static final String IMAGE_NOT_SHOWN = "A picture from the agent, too large or not readable here.";
    static String imageOnDevice(long bytes, String device) {
        return "A picture (" + size(bytes) + ") is on " + spare(device) + ".";
    }
    static final String OUTPUT_CUT = "Only the end of a long output is kept.";
    static final String SHOW_SUMMARY = "Show what it kept";
    static final String HIDE_SUMMARY = "Hide what it kept";
    static final String PHOTO = "Add photo";
    static final String ATTACH_PHOTO = "Add a photo to your message";
    static final String SENT_IMAGE = "A picture you sent";
    static final String PHOTO_FAILED = "That picture could not be read.";
    static final String PHOTO_TOO_BIG = "That picture is too large to send, even made smaller.";
    static final String TOO_MANY_PHOTOS = "At most 4 pictures in one message.";
    static final String SLASH = "/ Extra commands";
    static final String COMMANDS = "Extra commands";
    static final String COMMANDS_DESCRIPTION = "Extra commands this agent offers. You never need them: pick one to put it in your message";
    static final String COMMANDS_EXPLAIN = "Optional shortcuts this agent understands. You can always just write what you want.";
    // --- the photo button follows what the agent can do (R4-12): "No photos" says so; a tap says it in a sentence ---
    static final String PHOTO_NO = "No photos";
    static String photoUnsupported(String harness) { return (harness.isEmpty() ? "This agent" : harness) + " can't look at photos. Describe the picture in words instead."; }
    static String photoUnsupportedDescription(String harness) { return PHOTO_NO + ". " + photoUnsupported(harness); }
    static final String PHOTO_NOT_YET = "Photos can be added once the agent has started.";
    // --- Mistral Vibe: wide permission or asking (owner, 20 and 21 November 2026; #140 R6-32 to R6-34) ---
    static final String VIBE_WIDE = "Wide permission";
    static final String VIBE_ALL = "Approves every action";
    static final String VIBE_ASKS = "Asks before each action";
    static final String VIBE_SOME = "Asks before some actions";
    /** {@code blanket}: a task kept from before 21 November 2026 in Vibe's own auto-approve, which is not limited to the task's folder (review of #147). */
    static String vibeState(boolean wide, boolean blanket, boolean some) { return blanket ? VIBE_ALL : wide ? VIBE_WIDE : some ? VIBE_SOME : VIBE_ASKS; }
    static String vibeSwitchLabel(boolean wide) { return wide ? "Ask first" : "Give wide permission"; }
    static String vibeSwitchDescription(boolean wide) { return wide ? "Switch to asking before each action" : "Give wide permission in this task's folder"; }
    /** After a change the agent did not take: the tile keeps what is shown, which also drops the change that is waiting. */
    static final String VIBE_KEEP = "Keep this";
    static String vibeKeepDescription(String state) { return state + ". Keep this: the change you asked for did not take, and no message goes out until you do"; }
    /** The one line under the agent in New task: what it does until the user says otherwise. */
    static final String VIBE_NOTE_WIDE = "Gets wide permission in the task's folder. You can change it in the task.";
    static final String VIBE_NOTE_ASKS = "Asks before each action. You can change it in the task.";
    // --- Continue in the Claude app (docs/ACP.md 6.10; owner, 24 November 2026: Claude only for now, on for new tasks after one explanation, a clear Off, existing tasks unchanged, one writer at a time) ---
    static final String CONTINUE_TITLE = "Continue in the Claude app?";
    static String continueExplain(String device) {
        return "With this on, a new Claude task also shows up in the Claude app (Code tab) and at claude.ai/code, so you can carry on from there.\n\n"
            + "To do that, Claude keeps a copy of the conversation and of what the agent does in it. The work itself still runs on " + spare(device) + ".\n\n"
            + "Only one of you writes at a time: while the Claude app is working, you watch here and can stop it.\n\n"
            + "You can turn it off for one task, or for all new Claude tasks. Turning it off disconnects the app; it does not delete what Claude already holds.";
    }
    static final String CONTINUE_KEEP_ON = "Keep it on";
    static final String CONTINUE_TURN_OFF = "Turn it off";
    /** The line under Claude in New task, and the button beside it. */
    static final String CONTINUE_NOTE_ON = "New tasks also show in the Claude app.";
    static final String CONTINUE_NOTE_OFF = "New tasks stay here: not shown in the Claude app.";
    static String continueNewDescription(boolean on) { return on ? "Turn off showing new Claude tasks in the Claude app" : "Show new Claude tasks in the Claude app"; }
    /** The row in a Claude task: what is true now, and the one button. */
    static final String CONTINUE_CONNECTED = "Shown in the Claude app (Code tab)";
    static final String CONTINUE_CONNECTING = "Connecting to the Claude app\u2026";
    static final String CONTINUE_WAITING = "Will connect to the Claude app while the task runs";
    static final String CONTINUE_OFF = "Not shown in the Claude app";
    static final String CONTINUE_TURNING_OFF = "Disconnecting from the Claude app\u2026";
    static final String CONTINUE_UNAVAILABLE = "Not connected: this version of Claude Code cannot continue in the app";
    static String continueNotConnected(String reason) { return reason == null || reason.isEmpty() ? "Not connected to the Claude app" : "Not connected to the Claude app: " + reason; }
    static final String CONTINUE_BUTTON_OFF = "Turn off";
    static final String CONTINUE_BUTTON_ON = "Turn on";
    static final String CONTINUE_BUTTON_AGAIN = "Try again";
    /** While the Claude app has the turn: the box is closed, the words say why, and Stop still works. */
    static final String CONTINUE_WATCHING = "The Claude app is working on this task. You can watch here, or press Stop.";
    static final String CONTINUE_WATCHING_HINT = "The Claude app has this task right now";
    static final String CONTINUE_SETTING_FAILED = "Could not change that. Try again.";
    /** The label of a message written in the Claude app while the task was connected to it. */
    static final String YOU_IN_APP = "You, in the Claude app";
    // --- the thinking level control (R4-13) ---
    static String thinkingLine(String label, String level) { return AcpModes.joined(label, level); }
    static String thinkingDescription(String label, String level) { return label + ": " + level + ". Slide to change it."; }
    /** Said by a screen reader for the whole control: the level, the stop out of how many, and how to change it. */
    static String thinkingDescription(String label, String level, int position, int stops) {
        return label + ": " + level + (position > 0 ? ". Step " + position + " of " + stops : "") + ". Swipe up or down to change it.";
    }
    static String thinkingDefaultDescription(String label, boolean chosen) { return label + " default" + (chosen ? ", selected" : ". Tap to let the agent choose again"); }
    /** Under the control while the agent's own default is in force: it picks, and the steps are still there to move to. */
    static String thinkingDefaultNote() { return "The agent decides how long to think. Tap a step to choose yourself."; }
    /** The one line about what moving up costs, for the list and the Options row (R6-26: an unexplained control). */
    static String thinkingExplain(boolean onOff) {
        return onOff ? "The higher setting thinks longer: slower, uses more of your plan."
            : "Higher thinks longer: slower, uses more of your plan.";
    }
    static final String TAP_TO_CHANGE = "Tap to change.";
    // --- where the agent works, in the app's own words (R4-07) ---
    static final String WORKS_ROW = "Where this task works";
    static final String PATH_TITLE = "Where this is";
    static final String PATH_COPY = "Copy path";
    static String pathExplain(String device) { return "This is in the app's own workspace on " + spare(device) + ". Its full path is:"; }
    static final String PATH_CLOSE = "Close";
    // --- the end of a turn (R4-17) ---
    /** The status line after a turn that failed: never "Ready for your next message" as if all were well (issue: SCREENS.md finding 2, 13 November 2026). */
    static final String TURN_FAILED = "Your last message did not go through. The reason is below; send it again when it is fixed.";
    static final String ERROR_DETAILS = "Show details";
    static final String ERROR_DETAILS_HIDE = "Hide details";

    /**
     * One plain sentence for an agent's error, from codes the providers send (the raw text stays behind a "Show details" tap). An unknown error gets a short
     * generic line. Checked: AcpClientCoreCheck.
     */
    static String agentError(String raw) {
        String low = raw == null ? "" : raw.toLowerCase(java.util.Locale.ROOT);
        if (low.contains("billing_vibe_budget_exhausted") || low.contains("vibe budget exhausted")) return "Mistral says your Vibe allowance is used up.";
        if (low.contains("usage_limit_reached") || low.matches("(?s).*\\b(hit|reached|exceeded)\\b.{0,40}\\busage limit.*") || low.contains("usage limit has been reached"))
            return "The agent's subscription has reached its usage limit. Try again after it resets.";
        if (low.contains("insufficient_quota") || low.contains("quota exceeded") || low.contains("resource_exhausted") || low.contains("rate_limit_exceeded")
                || low.contains("too many requests") || low.matches("(?s).*\\bstatus\\D{0,3}429\\b.*"))
            return "The provider says the limit is reached for now. Try again later.";
        if (low.matches("(?s).*\\bstatus\\D{0,3}402\\b.*") || low.contains("payment required"))
            return "The provider says the plan has no allowance left.";
        if (low.matches("(?s).*\\bstatus\\D{0,3}401\\b.*") || low.contains("unauthorized") || low.contains("not logged in") || low.contains("invalid api key") || low.contains("missing api key"))
            return "The agent is not signed in any more. Sign in again under Sign-ins.";
        return "The agent stopped with an error.";
    }

    static String turnFooter(String stopReason, double seconds) {
        String word = "end_turn".equals(stopReason) ? "Finished" : "cancelled".equals(stopReason) ? "Stopped" : null;
        if (word == null) return null;
        return seconds < 0 ? word : word + " \u00b7 " + duration(seconds);
    }
    /** 12 s, 1 min 5 s, 1 h 2 min: a turn's length as a person says it; under one second is "under 1 s". */
    static String duration(double seconds) {
        long s = Math.round(seconds);
        if (seconds < 1) return "under 1 s";
        if (s < 60) return s + " s";
        if (s < 3600) return s / 60 + " min" + (s % 60 == 0 ? "" : " " + s % 60 + " s");
        return s / 3600 + " h" + (s % 3600 / 60 == 0 ? "" : " " + s % 3600 / 60 + " min");
    }
    static String showingLast(int shown, int total) { return "Showing the last " + shown + " of " + total + " lines."; }
    static String showingFirst(int shown, int total) { return "Showing the first " + shown + " of " + total + " lines."; }
    static final String COMMAND_INSERT = "Insert";
    static String commandInsertDescription(String name) { return "Insert /" + name + " in your message"; }
    static final String NOT_CHOSEN = "not chosen";
    static final String CHOOSE_MODEL = "No model is chosen yet. Open \u2726 Superpowers and pick one before you send a message.";
    static final String ON = "On";
    static final String OFF = "Off";
    static final String KEEP_CURRENT = "Keep the current mode";
    // --- "Pause session" was read as a mystery (R4-14); it says what it does: the agent's process stops to free the device, the conversation is kept ---
    static String pauseSession(String device) { return "Free up " + spare(device); }
    static String pauseLine(String device) { return "Stops the agent to free up " + spare(device) + ". Your conversation is kept, and it continues when you come back."; }
    static String pauseTitle(String device) { return "Free up " + spare(device) + "?"; }
    static String pauseExplain(String device) { return pauseLine(device) + " A turn that is running is cancelled."; }
    static final String PAUSE_CONFIRM = "Free up";
    static final String PAUSE_FAILED = "Could not free it up. Try again.";
    static String deleteSession(String device) { return "Delete this task from " + spare(device); }
    static String deleteTitle(String device) { return "Delete this task from " + spare(device) + "?"; }
    static final String DELETE_TASK = "Delete task";
    /** What a delete removes, as the sentence the two explanations start with. */
    private static String deleteExplainCopy(String device) { return "This removes the task from " + spare(device) + ": the conversation as it is kept there and the files the agent made. The agent's AI model is not touched."; }
    static String deleteExplain(String device) { return deleteExplainCopy(device) + " This agent cannot be asked to delete its own copy, so it may keep its own history of the conversation. It cannot be undone."; }
    static final String DELETE_FAILED = "Could not delete it. Try again.";
    static final String REFRESH_SESSION = "Refresh";
    // --- report offensive or harmful output (Play's AI-content rule): a sheet in the app that posts to the developer's Google Form (ReportForm, owner 12 December 2026);
    // the email draft is the fallback when that send fails ---
    static final String REPORT_SESSION = "Report offensive or harmful output";
    static final String REPORT_TITLE = "Report to the developer";
    static final String REPORT_REASON = "What is wrong?";
    static final String REPORT_NOTE_HINT = "Your note (optional)";
    static final String REPORT_EXPLAIN = "The reason, your note, the agent, the task id and the app version go to the developer through a Google form. No messages and no files.";
    static final String REPORT_SEND = "Send";
    static final String REPORT_SENDING = "Sending\u2026";
    static final String REPORT_SENT = "Thanks. Your report was sent.";
    static final String REPORT_FAILED_TITLE = "The report was not sent";
    static final String REPORT_FAILED = "There may be no connection right now. Press Send to try again, or send it as an email: your email app opens a draft to the developer with the reason, your note, the task id, the agent and the time, and no messages and no files. Nothing is sent until you press send there.";
    static final String REPORT_OPEN = "Write an email";
    static final String REPORT_ADDRESS = "info@vulcanusholdings.com";
    static final String REPORT_SUBJECT = "Sminarium report: offensive or harmful output";
    static final String REPORT_NO_EMAIL_APP = "No email app found. Write to " + REPORT_ADDRESS + ".";
    /** The report email as plain data, so a check can read exactly what the intent will carry: action, data URI, recipient, subject, body. */
    static final class ReportDraft {
        final String action, uri, to, subject, body;
        private ReportDraft(String action, String uri, String to, String subject, String body) { this.action = action; this.uri = uri; this.to = to; this.subject = subject; this.body = body; }
    }
    /** Only the session id, the agent id and the time go in: no message text, no file name, no title (a caller has no way to pass any). */
    static ReportDraft reportDraft(String sessionId, String agent, long nowMillis) { return reportDraft(sessionId, agent, nowMillis, null, null); }
    /** The fallback of a report the form did not take: the same draft, with the reason and the note the user chose in the sheet on top. */
    static ReportDraft reportDraft(String sessionId, String agent, long nowMillis, String reason, String note) {
        java.text.SimpleDateFormat utc = new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        utc.setTimeZone(java.util.TimeZone.getTimeZone("UTC"));
        String safeAgent = (agent == null || agent.trim().isEmpty()) ? "unknown" : agent;
        return new ReportDraft("android.intent.action.SENDTO", "mailto:" + REPORT_ADDRESS, REPORT_ADDRESS, REPORT_SUBJECT, reportBody(sessionId, safeAgent, utc.format(new java.util.Date(nowMillis)), reason, note));
    }
    static String reportBody(String sessionId, String agent, String utcTime) { return reportBody(sessionId, agent, utcTime, null, null); }
    static String reportBody(String sessionId, String agent, String utcTime, String reason, String note) {
        boolean hasReason = reason != null && !reason.trim().isEmpty(), hasNote = note != null && !note.trim().isEmpty();
        return (hasReason ? "Reason: " + reason.trim() + "\n\n" : "")
            + (hasNote ? note.trim() + "\n\n\n" : "What went wrong (please describe in your own words):\n\n\n")
            + "--\n"
            + "Session id: " + sessionId + "\n"
            + "Agent: " + agent + "\n"
            + "Time (UTC): " + utcTime + "\n"
            + "This draft holds no message text and no files. Include the offending text only if you choose to type or paste it above.\n";
    }
    static final int TEXT_PREVIEW_LINES = 12, DIFF_MAX_LINES = 120;

    static String stateLine(String state, String harness, String queueReason, String errorCode, String device) {
        String who = harness.isEmpty() ? "The agent" : harness;
        switch (state) {
            case "queued":
                if ("device_busy".equals(queueReason)) return "In line. " + capSpare(device) + " is busy with something else, so " + who + " waits its turn.";
                if ("agent_busy".equals(queueReason)) return "In line. " + who + " is working on other tasks, so this one waits its turn.";
                if ("device_full".equals(queueReason)) return "In line. " + capSpare(device) + " is running as many tasks as it should, so this one waits its turn.";
                if ("low_memory".equals(queueReason)) return "In line. " + capSpare(device) + " is short of memory, so this one waits until a task ends.";
                if ("cleaning_up".equals(queueReason)) return "In line. " + capSpare(device) + " is cleaning up after the last run, so this one starts in a moment.";
                if ("needs_restart".equals(queueReason)) return "In line. " + capSpare(device) + " could not finish cleaning up. Restart the app: this one starts then.";
                if ("login_expiring".equals(queueReason)) return "In line. " + who + "'s sign-in is about to run out, so this one waits until the other task ends.";
                return "In line.";
            case "starting": return "Starting " + who + "\u2026";
            case "running": return who + " is working.";
            case "requires_action": return who + " is waiting for your answer.";
            case "idle": return "Ready for your next message.";
            case "parked": return "Resting. Your next message wakes " + who + " up.";
            case "failed": return "auth_required".equals(errorCode) ? "Needs you to sign in." : who + " could not start.";
            default: return state;
        }
    }

    static String subtitle(String harness, boolean vm) { return harness + " \u00b7 " + (vm ? "Linux mode" : "the app"); }

    static String signInNeeded(String harness, boolean vm, String device) {
        return vm ? harness + " needs a sign-in. Open the Terminal app on " + spare(device) + " and sign in there." : harness + " needs you to sign in on " + spare(device) + " first.";
    }

    static String noAsking(String harness) {
        return harness + " does not ask before it uses tools: it can run commands and change files by itself. Stop it from here if you need to.";
    }

    static String otherController(String name) {
        return "Another phone" + (name.isEmpty() ? "" : " (" + name + ")") + " is controlling this session. You can read along. To send messages, take over.";
    }

    static String reconnecting(long seconds, String device) { return "Can't reach " + spare(device) + ". Trying again" + (seconds > 0 ? " in " + seconds + " s" : " now") + "."; }

    /** The status line of a task whose first reading from the device has not come and cannot be had now: said instead of "Loading…" for ever (owner review, 27 November 2026). */
    static String cannotLoad(String device) { return "Can't load this task from " + spare(device) + " right now."; }

    /** Under "Refresh" and "Try now", at once: the tap did something. */
    static String retryingNow(String device) { return "Trying " + spare(device) + " again\u2026"; }

    /** ... and when that try ended without an answer; {@code clock} is the time of day it ended ("11:34:12"). */
    static String stillCannotReach(String device, String clock) { return "Still can't reach " + spare(device) + ". Tried again at " + clock + "."; }

    static String usage(long used, long size, double cost, String currency) {
        if (used < 0) return "";
        String text = tokens(used) + (size > 0 ? " of " + tokens(size) : "") + " used";
        if (cost >= 0 && !currency.isEmpty()) text += " \u00b7 " + String.format(Locale.ROOT, "%.2f", cost) + " " + currency;
        return text;
    }

    private static String tokens(long n) {
        if (n >= 1_000_000) return String.format(Locale.ROOT, "%.1fM", n / 1e6);
        if (n >= 1000) return String.format(Locale.ROOT, "%.1fk", n / 1e3);
        return Long.toString(n);
    }

    static String modeChip(String name) { return "Mode: " + name; }

    static String modeChipDescription(String name) { return "Mode: " + name + ". Tap to change."; }

    static String optionChip(String label, String value) { return AcpModes.joined(label, value); }

    static String optionChipDescription(String label, String value) { return AcpModes.joined(label, value) + ". Tap to change."; }

    // --- the model in use (R2-28, R2-29): the chip under the title says what is true now ---
    static final String MODEL = "Model";
    /** The chip while the agent is starting: no model is running yet, so none is claimed. */
    static final String MODEL_STARTING = "Model: getting ready\u2026";
    static final String MODEL_WAITING = "The agent is still starting. You can pick a model in a moment.";
    static final String MODEL_CHOOSE = "Choose a model";
    static String settingRow(String label, String value) { return AcpModes.joined(label, value); }
    // --- one plain line under each row of Superpowers (R6-27: "What is everything here?") ---
    static final String FILES_LINE = "Pictures and files this task made or used.";
    static String worksLine(String device) { return "The folder on " + spare(device) + " where this task keeps its files."; }
    static final String BRANCH_LINE = "Starts a copy of this conversation. The original stays as it is.";
    static String refreshLine(String device) { return "Loads the latest from " + spare(device) + " if this screen looks out of date."; }
    static final String PREFS_SENT_LINE = "The notes you gave the agent when this task began.";

    // --- tool blocks (R2-31): one line, details on tap ---
    static final String SHOW_DETAILS = "Show details";
    static final String HIDE_DETAILS = "Hide details";
    static String toolFold(String kind, String title, String status) { return kind + (title.isEmpty() ? "" : ": " + title) + " \u00b7 " + status; }
    static String toolFoldDescription(boolean expanded, String summary) { return summary + ". " + (expanded ? HIDE_DETAILS : SHOW_DETAILS) + "."; }

    // --- links in an answer (R2-27; D62) ---
    static final String LINK_CANNOT_OPEN = "No app on this phone could open that link.";

    static String fullAutoTitle(String name) { return "Switch to \u201c" + name + "\u201d?"; }

    static String fullAutoWarning(String name, String harness) {
        String who = harness.isEmpty() ? "The agent" : harness;
        return "In this mode " + who + " runs commands and changes files without asking you first. It can delete or overwrite your work and use the network. "
            + "Switch only for work you could redo. You can switch back at any time.";
    }

    static String switchTo(String name) { return "Switch to " + name; }

    static String importDescription(boolean fresh, String title) { return (fresh ? "Import " : "Open ") + (title.isEmpty() ? UNTITLED : title); }

    static String listRefused(String code, int status, String message, String device) {
        if (code.equals("unsupported")) return "This agent cannot show its earlier conversations.";
        if (code.equals("busy")) return capSpare(device) + " is busy with something else. Try again in a moment.";
        return "Could not get the list" + (message.isEmpty() ? "." : ": " + message);
    }

    static String importRefused(String code, String message, String device) {
        switch (code) {
            case "import_failed": return "The agent could not load that conversation" + (message.isEmpty() ? "." : ": " + message);
            case "too_many_sessions": return capSpare(device) + " keeps too many sessions. Delete an old one first.";
            case "busy": return capSpare(device) + " is busy with something else. Try again in a moment.";
            case "unsupported": return "This agent cannot import conversations.";
            default: return IMPORT_FAILED;
        }
    }

    /** The last two folders of the path the agent knew the conversation under: enough to tell projects apart, not a path to trust. */
    static String folderHint(String cwd) {
        if (cwd.isEmpty()) return "";
        String[] parts = cwd.replace('\\', '/').split("/");
        StringBuilder out = new StringBuilder();
        int from = Math.max(0, parts.length - 2);
        for (int i = from; i < parts.length; i++) if (!parts[i].isEmpty()) out.append(out.length() > 0 ? "/" : "").append(parts[i]);
        return out.toString();
    }

    /** How long ago a conversation was last used: ISO 8601 text or Unix seconds; empty if not said or not understood. */
    static String updatedHint(Object updated, long nowMillis) {
        double seconds = -1;
        if (updated instanceof Number) seconds = ((Number) updated).doubleValue();
        else if (updated instanceof String && !((String) updated).isEmpty()) {
            try { seconds = java.time.Instant.parse((String) updated).toEpochMilli() / 1000.0; } catch (RuntimeException notIso) { seconds = -1; }
        }
        if (seconds < 0) return "";
        return spokenAge(nowMillis / 1000.0 - seconds, false).replace("Last action ", "");
    }

    static String branchRefused(String code, String message, String device) {
        switch (code) {
            case "turn_active": return "Wait for the agent to finish, or stop it, before branching.";
            case "unsupported": return "This agent cannot branch a conversation.";
            case "busy": return capSpare(device) + " is busy. Try again in a moment.";
            default: return "Could not make a branch" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    static String steerRefused(String code, String message, String device) {
        switch (code) {
            case "unsupported": return STEER_UNSUPPORTED;
            case "not_running": return STEER_NOT_RUNNING;
            case "unsupported_content": return "This agent cannot take that kind of message.";
            case "busy": return capSpare(device) + " is busy. Try again in a moment.";
            default: return "Not sent" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    static String sendRefused(String code, String message) {
        switch (code) {
            case "turn_active": return "The agent is still working. Wait for it, or stop it first.";
            case "queue_full": return QUEUE_FULL;
            case "unsupported_content": return "This agent cannot take that kind of message.";
            default: return "Not sent" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    static String answerRefused(String code, String message) {
        if ("bad_option".equals(code)) return "That is not a choice the agent offered. Refresh and try again.";
        return "Your answer was not sent" + (message.isEmpty() ? "." : ": " + message);
    }

    static String settingRefused(String code, String message) {
        switch (code) {
            case "unsupported": return "This agent does not allow changing that.";
            case "not_ready": return "The agent is not running yet. Try again in a moment.";
            default: return "Could not change that" + (message.isEmpty() ? "." : ": " + message);
        }
    }

    /** A line in the session in the app's words; null for events that are not worth a line. */
    static String note(String type, String text, String reason, String device) {
        switch (type) {
            case "turn_error": return agentError(text);
            case "turn_stop": return stopReason(reason, device);
            case "request_failed": return "The agent refused that" + (text.isEmpty() ? "." : ": " + text);
            case "adapter_exited": return "The agent program quit.";
            case "context_reset": return contextReset(reason);
            case "cancel_forced": return "The agent did not stop when asked, so it was stopped.";
            case "stalled": return "The agent was quiet for too long.";
            case "host_restarted": return capSpare(device) + " restarted.";
            case "elicitation_complete": return "The agent finished what the sign-in link was for.";
            case "config_failed": return "A setting could not be applied.";
            case "truncated": return "Some very long text was cut short.";
            case "oversized_event_omitted": return "One part of the conversation was too large to show.";
            case "imported": return IMPORTED_NOTE;
            default: return null;
        }
    }

    /** The agent restarted without the conversation's memory ({@code context_reset.why}); what you see here is kept. */
    static String contextReset(String why) {
        String because;
        switch (why) {
            case "revive_timeout": because = "it did not bring the earlier conversation back in time";
                break;
            case "revive_failed": because = "it could not load the earlier conversation";
                break;
            case "not_offered": because = "this agent cannot reopen an earlier conversation";
                break;
            default: because = "";
        }
        return "The agent restarted and lost the conversation's memory" + (because.isEmpty() ? "" : " because " + because) + ". What you see here is kept, but the agent starts fresh from your next message.";
    }

    static String stopReason(String reason, String device) {
        switch (reason) {
            case "cancelled": return "You stopped this.";
            case "refusal": return "The agent refused to go on.";
            case "max_tokens": return "The agent ran out of room for its answer.";
            case "max_turn_requests": return "The agent stopped after too many steps.";
            case "host_restarted": return capSpare(device) + " restarted while this was working.";
            case "adapter_exited": return "The agent program quit.";
            case "adapter_stalled": return "The agent stopped answering and was stopped.";
            default: return "It ended with an error.";
        }
    }

    static String toolKind(String kind) {
        switch (kind) {
            case "read": return "Read";
            case "edit": return "Edit";
            case "delete": return "Delete";
            case "move": return "Move";
            case "search": return "Search";
            case "execute": return "Run";
            case "think": return "Think";
            case "fetch": return "Fetch";
            case "switch_mode": return "Switch mode";
            default: return "Tool";
        }
    }

    static String toolStatus(String status) {
        switch (status) {
            case "in_progress": return "Running";
            case "completed": return "Finished";
            case "failed": return "Failed";
            default: return "Waiting";
        }
    }

    static String planEntry(String status, String content) {
        switch (status) {
            case "completed": return "Done: " + content;
            case "in_progress": return "In progress: " + content;
            default: return "To do: " + content;
        }
    }

    static String toolSummary(String kind, String status, String title) { return kind + ", " + status + (title.isEmpty() ? "" : ": " + title); }

    static String turnUsage(AcpUsage.Turn turn) {
        StringBuilder out = new StringBuilder("Last turn: ");
        if (turn.input >= 0) out.append(tokens(turn.input)).append(" in");
        if (turn.output >= 0) out.append(turn.input >= 0 ? ", " : "").append(tokens(turn.output)).append(" out");
        if (turn.input < 0 && turn.output < 0) out.append(tokens(turn.total)).append(" tokens");
        if (turn.thought > 0) out.append(", ").append(tokens(turn.thought)).append(" thinking");
        if (turn.cached > 0) out.append(", ").append(tokens(turn.cached)).append(" from cache");
        return out.toString();
    }

    /** Claude's plan limit in plain words; empty if there is nothing worth saying. */
    static String quotaLine(AcpUsage.Quota quota, long nowSeconds) {
        String window = quota.type.equals("five_hour") ? "the 5-hour limit" : quota.type.startsWith("seven_day") ? "the weekly limit" : quota.type.isEmpty() ? "the plan limit" : "the " + quota.type.replace('_', ' ') + " limit";
        StringBuilder out = new StringBuilder();
        if (quota.status.equals("rejected")) out.append("Plan limit reached: ").append(window);
        else if (quota.percent >= 0) out.append(quota.percent).append("% of ").append(window).append(" used");
        else if (quota.status.equals("allowed_warning")) out.append("Close to ").append(window);
        else return "";
        if (quota.resetsAt > nowSeconds) {
            long left = quota.resetsAt - nowSeconds;
            out.append(", resets in ").append(left >= 86400 ? left / 86400 + " d" : left >= 3600 ? left / 3600 + " h " + (left % 3600) / 60 + " min" : Math.max(1, left / 60) + " min");
        }
        return out.toString();
    }

    static String outputOf(String text) { return "Output: " + text; }

    static String exitLine(int code) { return code == 0 ? "Finished, exit code 0" : "Failed, exit code " + code; }

    static String linkLabel(String name, boolean inside) { return (inside ? "Open " : "Link: ") + name; }

    static String compactionLine(String status, String error) {
        switch (status) {
            case "completed": return "The agent tidied up its memory.";
            case "failed": return "The agent could not tidy up its memory" + (error.isEmpty() ? "." : ": " + error);
            case "cancelled": return "Tidying up the agent's memory was cancelled.";
            default: return "The agent is tidying up its memory\u2026";
        }
    }

    static String noticeTitle(String severity, String title) {
        switch (severity) {
            case "error": return "Error: " + title;
            case "warning": return "Warning: " + title;
            default: return title;
        }
    }

    static String stopWithQueue(int waiting) {
        return "Stopping ends what the agent is doing now" + (waiting == 1 ? " and drops the message that is waiting. It will not be sent." : " and drops the " + waiting + " messages that are waiting. They will not be sent.");
    }

    /** Why a message that waited for its turn was never sent ({@code queue_dropped.why}). */
    static String droppedWhy(String why, String device) {
        switch (why) {
            case "cancelled": return "Not sent: you stopped the agent.";
            case "closed": return "Not sent: the session was paused.";
            case "dequeued": return "Removed before it was sent.";
            case "turn_ended": return "Not sent: the answer before it did not finish normally.";
            case "host_restarted": return "Not sent: " + spare(device) + " restarted.";
            default: return "Not sent.";
        }
    }

    /** Codex's {@code session/delete} archives the conversation instead of erasing it (docs/ACP.md section 6.6): the words must not promise erasure. */
    static boolean archives(String harnessId) { return "codex".equals(harnessId); }

    static String deleteAlso(String harnessId, String device) {
        String name = harnessId.isEmpty() ? "the agent" : harnessName(harnessId);
        return archives(harnessId) ? "Also ask " + name + " to archive its own copy of the conversation (the text stays on " + spare(device) + ")" : "Also ask " + name + " to delete its own copy of the conversation";
    }

    static String deleteExplainAll(String harnessId, String device) {
        return archives(harnessId) ? deleteExplainCopy(device) + " It cannot be undone. " + harnessName(harnessId) + " does not erase its own copy: it moves it to an archive on " + spare(device) + ", where the conversation text stays."
            : deleteExplainCopy(device) + " It cannot be undone.";
    }

    /** What became of the agent's own copy after a delete, as a fact the screens and the checks read before any words are chosen. */
    enum CopyFate { ERASED, ARCHIVED, KEPT, UNSUPPORTED, NONE }

    /** {@code copy} is the host's {@code harness_copy}; an agent that archives never reports ERASED, whatever the host calls it. */
    static CopyFate copyFate(String harnessId, String copy) {
        switch (copy) {
            case "deleted": return archives(harnessId) ? CopyFate.ARCHIVED : CopyFate.ERASED;
            case "kept": return CopyFate.KEPT;
            case "unsupported": return CopyFate.UNSUPPORTED;
            default: return CopyFate.NONE;
        }
    }

    /** What became of the agent's own copy after a delete ({@code harness_copy} of the host's answer). */
    static String deleteResult(String harnessId, String copy, String reason, boolean keepAsked, String device) {
        switch (copyFate(harnessId, copy)) {
            case ARCHIVED: return "Deleted from " + spare(device) + ". " + harnessName(harnessId) + " took its own copy out of its list, but archived it: the conversation text stays on " + spare(device) + ".";
            case ERASED: return "Deleted. The agent's own copy of the conversation is gone too.";
            case KEPT: return keepAsked ? "Deleted from " + spare(device) + ". The agent's own copy was kept, as you chose." : "Deleted from " + spare(device) + ". The agent's own copy was kept" + (reason.isEmpty() ? "." : ": " + reason + ".");
            case UNSUPPORTED: return "Deleted from " + spare(device) + ". This agent cannot delete its own copy, so it keeps the conversation.";
            default: return "Deleted.";
        }
    }

    static String showAllLines(int lines) { return "Show all " + lines + " lines"; }

    static String contentNotShown(String type) { return "Content of type " + type + " is not shown here."; }

    static String diffSummary(String path, int added, int removed) { return "Change to " + path + ": " + plural(added, "line") + " added, " + removed + " removed"; }

    static String diffCounts(int added, int removed) { return added + " added, " + removed + " removed"; }

    static String diffMore(int lines) { return "\u2026 " + lines + " more lines"; }

    static String diffGap(String lines) { return lines + " unchanged lines"; }

    static String diffLine(char kind, String text) { return (kind == AcpDiff.ADDED ? "Added: " : kind == AcpDiff.REMOVED ? "Removed: " : "") + text; }

    // --- the cards that need you ----------------------------------------------------------------------------------------------------------------
    static final String PERMISSION_TITLE = "Needs your answer";
    static final String PERMISSION_NO_CHOICES = "The agent sent no choices to pick from. Stop it and ask again.";
    static final String QUESTION_TITLE = "Question for you";
    static final String QUESTION_UNSUPPORTED = "This question needs a form this app can't show. Answer it somewhere else, for example in the agent's own app, or decline it here.";
    static final String DECLINE = "Decline";
    static final String DECLINE_HINT = "Declining tells the agent you chose not to answer.";
    static final String SEND_ANSWER = "Send answer";
    static final String OPTIONAL = "(optional)";
    static final String YES = "Yes";
    static final String LINK_OPEN = "Open link";
    static final String LINK_HINT = "The link opens in your browser. The agent is only told that you opened it, nothing else.";
    static final String LINK_UNSUPPORTED = "This question comes with a link this app will not open. Answer it somewhere else, for example in the agent's own app, or decline it here.";
    static final String LINK_ALTERED = "This link was changed on its way to your phone, so it cannot be opened. Answer somewhere else, for example in the agent's own app, or decline it here.";
    static final String LINK_PUNYCODE = "This address is written with special characters that can look like other letters. Check it carefully before you open it.";
    static final String LINK_NO_BROWSER = "No app on this phone could open the link. The question is still waiting.";

    /** The button of a choice, one set of words for every agent (R6-34); an option the app does not know keeps the agent's own name. */
    static String permissionLabel(AcpPermission.Kind kind, boolean forSession, String agentsName) {
        switch (kind) {
            case ALLOW_ONCE: return "Allow this once";
            case REJECT_ONCE: return "Don't allow";
            case ALLOW_ALWAYS: return forSession ? "Allow until the task ends" : "Always allow this";
            case REJECT_ALWAYS: return "Never allow this";
            default: return agentsName;
        }
    }

    /** One plain line under a choice that lasts longer than this one action. */
    static String optionHint(AcpPermission.Option option) {
        switch (option.kind) {
            case ALLOW_ALWAYS: return option.forSession() ? "It will not ask again for this kind of action until this task ends." : "It will not ask again for this kind of action.";
            case REJECT_ALWAYS: return "It will refuse this kind of action from now on, without asking.";
            default: return "";
        }
    }

    static String optionDescription(AcpPermission.Option option) {
        String hint = optionHint(option);
        String label = option.label();
        String said = label.equals(option.name) ? label : label + " (" + option.name + ")";
        return hint.isEmpty() ? said : said + ". " + hint;
    }

    /**
     * What the card says first, in a sentence a person reads in one go (R6-33): the kind of action, and for a program the few words of what it is for
     * ("Run a program to read a PDF"). {@code place} is the short name of the file it touches, or empty.
     */
    static String permissionSentence(String kind, boolean runs, java.util.List<String> why, String place) {
        String at = place.isEmpty() ? "" : " " + place;
        if (runs) return "Run a program" + (why.isEmpty() ? "" : " to " + (why.size() == 1 ? why.get(0) : why.size() == 2 ? why.get(0) + " and " + why.get(1)
            : why.get(0) + ", " + why.get(1) + " and " + why.get(2)));
        switch (kind) {
            case "read": return place.isEmpty() ? "Read a file" : "Read" + at;
            case "edit": return place.isEmpty() ? "Change a file" : "Change" + at;
            case "delete": return place.isEmpty() ? "Delete a file" : "Delete" + at;
            case "move": return place.isEmpty() ? "Move or rename a file" : "Move or rename" + at;
            case "search": return "Search through your files";
            case "fetch": return "Open a page on the internet";
            case "switch_mode": return "Change how the agent works";
            case "think": return "Think about the task";
            default: return "Do something on this device";
        }
    }
    /** Over the exact command the card still shows underneath, in small type: what to read if you want to check. */
    static final String PERMISSION_EXACT = "The exact command";
    static final String PERMISSION_EXACT_MORE = "Show all";
    static final String PERMISSION_EXACT_LESS = "Show less";

    static String invalidField(String field, String rule) {
        switch (rule) {
            case AcpElicit.REQUIRED: return "\u201c" + field + "\u201d needs an answer.";
            case AcpElicit.NOT_A_NUMBER: return "\u201c" + field + "\u201d must be a number.";
            case AcpElicit.NOT_A_WHOLE_NUMBER: return "\u201c" + field + "\u201d must be a whole number.";
            case AcpElicit.TOO_SMALL: return "\u201c" + field + "\u201d is too small.";
            case AcpElicit.TOO_BIG: return "\u201c" + field + "\u201d is too big.";
            case AcpElicit.TOO_SHORT: return "\u201c" + field + "\u201d is too short.";
            case AcpElicit.TOO_FEW: return "Pick more choices for \u201c" + field + "\u201d.";
            case AcpElicit.TOO_MANY: return "Pick fewer choices for \u201c" + field + "\u201d.";
            case AcpElicit.TOO_LONG: return "\u201c" + field + "\u201d is too long.";
            default: return "Pick one of the choices for \u201c" + field + "\u201d.";
        }
    }

    /**
     * What happened to a request that is over, in a few words and without what it was about: "Allowed once", "Denied", "Cancelled". The conversation shows only this
     * line (folded); the subject, often a long shell command, is one tap away (owner, 27 November 2026). {@code chosen} is the permission option the user tapped, or
     * null; "answered elsewhere" is its own case (the host took another phone's answer first).
     */
    static String requestHead(boolean permission, String resolution, boolean mine, String outcome, AcpPermission.Option chosen) {
        switch (resolution) {
            case "expired": return "Nobody answered in time, so it was cancelled";
            case "lost": return "The agent quit before it was answered";
            case "gone": return "Answered elsewhere";
            default:
                if ("cancelled".equals(outcome) || "cancel".equals(outcome)) return "Cancelled";
                if (!mine) return "Answered on another phone";
                if (permission && chosen != null) return permissionDone(chosen);
                if (permission && !outcome.isEmpty()) return "You chose \u201c" + outcome + "\u201d";
                if (!permission && "decline".equals(outcome)) return "You declined";
                return "You answered";
        }
    }

    /** The user's own choice on a permission, in the past tense: the folded line's words. */
    static String permissionDone(AcpPermission.Option option) {
        switch (option.kind) {
            case ALLOW_ONCE: return "Allowed once";
            case ALLOW_ALWAYS: return option.forSession() ? "Allowed until the task ends" : "Always allowed";
            case REJECT_ONCE: return "Denied";
            case REJECT_ALWAYS: return "Never allowed";
            default: return "You chose \u201c" + option.name + "\u201d";
        }
    }

    /** What a request was about: the command or the question; the words for a request that did not say. */
    static String requestSubject(boolean permission, String what) { return what.isEmpty() ? (permission ? "a permission" : "a question") : what; }

    /** The whole record as one line: the head, then what it was about. Used for a short question, and as the spoken form of a folded one. */
    static String requestRecord(boolean permission, String resolution, boolean mine, String what, String outcome, AcpPermission.Option chosen) {
        return requestHead(permission, resolution, mine, outcome, chosen) + ": " + requestSubject(permission, what);
    }

    /** A question whose text is longer than this (or has more than one line) is folded like a command. */
    static final int RECORD_SHORT = 80;

    // --- usage in Options ---------------------------------------------------------------------------------------------------------------------
    static final String USAGE_ROW = "Usage";

    // --- ultra-calm conversation, Superpowers bottom sheet & styled model sheet (D94) ---
    static final String SUPERPOWERS = "\u2726 Superpowers";
    static final String SUPERPOWERS_DESCRIPTION = "Superpowers: model, thinking level, permissions, files and task actions";
    static final String SUPERPOWERS_CLOSE = "Close Superpowers";
    static final String SECTION_BRAIN = "Brain";
    static final String SECTION_SUPERPOWERS = "Superpowers & safety";
    static final String SECTION_OPERATIONS = "Task actions";
    static final String CHANGE = "Change";
    static final String MODEL_CHANGE_DESCRIPTION = "Change model";
    static final String MODEL_SHEET_SUBTITLE = "Tap a model to choose";
    static final String MODEL_SHEET_RESTING_SUBTITLE = "Applies on your next message";
    static final String MODEL_APPLY = "Apply to this task";
    static final String MODEL_SAVE_RESTING = "Save for next message";

    static String modelSheetTitle(String harness) { return (harness == null || harness.isEmpty()) ? MODEL : harness + " \u00b7 " + MODEL; }

    static String modelDefaultToggle(String modelName, String harness) {
        String name = (modelName == null || modelName.isEmpty()) ? "this model" : modelName;
        return "Use " + name + " as default for new " + (harness == null || harness.isEmpty() ? "tasks" : harness + " tasks");
    }

    static String headerSubtitle(String harness, String model, boolean linux) {
        String base = (harness == null || harness.isEmpty()) ? "" : linux ? subtitle(harness, true) : harness;
        if (model == null || model.isEmpty()) return base;
        return base.isEmpty() ? model : base + " \u00b7 " + model;
    }

    static String restingBanner(String harness, String model, String effort) {
        String who = (harness == null || harness.isEmpty()) ? "the agent" : harness;
        if (model == null || model.isEmpty()) return "Resting \u00b7 Next message wakes " + who + " up";
        return "Resting \u00b7 Next message wakes " + who + " on " + model + (effort == null || effort.isEmpty() ? "" : " (" + effort + ")");
    }

    static String restingHint(String model) { return (model == null || model.isEmpty()) ? COMPOSER_HINT : "Reply to wake with " + model + "\u2026"; }

    static final String ATTACH_PLUS = "+";
    static final String ATTACH_CLOSE = "\u00d7";
    static final String ATTACH_MORE = "Add photo, file, or command";
    static final String ATTACH_FROM_SESSION = "From session";
    static final String TILE_BROWSER = "Live Browser";
    static final String TILE_BROWSER_OPEN = "Open \u00b7 tap to hide";
    static final String TILE_BROWSER_ACTIVE = "Page open \u00b7 tap to view";
    static final String TILE_BROWSER_IDLE = "Tap to watch";
    static final String TILE_PERMISSIONS = "Permissions";
    static final String TILE_CLAUDE_APP = "Claude app";
    static final String TILE_COMMANDS = "Extra commands";
    static final String OP_FILES = "Files";
    static final String OP_BRANCH = "Branch";
    static final String OP_FREE_UP = "Free up";
    static final String OP_REPORT = "Report";
    static final String OP_DELETE = "Delete";

    // --- files --------------------------------------------------------------------------------------------------------------------------------
    static final String FILES_TITLE = "Files from this session";
    static String filesLoading(String device) { return "Loading the files from " + spare(device) + "\u2026"; }
    static final String FILES_NONE = "The agent has not made any files yet.";
    static String filesFailed(String device) { return "Could not get the files from " + spare(device) + "."; }
    static final String FILES_TOO_LARGE = "The files are too large to open here (over 32 MB).";
    static final String FILES_DAMAGED = "The files came back damaged.";
    static final String FILES_INCOMPLETE = "This list may be incomplete: the connection ended early.";
    static final String FILES_TOO_MANY = "Only the first files are listed.";
    static final String FILE_NOT_TEXT = "This file is not text, so it is not shown here.";
    static final String BACK_TO_FILES = "Back to the files";
    static final String COPY_FILE = "Copy text";

    static String size(long bytes) {
        if (bytes < 1024) return bytes + " bytes";
        if (bytes < 1024 * 1024) return String.format(Locale.ROOT, "%.1f KB", bytes / 1024.0);
        return String.format(Locale.ROOT, "%.1f MB", bytes / 1048576.0);
    }

    static String fileDescription(String name, long bytes) { return name + ", " + size(bytes); }

    static String fileCut(long bytes) { return "Showing the first 256 KB of " + size(bytes) + "."; }

    // --- "How I like to work": the preferences' words are in PreferencesWording (issue #125); these two are the conversation screens' own ---------
    static final String PAD_SENT_TITLE = "Your preferences for this task";
    static final String PAD_FILE_HELP = "This file is what your agent read about how you like to work.";

    // --- opening, saving and sharing what the agent made (AcpOpen, AcpImageActivity; docs/ACP_CLIENT.md "Opening what the agent made") ------------
    static final String OPEN_SAVE = "Save to phone";
    static final String OPEN_SAVE_AS = "Save as\u2026";
    static final String OPEN_SHARE = "Share";
    static final String OPEN_CLOSE = "Close";
    static final String OPEN_CANCEL = "Cancel";
    static final String OPEN_DOWNLOAD = "Download";
    static final String OPEN_COPY = "Copy text";
    static final String OPEN_PREVIOUS = "Previous picture";
    static final String OPEN_NEXT = "Next picture";
    /** What the "may hold a password or key" question is about; {@link #openSecretQuestion} and {@link #openSecretYes} say it in words. */
    static final int SECRET_SAVE = 0, SECRET_SHARE = 1, SECRET_OPEN = 2;
    static String openSecretQuestion(int what) {
        return "This file may hold a password or key. " + (what == SECRET_SAVE ? "Save" : what == SECRET_SHARE ? "Share" : "Open") + " anyway?";
    }
    static String openSecretYes(int what) { return what == SECRET_SAVE ? "Save anyway" : what == SECRET_SHARE ? "Share anyway" : "Open anyway"; }
    static String openBig(String name, long bytes) { return name + " is " + size(bytes) + ". Download it to this phone?"; }
    static String openBigUnknown(String name) { return "Could not tell how big " + name + " is. It may be large. Download it to this phone?"; }
    static String openFetching(String name, String device) { return "Getting " + name + " from " + spare(device) + "\u2026"; }
    static String openProgress(long done, long total) { return total > 0 ? size(done) + " of " + size(total) : size(done); }
    static final String OPEN_GONE = "That file is no longer in the folder.";
    static final String OPEN_TOO_LARGE = "That file is too large to bring to this phone.";
    static String openBusy(String device) { return capSpare(device) + " is busy sending other files. Try again in a moment."; }
    static String openFailed(String device) { return "Could not get the file from " + spare(device) + "."; }
    static String openOldCopy(String device) { return "Could not reach " + spare(device) + ". This is the copy this phone already had."; }
    static final String OPEN_PROGRAM = "This kind of file is never opened from here. You can save it or share it.";
    static final String OPEN_NO_APP = "No app on this phone opens this kind of file. Save it, or send it to someone who can.";
    static final String OPEN_NOT_PICTURE = "This file is not a picture this phone can show. You can save it or share it.";
    static final String OPEN_NOT_PDF = "This file is not a PDF this phone can show. You can open it with another app, save it or share it.";
    static final String OPEN_NOT_TEXT = "This file is not text, so it is not shown here. You can save it or share it.";
    static final String OPEN_PDF_FAILED = "This PDF could not be shown here. You can open it with another app, save it or share it.";
    static final String OPEN_OPEN_WITH = "Open with another app";
    /** The folder under Pictures and Downloads that Save writes to: the app's public name (D99). */
    static final String SAVE_FOLDER = "Sminarium";
    static final String OPEN_SAVED_PICTURES = "Saved in Pictures \u203a Sminarium.";
    static final String OPEN_SAVED_DOWNLOADS = "Saved in Downloads \u203a Sminarium.";
    static final String OPEN_SAVED_HERE = "Saved.";
    static final String OPEN_SAVE_FAILED = "Could not save the file.";
    static final String OPEN_NO_SAVE_AS = "This phone has no screen to choose a place.";
    static final String OPEN_TEXT_CUT = "This file is large: only the first 256 KB are shown.";
    static final String OPEN_PAGE_TEXT_CUT = "This page has a lot of text: only the first 100,000 characters are shown.";
    static final String OPEN_BROWSER = "Open in this phone's browser";
    static final String OPEN_BROWSER_QUESTION = "The agent wrote this page. It will run on this phone, like any web page, and it can load things from the internet. Open it?";
    static final String OPEN_BROWSER_YES = "Open the page";
    // --- an HTML page: a picture made on the device first, then its text, last the phone's own browser (docs/ACP_CLIENT.md "HTML pages") ---
    static String pageDrawing(String device) { return "Drawing the page on " + spare(device) + "\u2026"; }
    static final String OPEN_PAGE_TEXT = "Page text";
    static final String OPEN_PAGE_NO_TEXT = "This page shows no text of its own. Here is the file as text.";
    // --- an SVG picture: drawn on the device like a page, shown as a picture; Save and Share ask for the PNG or the original file ---
    static String svgDrawing(String device) { return "Drawing the picture on " + spare(device) + "\u2026"; }
    static final String OPEN_SVG_WHICH = "Which one?";
    static final String OPEN_SVG_PICTURE = "The picture (PNG)";
    static final String OPEN_SVG_FILE = "The original file (SVG)";
    /** The note shown when the device could not draw an SVG: the file then goes to the phone's own apps. */
    static String svgFallback(AcpHtml.Why why, String device) {
        return why == AcpHtml.Why.OLDER ? capSpare(device) + " cannot draw SVG pictures." : capSpare(device) + " could not draw this picture.";
    }
    static String pagePicture(String name) { return "Picture of the page " + name; }
    /** The note above the text a page falls back to when the device could not draw it. */
    static String pageFallback(AcpHtml.Why why, String device) {
        switch (why) {
            case OLDER: return capSpare(device) + " cannot draw pages. Here is the page as text.";
            case UNAVAILABLE: return capSpare(device) + " has no browser to draw pages with. Here is the page as text.";
            case BUSY: return capSpare(device) + " is busy drawing another page. Here is the page as text. Try the picture again in a moment.";
            case SLOW: return "The page took too long to draw on " + spare(device) + ". Here is the page as text.";
            case TOO_BIG: return "This page is too large to draw. Here is the page as text.";
            default: return capSpare(device) + " could not draw this page. Here is the page as text.";
        }
    }
    static String openPage(int number, int count) { return "Page " + number + " of " + count; }
    static String openPicture(int number, int count) { return "Picture " + number + " of " + count; }
    static String openPictureSize(long bytes, String device) { return "A picture of " + size(bytes) + " is on " + spare(device) + ". It is too large to show here."; }
    static String imageLoading(String device) { return "Getting the picture from " + spare(device) + "\u2026"; }
    static String imageLoadFailed(String device) { return "Could not get the picture from " + spare(device) + "."; }

    // --- the agent's browser page: the live view and the user's turn at it (docs/BROWSER.md "Live view and taking the page over", 7 December 2026) ---
    // "Take over" (the session's, TAKE_OVER) moves a task between phones and keeps its own words; "Use the page" is only about the page.
    static final String BROWSER_WATCH = "Watch";
    static final String BROWSER_CARD_SUBTITLE = "Watch live or take control of the page";
    static final String BROWSER_EMPTY_HINT = "When the agent opens a web page, it will appear here live.";
    static final String BROWSER_PASSWORD_BANNER = "Password and login fields are blocked for now. Personal logins are coming later.";
    static final String BROWSER_SHOW = "Show the page the agent has open";
    static final String BROWSER_HIDE = "Hide the page the agent has open";
    static final String BROWSER_PICTURE = "Picture of the page the agent has open";
    static final String BROWSER_LOADING = "Getting the picture of the page\u2026";
    static final String BROWSER_WAITING = "The agent hasn't opened a page.";
    static final String BROWSER_AGENT = "The agent is using the page";
    static final String BROWSER_OPEN = "The page is open";
    static final String BROWSER_MINE = "You have the page. The agent waits.";
    static String browserOther(String name) { return (name == null || name.isEmpty() ? "Someone" : name) + " has the page"; }
    static final String BROWSER_TAKE = "Use the page";
    static final String BROWSER_GIVE = "Give it back";
    static final String BROWSER_TAKING = "Waiting for the agent to finish its step\u2026";
    static final String BROWSER_HINT_TAP = "Use the page to tap on it";
    static final String BROWSER_TYPE_HINT = "Type into the page";
    static final String BROWSER_TYPE_DESCRIPTION = "Type into the page. Done puts the text in. Enter puts it in and presses Enter on the page.";
    static final String BROWSER_PASSWORD_BLOCKED = "You can't type into password fields here.";
    static final String BROWSER_KEY_BACKSPACE = "Backspace";
    static final String BROWSER_KEY_BACKSPACE_DESCRIPTION = "Press Backspace on the page";
    static final String BROWSER_KEY_ENTER = "Enter";
    static final String BROWSER_KEY_ENTER_DESCRIPTION = "Put the text in and press Enter on the page";
    static final String BROWSER_KEY_BACK = "Back";
    static final String BROWSER_KEY_BACK_DESCRIPTION = "Go back to the page before";
    static final String BROWSER_KEY_RELOAD = "Reload";
    static final String BROWSER_KEY_RELOAD_DESCRIPTION = "Load the page again";
    static final String BROWSER_LOST = "The page went back to the agent.";
    static final String BROWSER_FAILED = "Cannot get the page just now. Trying again.";
    static final String BROWSER_NOT_CONTROLLER = "A different phone is in charge of this task. Use \u201cTake over\u201d above first.";
    static final String BROWSER_BUSY_AGENT = "The agent is still using the page. Try again in a moment.";
    static final String BROWSER_TAKE_FAILED = "Could not take the page. Try again.";
    static final String BROWSER_INPUT_FAILED = "The page did not get that. Try again.";
    static final String BROWSER_STALE = "The page changed. Look at the new picture and try again.";
    static final String BROWSER_RELEASE_FAILED = "Could not tell the agent. It gets the page back by itself within half a minute.";
}
