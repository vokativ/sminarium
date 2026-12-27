package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * Everything the spare device's dashboard draws, read once: what {@link HostRead} reads from the app (or HostScenes makes up for a lab screenshot).
 * Plain data, no Android; {@link HostStatus} decides the verdict from {@link #facts}.
 */
final class HostSnapshot {
    /** One agent's row in the Sign-ins list. {@code checked}: when the device read the answer, seconds since 1970, or null. */
    static final class SignInRow {
        final String harness, name;
        final HostStatus.SignIn state;
        final Double checked;

        SignInRow(String harness, String name, HostStatus.SignIn state, Double checked) {
            this.harness = harness; this.name = name; this.state = state; this.checked = checked;
        }
    }

    String device = "";
    final HostStatus.Facts facts = new HostStatus.Facts();
    /** The agent that is working now (its name) and when it started; null and 0 when idle or unknown. */
    String workingAgent;
    long workingSince;
    List<PairingStore.Phone> phones = Collections.emptyList();
    boolean phonesReadable = true;
    boolean signInsReadable = true;
    List<SignInRow> signIns = Collections.emptyList();
    HostTasks.Band band = new HostTasks.Band(null, null, null, null, null, null, false);
    int maxTasks;
    long freeMemKb = -1;
    boolean linuxSupported, linuxEnrolled;
    boolean lockSecure, standbyKnown, autostartSuspected;
    /** The last phone was unpaired on this screen: the line about what unpairing does stays until a phone pairs again. */
    boolean unpairedLast;
    long now;

    /** The sign-in rows for the six agents from the accounts cache's text (the job server's accounts.json); null text: no cache yet (nothing was ever checked). */
    static List<SignInRow> signInRows(String cacheText) {
        List<SignInRow> rows = new ArrayList<>();
        Map<String, Map<?, ?>> byHarness = new java.util.HashMap<>();
        boolean readable = true;
        if (cacheText != null) {
            try {
                Object parsed = Json.parse(cacheText);
                Object list = parsed instanceof Map ? ((Map<?, ?>) parsed).get("accounts") : null;
                if (!(list instanceof List)) readable = false;
                else for (Object item : (List<?>) list) {
                    if (item instanceof Map && ((Map<?, ?>) item).get("harness") instanceof String) byHarness.put((String) ((Map<?, ?>) item).get("harness"), (Map<?, ?>) item);
                }
            } catch (IllegalArgumentException damaged) {
                readable = false;
            }
        }
        for (LoginFlows.Flow flow : LoginFlows.TABLE) {
            Map<?, ?> entry = byHarness.get(flow.harness);
            Object state = entry == null ? "unknown" : entry.get("state"), checked = entry == null ? null : entry.get("checked");
            rows.add(new SignInRow(flow.harness, AcpWording.harnessName(flow.harness),
                HostStatus.signIn(readable, flow.harness, state instanceof String ? (String) state : "unknown", checked instanceof Number),
                checked instanceof Number ? Double.valueOf(((Number) checked).doubleValue()) : null));
        }
        return rows;
    }

    /** Copies what the verdict reads from the lists into {@link #facts}; call once the lists are set. */
    HostSnapshot finish() {
        facts.phones = phones.size();
        int[] counts = signInCounts();
        signInsReadable = signIns.isEmpty() || signIns.get(0).state != HostStatus.SignIn.UNREADABLE;
        facts.signedIn = signInsReadable ? Integer.valueOf(counts[0] + counts[1]) : null;
        facts.needsYou = band.needsYou; facts.working = band.working; facts.inLine = band.inLine;
        return this;
    }

    /** How many rows are confirmed, and how many are not confirmed yet. */
    int[] signInCounts() {
        int confirmed = 0, notConfirmed = 0;
        for (SignInRow row : signIns) {
            if (row.state == HostStatus.SignIn.CONFIRMED) confirmed++;
            else if (row.state == HostStatus.SignIn.NOT_CONFIRMED) notConfirmed++;
        }
        return new int[] {confirmed, notConfirmed};
    }
}
