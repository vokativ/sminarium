package com.vokativ.phoneagent.authlab;

/**
 * The words of "How I like to work", the phone's preferences list (Preferences, PreferencesViews). Moved out of AcpWording on 12 November 2026
 * (issue #125, R4-15, R4-19, R4-20), when the owner asked for the screen to be grouped, shorter and easier to find again; the conversation screens
 * keep their two own lines (AcpWording.PAD_SENT_TITLE, PAD_FILE_HELP).
 */
final class PreferencesWording {
    private PreferencesWording() { }

    /**
     * The recommended list, every line on (the owner's wishes of 7 November 2026; rule 2 is his phrasing with "epr" fixed). Rule 6 no longer
     * says "Never edit AGENTS.md or my overall rules": the owner, 12 November 2026 (R4-20).
     */
    static final String[] PAD_DEFAULTS = {
        "If you need to ask me clarification questions, ask them first, all together, before you do any work.",
        "When you use a web browser for me, be polite to websites with keeping user wishes as priority: no rapid repeated requests, take your time per page and per action (so it mimics human behaviour).",
        "Before you change or delete my files, tell me what you are about to do, in plain English. Explain any technical word you use, and avoid technical jargon as much as you can.",
        "Keep your answers short. Put the result first, then the details.",
        "If you want to take notes on things that went wrong or might be temporary, keep them in a scratch file in the task folder, for example `notes-scratch.md`.",
        "Do not create extra test suites or scaffolding unless I ask.",
        "Never put passwords, keys or private details into files or web forms unless I ask you to.",
        "If you are not sure, say so. Do not guess and present it as fact."
    };

    /** The groups the list is shown in (R4-19, the owner). */
    static final String GROUP_ASKING = "Questions and answers";
    static final String GROUP_WORKING = "Working on your files";
    static final String GROUP_BROWSING = "Browsing the web";
    static final String GROUP_PRIVATE = "Private details";
    static final String GROUP_OWN = "Written or changed by you";
    /** The order the groups are shown in. */
    static final String[] GROUPS = {GROUP_ASKING, GROUP_WORKING, GROUP_BROWSING, GROUP_PRIVATE, GROUP_OWN};
    /** The group of each recommended line, in PAD_DEFAULTS order. A line the user wrote or changed is in GROUP_OWN. */
    static final String[] PAD_DEFAULT_GROUPS = {GROUP_ASKING, GROUP_BROWSING, GROUP_WORKING, GROUP_ASKING, GROUP_WORKING, GROUP_WORKING, GROUP_PRIVATE, GROUP_ASKING};

    static final String PAD_TITLE = "How I like to work";
    static final String PAD_SUBTITLE = "**Your agent reads these before every new task.**\nTap a line to read it all or change it.";
    static final String PAD_SCOPE = "Tasks already running keep the list they started with.";
    /** The short help under the list (R4-15: "a massive disclaimer at the end, which just adds more text"); the rest is one tap away. */
    static final String PAD_HELP = "Your agent tries to follow these, but may miss one.\n**Never write a password here:** the list is sent to the company behind your agent.";
    static final String PAD_HELP_MORE_BUTTON = "More about preferences";
    static final String PAD_HELP_MORE = "Preferences do not change what your agent is allowed to do, and some agents or modes do not ask before acting. "
        + "A branch of a task starts with an empty folder, so it does not have the file. "
        + "The text is written unchanged into the task's folder and kept in its saved files.";
    /** Where to find the list again after the home card is gone (R4-20: "what if I want to change them in the future? Where do I do that?"). */
    static final String PAD_WHERE = "To change these later: the Preferences row under Set up on home, or \u201cEdit\u201d under the message box of New task.";
    static final String PAD_ADD = "Add a preference";
    static final String PAD_ADD_HINT = "One wish, in your own words";
    static final String PAD_RESTART = "Start again from the recommended list";
    static final String PAD_RESTART_ASK = "Replace your list with the recommended list? Lines you wrote or changed will be lost.";
    static final String PAD_SAVE = "Save";
    static final String PAD_REMOVE = "Remove";
    static final String PAD_CLOSE = "Close";
    static final String PAD_SWITCH = "Use this preference";
    static final String PAD_EDIT_DESCRIPTION = "Edit this preference";
    static final String PAD_EMPTY = "Write a few words first.";
    static final String PAD_TOO_LONG = "This one is too long (200 characters at most).";
    static final String PAD_TOO_MANY = "That is the most: 12 preferences.";
    static final String PAD_TOO_BIG = "The whole list is too long (4 KB at most).";
    static final String PAD_CANNOT_SAVE = "Could not save the list on this phone.";
    static final String PAD_SECRET_ASK = "This looks like a password or a key. It would be sent to your agent's company and kept in the task's files, as you typed it. Save it anyway?";
    static final String PAD_SAVE_ANYWAY = "Save anyway";
    static final String PAD_LINE_ON = "Your preferences are on";
    static final String PAD_LINE_OFF = "Your preferences are off";
    static final String PAD_EDIT = "Edit";
    /** The one line under the Preferences row while its offer is due (R4-18): the offer open shows it with its body and buttons, another open offer shows a dot and this. */
    static final String PAD_CARD_TITLE = "Review your preferences";
    static final String PAD_CARD_BODY = "**Your first task is done.**\nYour agent reads a short list of wishes before every new task.\nReview or edit them.";
    static final String PAD_REVIEW = "Review";
    static final String PAD_NOT_NOW = "Not now";
    static final String PAD_SENT_NONE = "No preferences were sent with this task.";
    static final String PAD_SENT_HELP = "This is the list as it was when the task started. Your agent may have changed or deleted its copy of the file in the task's folder.";

    static String padLine(boolean on) { return (on ? PAD_LINE_ON : PAD_LINE_OFF) + " \u00b7 " + PAD_EDIT; }

    static String padCounter(int rules, int bytes) { return rules + " of " + Preferences.MAX_RULES + " preferences, " + bytes + " of " + Preferences.MAX_BYTES + " bytes"; }

    static String padProblem(Preferences.Problem problem) {
        switch (problem) {
            case EMPTY: return PAD_EMPTY;
            case TOO_LONG: return PAD_TOO_LONG;
            case TOO_MANY: return PAD_TOO_MANY;
            case TOO_BIG: return PAD_TOO_BIG;
            default: return PAD_CANNOT_SAVE;
        }
    }
}
