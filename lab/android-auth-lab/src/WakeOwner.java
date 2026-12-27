package com.vokativ.phoneagent.authlab;

/**
 * Who the agent's one wake lock belongs to (AgentService). The lock is not reference counted by Android; this set is the count: begin() of a session acquires it
 * again, and the end() of one session, which can arrive late (an ACP session gives the device up, a job starts at once, and only then does the old end() run),
 * must not release it while another session holds it. Plain Java so tests/AcpCoreCheck.java can run the interleaving.
 */
final class WakeOwner {
    private final java.util.Set<String> owners = new java.util.LinkedHashSet<String>();

    /** A session that has just acquired the lock. Several tasks run at once (D86): the lock is held while any of them holds it. */
    synchronized void claim(String id) { owners.add(id); }

    /** True if id was the last owner: the caller releases the lock. False for a session that never owned it, or while another still does. */
    synchronized boolean release(String id) {
        return owners.remove(id) && owners.isEmpty();
    }
}
