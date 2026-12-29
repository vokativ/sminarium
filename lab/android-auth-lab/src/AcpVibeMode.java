package com.vokativ.phoneagent.authlab;

import java.util.List;

/**
 * Whether Mistral Vibe asks before it acts (owner, 20 November 2026, #140 R6-32 to R6-34; 21 November 2026: option C, the middle mode, "Give wide permission to Mistral"). Vibe is the only agent
 * this applies to: on the owner's first run it alone asked, for benign reads of a PDF, and the spare device is a sandbox. A new Vibe task starts in
 * {@link #WIDE}, our own Vibe profile that runs tools without asking but keeps Vibe's task-folder check (HarnessLaunch.vibeQuietAgent); the conversation
 * shows which of the two is in force and switches with one tap, and the last choice is remembered per paired device ({@link AcpVibePrefs}). Vibe's own
 * {@code auto-approve} is never offered (it drops the folder check and the sensitive-file asks); a task already in it shows as wide permission and switches to
 * asking. Nothing here answers a request for the user: a mode is only ever changed by a tap. Pure Java: checked on the workstation (AcpClientCoreCheck).
 */
final class AcpVibeMode {
    private AcpVibeMode() { }

    /** The host's harness id. */
    static final String HARNESS = "vibe";
    /** Vibe's own mode ids (docs/ACP.md 13.1, `session/new` of vibe-acp): ask before every tool call, and approve every tool call (never offered by the phone). */
    static final String ASK = "ask", AUTO = "auto-approve";
    /** Our own Vibe profile overriding the built-in accept-edits approval policy (HarnessLaunch.VIBE_QUIET_MODE): wide permission, but a path outside the task folder is refused. */
    static final String WIDE = "accept-edits";

    static boolean applies(String harness) { return HARNESS.equals(harness); }

    /** A mode the phone never offers for this agent: Vibe's own auto-approve (owner, 21 November 2026: option C, D71), in every picker. */
    static boolean hidden(String harness, String modeId) { return applies(harness) && AUTO.equals(modeId); }

    /** True when the mode lets the agent act with no question at all (includes legacy "sandboxed" from pre-3.2.9 sessions). */
    static boolean isWide(String modeId, List<AcpModes.Choice> modes) {
        if (AUTO.equals(modeId) || WIDE.equals(modeId) || "sandboxed".equals(modeId)) return true;
        for (AcpModes.Choice mode : modes) if (mode.value.equals(modeId)) return AcpModes.risk(mode.value, mode.name, mode.description) == AcpModes.Risk.FULL_AUTO;
        return false;
    }

    /** The mode to switch to from {@code modeId}: asking from wide permission, wide permission from anything that asks; null when the agent lists no such mode. */
    static String other(String modeId, List<AcpModes.Choice> modes) {
        String wanted = isWide(modeId, modes) ? ASK : WIDE;
        for (AcpModes.Choice mode : modes) if (mode.value.equals(wanted)) return wanted;
        return modes.isEmpty() ? wanted : null;
    }
}
