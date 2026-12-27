package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.List;
import java.util.Map;

/**
 * The steps of "New task" after the user taps Start (docs/ACP.md section 8): create the session with the kept key, attach, send the first
 * message with its kept id. Every step that changes something on the device is preceded by two checks: that the user has not cancelled (or left
 * the screen), and that the phone is still paired with the device the request was made for. A session already made is kept, and recorded,
 * whatever happens next. Plain Java, the workstation runs it with a scripted link.
 */
final class AcpCreateFlow {
    /** What became of one pass. */
    enum Result {
        /** The session exists on the device and its first message (if any) is sent. */
        OPENED,
        /** The user cancelled or left; nothing further was sent. A session made before that stays (its id is in {@link #pending}). */
        STOPPED,
        /** The phone is paired with another device than the request was meant for: nothing was sent, the user decides. */
        HELD
    }

    interface Stop { boolean stopped(); }

    interface Device { String pin(); }

    private final AcpRecords records;
    private final Stop stop;
    private final Device device;
    private final String phoneName;
    /** The request as it stands (the session id is set once the device answered). */
    AcpRecords.PendingCreate pending;

    AcpCreateFlow(AcpRecords records, AcpRecords.PendingCreate pending, Stop stop, Device device, String phoneName) {
        this.records = records; this.pending = pending; this.stop = stop; this.device = device; this.phoneName = phoneName;
    }

    /**
     * One pass over the steps still to do; IOException (a {@link AcpLink.Failure} included) leaves {@link #pending} as far as it got, to be passed again.
     * Every request of the pass, the repeats of the first message included, goes through a link bound to the pin the pending record holds
     * ({@link AcpLink#bound}): the phone is paired with another device in the middle of a retry, the next try is refused and the pass ends HELD.
     */
    Result step(AcpLink link) throws IOException {
        final String pin = pending.pin;
        if (!pending.isFor(device.pin())) return Result.HELD;
        AcpLink acp = link.bound(new AcpLink.Fence() { @Override public boolean holds() { return pin != null && pin.equals(device.pin()); } });
        try {
            if (pending.sessionId == null) {
                if (stop.stopped()) return Result.STOPPED;
                Map<String, Object> features = AcpValues.object("elicitation_form", Boolean.TRUE, "boolean_options", Boolean.TRUE);
                if (pending.continueNative) features.put("continue_native", Boolean.TRUE); // docs/ACP.md 6.10: only a task made with the setting on; frozen at Start, so a retry sends the same body
                Map<String, Object> reply = acp.create(pending.harness, pending.title, pending.config, features, Preferences.files(pending.pad), pending.key);
                String sessionId = AcpValues.str(reply, "id");
                if (sessionId.isEmpty()) throw new IOException("no session id");
                pending = new AcpRecords.PendingCreate(pending.key, pending.backend, pending.harness, pending.title, pending.prompt, pending.promptId, pending.config,
                    pending.sinceMillis, sessionId, pending.pin, pending.pad, pending.continueNative);
                records.setPendingCreate(pending);
            }
            records.markMine(AcpRecords.key(pending.backend, pending.sessionId)); // made on this phone (the home's preferences card waits for one to finish)
            records.setPad(AcpRecords.key(pending.backend, pending.sessionId), pending.pad, true); // owed until a prompt that carried it is accepted: a cancel or failure before that keeps it
            if (stop.stopped()) return Result.STOPPED; // the session was made while the user cancelled: it is kept, and no work is started in it
            acp.attach(pending.sessionId, phoneName);
            if (!pending.prompt.isEmpty()) {
                if (stop.stopped()) return Result.STOPPED;
                List<Object> blocks = AcpLink.textBlocks(pending.prompt);
                if (!pending.pad.isEmpty()) blocks.add(Preferences.noteBlock(pending.pad)); // after the user's words, a block of its own
                acp.prompt(pending.sessionId, pending.promptId, blocks, PhoneLink.SYSTEM);
                if (!pending.pad.isEmpty()) records.padSent(AcpRecords.key(pending.backend, pending.sessionId)); // accepted: now it is paid
            }
        } catch (AcpLink.DestinationChanged moved) {
            return Result.HELD;
        }
        return Result.OPENED;
    }
}
