package com.vokativ.phoneagent.authlab;

import java.io.File;

/**
 * The accounts cache of LoginFlows without a server (tests/test_logins.py): opens FILE, applies each `job:<harness>` argument
 * as LoginFlows.jobSucceeded (what JobSessions calls when a job ends exited, exit 0, not timed out) and prints the accounts
 * the way GET /v1/accounts gives them, as one line of JSON.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AccountsProbe FILE [job:HARNESS | missing:HARNESS ...]
 *
 * The launcher starts nothing; missing:HARNESS makes it say that agent was not downloaded, and the last line is then what a sign-in to it is answered. Java 17.
 */
public final class AccountsProbe {
    public static void main(String[] args) {
        final java.util.Set<String> missing = new java.util.LinkedHashSet<>();
        LoginFlows flows = new LoginFlows(new LoginFlows.Launcher() {
            @Override public LoginFlows.Session launch(String harness, String provider, String action, int seconds) { throw new IllegalStateException("nothing is started here"); }
            @Override public int tasks(String harness) { return 0; }
            @Override public boolean stopTasks(String harness) { return true; }
            @Override public String missing(String harness) { return missing.contains(harness) ? harness + " is not here" : null; }
        }, Wire.LOGIN_SECONDS, new File(args[0]));
        for (int i = 1; i < args.length; i++) {
            if (args[i].startsWith("missing:")) { missing.add(args[i].substring(8)); continue; }
            if (!args[i].startsWith("job:")) throw new IllegalArgumentException(args[i]);
            String[] parts = args[i].substring(4).split(":", 2);
            flows.jobSucceeded(parts[0], parts.length > 1 && !parts[1].isEmpty() ? parts[1] : null);
        }
        System.out.println(Json.write(flows.accounts()));
        for (String harness : missing) System.out.println(Json.write(flows.start(java.util.Collections.singletonMap("harness", harness), new int[] {400})));
    }
}
