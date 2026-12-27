package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;

/**
 * Loads the shared redaction rules (lab/shared/acp_redaction_rules.json) from the plain file the runners name in ACP_REDACTION_RULES, as the app
 * loads its APK asset (JobSessions). The workstation checks call load() first: AcpFrames cleans nothing without rules. Not shipped.
 */
final class AcpRulesFile {
    private AcpRulesFile() { }

    static void load() throws IOException {
        String path = System.getenv("ACP_REDACTION_RULES");
        if (path == null || path.isEmpty()) throw new IllegalStateException("ACP_REDACTION_RULES names no rules file (the runners set it: tests/acp_testlib.py)");
        AcpFrames.useRulesFile(new File(path));
    }
}
