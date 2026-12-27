package com.vokativ.phoneagent.authlab;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

/**
 * The Tasks band of the spare device's dashboard (note 34 section 5.2): the same four groups and numbers the phone's board shows, by the board's own rules
 * ({@link AcpBoard#group}): needs you, working on it (with how many of those wait in line), didn't finish, done. Finished tasks are counted: the first
 * version counted only what was open and showed 0 beside the phone's 5 (owner review, 20 November 2026, #141 R7-02). Never {@code acp.sessions} (that counts kept sessions) and never a title. A count that cannot be read is unknown (null), never 0. The regular app's
 * sessions are counted here; Linux mode's only when this app is enrolled with its agentd and agentd answers. Plain Java; the one network call is {@link #linuxCounts}.
 */
final class HostTasks {
    private HostTasks() { }

    /**
     * The band: each count is null when unknown. {@code working} excludes {@code inLine} (the phone's "Working on it" is both). {@code holdingSlot} is how many tasks
     * hold one of the "up to N at once" slots now: the working ones and the ones waiting for an answer (a task that waits for the user's approval keeps its slot, so
     * it is in Needs you and here, and a second task queues behind it); a task in line holds none. {@code linuxCounted}: Linux mode's tasks are in the counts.
     */
    static final class Band {
        final Integer needsYou, working, inLine, holdingSlot, didntFinish, done;
        final boolean linuxCounted;

        Band(Integer needsYou, Integer working, Integer inLine, Integer holdingSlot, Integer didntFinish, Integer done, boolean linuxCounted) {
            this.needsYou = needsYou; this.working = working; this.inLine = inLine; this.holdingSlot = holdingSlot; this.didntFinish = didntFinish; this.done = done; this.linuxCounted = linuxCounted;
        }

        /** "Working on it" as the phone's board counts it: the running ones and the ones waiting in line; null when either is unknown. */
        Integer workingOnIt() { return working == null || inLine == null ? null : Integer.valueOf(working + inLine); }
    }

    /** Where each count sits in the arrays {@link #counts} and {@link #linuxCounts} return. */
    static final int NEEDS_YOU = 0, WORKING = 1, IN_LINE = 2, DIDNT_FINISH = 3, DONE = 4, HOLDING_SLOT = 5;

    /**
     * Every session counted once, in the group the board puts it in. Indexes: {@link #NEEDS_YOU}, {@link #WORKING} (starting or running), {@link #IN_LINE}
     * (queued), {@link #DIDNT_FINISH}, {@link #DONE}, and {@link #HOLDING_SLOT}: the sessions in state starting, running or requires_action, whatever group the board
     * shows them in (the broker keeps a slot and the device gate for exactly these: a task waiting for approval is in Needs you and still holds its slot). A dismissal ("this didn't need me") is the phone's and this device does not know it.
     */
    static int[] counts(List<Map<String, Object>> sessions) {
        int[] open = AcpBoard.taskCounts(sessions);
        int[] out = {open[0], open[1], open[2], 0, 0, 0};
        for (Map<String, Object> session : sessions) {
            String state = AcpValues.str(session, "state");
            if ("starting".equals(state) || "running".equals(state) || "requires_action".equals(state)) out[HOLDING_SLOT]++;
            AcpBoard.Group group = AcpBoard.group(session);
            if (group == AcpBoard.Group.DIDNT_FINISH) out[DIDNT_FINISH]++;
            else if (group == AcpBoard.Group.DONE) out[DONE]++;
        }
        return out;
    }

    /**
     * @param app    the regular app's session snapshots, or null when they cannot be read (no broker): every count is then unknown
     * @param job    a one-shot job of the job API is running now: one more task working
     * @param linux  Linux mode's counts ({@link #counts} order), or null when it is not enrolled or did not answer: not counted
     */
    static Band band(List<Map<String, Object>> app, boolean job, int[] linux) {
        if (app == null) return new Band(null, null, null, null, null, null, false);
        int[] counts = counts(app);
        if (job) { counts[WORKING]++; counts[HOLDING_SLOT]++; }
        boolean linuxIn = linux != null && linux.length == counts.length;
        if (linuxIn) for (int i = 0; i < counts.length; i++) counts[i] += linux[i];
        return new Band(counts[NEEDS_YOU], counts[WORKING], counts[IN_LINE], counts[HOLDING_SLOT], counts[DIDNT_FINISH], counts[DONE], linuxIn);
    }

    /**
     * Asks Linux mode's agentd for its sessions (the same list route the phone's board uses, through the port the Terminal app forwards) and counts them by the
     * same rules; null when it is not enrolled ({@code token} null), refuses, or does not answer in a few seconds. Off the main thread.
     */
    static int[] linuxCounts(String token, int port) {
        if (token == null) return null;
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL("http://127.0.0.1:" + port + "/v1/acp/sessions?limit=200").openConnection();
            connection.setConnectTimeout(1500);
            connection.setReadTimeout(3000);
            connection.setRequestProperty("Authorization", "Bearer " + token);
            if (connection.getResponseCode() != 200) return null;
            Object parsed = Json.parse(read(connection.getInputStream()));
            if (!(parsed instanceof Map)) return null;
            return counts(AcpValues.maps(((Map<?, ?>) parsed).get("sessions")));
        } catch (IOException | RuntimeException unreachable) {
            return null;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static String read(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int n;
        while ((n = in.read(buffer)) > 0) {
            out.write(buffer, 0, n);
            if (out.size() > 4 * 1024 * 1024) throw new IOException("too large");
        }
        return out.toString(StandardCharsets.UTF_8.name());
    }
}
