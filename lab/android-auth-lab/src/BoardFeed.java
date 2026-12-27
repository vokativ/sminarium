package com.vokativ.phoneagent.authlab;

import android.content.Context;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * What the board and the home screen both read from the agent device: the session list of every usable backend, the host's clock, and the
 * one-shot task. A screen calls {@link #fetch} on a worker thread, only while it is in front (D35: nothing asks in the background), and keeps
 * the answer; {@link #rows} turns it into board rows. There is no timer or thread here: the screen that is visible owns the polling.
 */
final class BoardFeed {
    static final int LIST_LIMIT = 200;

    /** One answer: the backends asked, each one's sessions or its problem ("off" when ACP is disabled there), and the host clock minus the phone's. */
    static final class Result {
        final List<AcpBackends.Backend> backends;
        final Map<String, List<Map<String, Object>>> fresh;
        final Map<String, String> failed;
        final double skewSeconds;
        final boolean acpAvailable;
        /** The earlier conversations the device holds that are not on the board (docs/ACP.md 6.7): null when this fetch did not ask, or the device could not be reached for it (the screen keeps what it had). */
        AcpImportCount importable;

        Result(List<AcpBackends.Backend> backends, Map<String, List<Map<String, Object>>> fresh, Map<String, String> failed, double skewSeconds, boolean acpAvailable) {
            this.backends = backends; this.fresh = fresh; this.failed = failed; this.skewSeconds = skewSeconds; this.acpAvailable = acpAvailable;
        }
    }

    private BoardFeed() { }

    /**
     * Asks the device; blocks. Which backends it offers is asked on every call and never kept: the device's confirmation of Linux mode holds only
     * for the answer it just gave, so another device, or an answer without the flag, takes every Linux row off the board.
     */
    static Result fetch(Context context, Link link) { return fetch(context, link, false); }

    /**
     * As {@link #fetch(Context, Link)}; {@code askImportable} also reads each backend's {@code GET /importable}, a read of the device's memory that starts no adapter.
     * A host without the route (404, or any refusal) adds no count: the entry stays hidden. Only an unreachable device leaves {@code importable} null.
     */
    static Result fetch(Context context, Link link, boolean askImportable) {
        List<AcpBackends.Backend> use = AcpApp.backends(context);
        final Map<String, List<Map<String, Object>>> fresh = new HashMap<>();
        final Map<String, String> failed = new HashMap<>();
        double hostNow = 0;
        boolean anyAcp = false, importUnreachable = false;
        AcpImportCount importCount = new AcpImportCount();
        if (use.isEmpty()) use = AcpBackends.parse(null);
        for (AcpBackends.Backend backend : AcpBackends.usable(use)) {
            try {
                Map<String, Object> answer = AcpApp.link(context, backend.id).sessionsAnswer(LIST_LIMIT);
                fresh.put(backend.id, AcpValues.maps(answer.get("sessions")));
                hostNow = Math.max(hostNow, AcpValues.dbl(answer, "now", 0));
                anyAcp = true;
                if (askImportable) {
                    try {
                        importCount.add(AcpApp.link(context, backend.id).importable());
                    } catch (AcpLink.Failure refused) {
                        // an older host (404) or a refusal: no count from this backend
                    } catch (IOException unreachable) {
                        importUnreachable = true;
                    }
                }
            } catch (AcpLink.Failure refused) {
                if (refused.status == 404 || "acp_disabled".equals(refused.code)) failed.put(backend.id, "off");
                else failed.put(backend.id, refused.getMessage());
            } catch (IOException unreachable) {
                failed.put(backend.id, "");
                importUnreachable = true;
            }
        }
        updateTask(context, link);
        boolean acp = anyAcp || failed.isEmpty() || !allOff(failed);
        Result result = new Result(use, fresh, failed, AcpBoard.skewSeconds(hostNow, System.currentTimeMillis()), acp);
        if (askImportable && !importUnreachable) result.importable = importCount;
        return result;
    }

    private static boolean allOff(Map<String, String> failed) {
        for (String value : failed.values()) if (!"off".equals(value)) return false;
        return true;
    }

    /** The one-shot task: if it is running, ask the device whether it ended, as the task screen does. */
    private static void updateTask(Context context, Link link) {
        TaskRecord record = TaskActivity.record(context);
        TaskRecord.Snapshot task = record.get();
        if (task.state != TaskRecord.State.TRACKING || task.finalJson != null || task.jobId == null) return;
        try {
            PhoneLink.Reply reply = link.call("GET", "/v1/jobs/" + task.jobId, null);
            if (reply.status != 200) return;
            Map<String, Object> job = AcpValues.map(Json.parse(reply.text()));
            String state = AcpValues.str(job, "state");
            if (state.equals("exited") || state.equals("cancelled") || state.equals("failed")) record.finished(task.jobId, reply.text());
        } catch (IOException | IllegalArgumentException unavailable) {
            // the board shows it as working until the device answers
        }
    }

    /** The rows of everything kept: sessions of every backend (with what this phone knows of each) and the one-shot task. */
    static List<AcpBoard.Row> rows(Context context, List<AcpBackends.Backend> backends, Map<String, List<Map<String, Object>>> sessions, AcpRecords records, AcpAsksLog asks, double skewSeconds) {
        List<AcpBoard.Row> out = new ArrayList<>();
        for (AcpBackends.Backend backend : backends) {
            List<Map<String, Object>> list = sessions.get(backend.id);
            if (list == null) continue;
            for (Map<String, Object> session : list) {
                String key = AcpRecords.key(backend.id, AcpValues.str(session, "id"));
                String local = records.title(key);
                out.add(AcpBoard.row(backend.id, session, records.get(key), local.isEmpty() ? AcpWording.UNTITLED : local, skewSeconds, AcpAsks.PROMOTE, asks.dismissedSeq(key)));
            }
        }
        AcpBoard.Row legacy = AcpBoard.legacyRow(TaskActivity.record(context).get(), AcpWording.ONE_SHOT_TITLE);
        if (legacy != null) out.add(legacy);
        return out;
    }
}
