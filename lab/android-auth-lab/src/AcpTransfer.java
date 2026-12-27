package com.vokativ.phoneagent.authlab;

import java.io.Closeable;
import java.io.IOException;

/**
 * One file transfer of the phone as the user sees it (docs/ACP_CLIENT.md "Opening what the agent made"): its progress, its Cancel and the one gate on its size. Plain Java, no Android
 * classes: checked on the workstation.
 *
 * <p>The size gate is the reply's own Content-Length ({@link PhoneLink.Lengthed}), read before the first body byte: a transfer the user has not confirmed goes on only when the reply
 * declares at most {@link #ASK_ABOVE} bytes; over that, or with no length declared, the body is declined (nothing is written, the connection is closed) and the caller asks, then
 * transfers again with {@code confirmed}. What a list said about the file is for display: a file that grew since is caught here.
 */
final class AcpTransfer implements PhoneLink.Lengthed {
    static final long ASK_ABOVE = 50L << 20;

    /** The user approved this transfer's size, so the gate lets any body pass. */
    final boolean confirmed;
    private final long limit;
    volatile boolean cancelled;
    volatile long done;
    /** After a declined body: the Content-Length that was read, or -1 when the reply declared none. */
    volatile long declaredLength = -1;
    volatile boolean declined;
    private Closeable transport;

    AcpTransfer(boolean confirmed) { this(confirmed, ASK_ABOVE); }

    /**
     * A transfer with a size gate of its own ({@code limit} bytes; a reply that declares more, or none, is declined before its body is read and nothing is written): the previews of the
     * Files screen's Pictures grid take at most {@code AcpThumbs.MAX_SOURCE}, whatever the listing said, and never ask.
     */
    AcpTransfer(boolean confirmed, long limit) { this.confirmed = confirmed; this.limit = limit; }

    /** Whether a body of {@code length} bytes (-1: not declared) may be taken without asking. */
    static boolean withinLimit(long length) { return length >= 0 && length <= ASK_ABOVE; }

    /**
     * A transfer nobody asked about (a stored picture of the conversation, fetched to be shown): no 50 MiB question, as before; an absent length or one up to the phone's own
     * download limit ({@link PhoneLink#MAX_DOWNLOAD}) goes on, a bigger one is declined (and the picture fails, never a question).
     */
    static boolean unattended(long length) { return length < 0 || length <= PhoneLink.MAX_DOWNLOAD; }

    @Override public boolean declared(long length) {
        if (confirmed || (length >= 0 && length <= limit)) return true;
        declaredLength = length;
        declined = true;
        return false;
    }

    /** The user cancelled: the flag, and the connection of the transfer closed so a stalled read stops now. */
    void cancel() {
        Closeable open;
        synchronized (this) { cancelled = true; open = transport; }
        if (open != null) try { open.close(); } catch (IOException ignored) { }
    }

    /** The connection of the running exchange, or null when it ends. A connection that arrives after Cancel is closed at once. */
    synchronized void attach(Closeable connection) throws IOException {
        if (connection != null && cancelled) { connection.close(); throw new IOException("cancelled"); }
        transport = connection;
    }

    /**
     * Whether the result of the transfer (an opened file, a saved one, a question) may be shown: read from the live state, on the main thread, right before it is dispatched, so a Cancel
     * tapped after the transfer ended and before the screen was told still wins.
     */
    boolean mayDispatch() { return !cancelled; }
}
