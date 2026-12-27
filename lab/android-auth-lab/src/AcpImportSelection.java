package com.vokativ.phoneagent.authlab;

/**
 * Which backend and agent the import screen is asking about, and a fence for the answers (review round 3, CLIENT-03): a request carries a
 * {@link Ticket} with the backend and agent it was made for, and its answer is used only while {@link #current} says the selection has not
 * changed since; an import's result is always opened on the ticket's own backend. Plain Java, used on the screen's one thread.
 */
final class AcpImportSelection {
    static final class Ticket {
        final String backend, harness;
        private final int generation;

        private Ticket(String backend, String harness, int generation) { this.backend = backend; this.harness = harness; this.generation = generation; }
    }

    private String backend, harness;
    private int generation;

    AcpImportSelection(String backend) { this.backend = backend; }

    String backend() { return backend; }

    /** The chosen agent, or null. */
    String harness() { return harness; }

    /** Chooses another backend (no agent is chosen then); true if it changed. */
    boolean selectBackend(String id) {
        if (id.equals(backend)) return false;
        backend = id;
        harness = null;
        generation++;
        return true;
    }

    /** Chooses another agent; true if it changed. */
    boolean selectHarness(String name) {
        if (name.equals(harness)) return false;
        harness = name;
        generation++;
        return true;
    }

    Ticket ticket() { return new Ticket(backend, harness, generation); }

    /** True while the selection is the one the ticket was made for. */
    boolean current(Ticket ticket) { return ticket.generation == generation; }
}
