package com.vokativ.phoneagent.authlab;

import java.util.List;
import java.util.Map;

/**
 * New task's rule for when there is nothing to pick (issue #118; the owner, 11 November 2026). Plain Java over the host's harness entries, so the workstation checks it.
 */
final class AcpPick {
    private AcpPick() { }

    /**
     * The agent to open without a list, or null: the one asked for by name if the device offers it; else the only agent listed (signed in, or
     * "Not sure yet"). An unsure agent counts: Antigravity has no status command, so it stays unsure after a sign-in that worked (LoginFlows), and
     * jumping past it to the one confirmed agent would leave its user no way to start it.
     */
    static String direct(List<Map<String, Object>> options, String asked) {
        if (asked != null) for (Map<String, Object> harness : options) if (asked.equals(AcpValues.str(harness, "name"))) return asked;
        return options.size() == 1 ? AcpValues.str(options.get(0), "name") : null;
    }
}
