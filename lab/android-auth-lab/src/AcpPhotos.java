package com.vokativ.phoneagent.authlab;

import java.util.Map;

/**
 * Whether the agent can take a photo, from what it said itself (issue #125, R4-12). The owner The Add photo button used to vanish for an agent whose ACP {@code promptCapabilities.image} is not true, so he could not tell why. Now the
 * button stays and says so; it follows the agent's own capability and never an agent's name, so an agent that gains image support (another Antigravity
 * release, another agent) gets a working button with no change here.
 *
 * <p>{@link State#UNKNOWN}: the agent has not told its capabilities yet (it is still starting, or the session is resting); nothing is claimed.
 * Pure Java, no Android classes: checked on the workstation (AcpClientCoreCheck).
 */
final class AcpPhotos {
    enum State { YES, NO, UNKNOWN }

    private AcpPhotos() { }

    /** The agent's photo capability in a session snapshot ({@code acp.agent_capabilities.promptCapabilities.image}). */
    static State of(Map<String, Object> snapshot) {
        Map<String, Object> capabilities = AcpValues.map(AcpValues.map(snapshot, "acp"), "agent_capabilities");
        if (capabilities.isEmpty()) return State.UNKNOWN;
        return AcpValues.bool(AcpValues.map(capabilities, "promptCapabilities"), "image", false) ? State.YES : State.NO;
    }
}
