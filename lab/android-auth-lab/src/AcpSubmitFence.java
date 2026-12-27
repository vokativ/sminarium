package com.vokativ.phoneagent.authlab;

/**
 * Orders the "New task" screen's asynchronous refresh (the agent list, read again on resume) against a submission. A refresh takes a ticket when
 * it starts and may draw its result only if no submission began since and none is still going: otherwise it would overwrite the "sending" screen
 * and bring Start back, and a second press would make a second task under a new key. Plain Java, the workstation runs it.
 */
final class AcpSubmitFence {
    private int submissions;
    private boolean busy;

    synchronized int ticket() { return submissions; }

    /** A submission (or a held request waiting for the user's decision) begins. */
    synchronized void begin() { submissions++; busy = true; }

    /** The submission ended: the form may be drawn again. */
    synchronized void end() { busy = false; }

    synchronized boolean allows(int ticket) { return !busy && ticket == submissions; }
}
