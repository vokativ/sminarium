package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * How the phone fetches what the agent made (docs/ACP_CLIENT.md "Opening what the agent made"): the host sends at most three files at a time and answers a fourth
 * with 503 busy, so the phone asks for at most two pictures at a time and asks again after a 503 instead of showing the failure; one fetch of a file runs at a
 * time ({@link Once}); and {@link #why} sorts a failed fetch into what the screens say. Plain Java, the workstation checks it.
 */
final class AcpMediaFetch {
    /** The pictures fetched at the same moment; the tries of one fetch (the first and the retries); the wait before a retry. */
    static final int MAX_PARALLEL = 2, TRIES = 4;
    static final long RETRY_MILLIS = 2000;

    /** One try: the HTTP status the device answered (the body, if 200, is written by then). */
    interface Attempt { int run() throws IOException; }

    /** How the retry waits (a test does not). */
    interface Pause { void sleep(long millis) throws InterruptedException; }

    private AcpMediaFetch() { }

    /** A pool of {@link #MAX_PARALLEL} daemon threads for the fetches of stored pictures. */
    static ExecutorService pool() {
        return Executors.newFixedThreadPool(MAX_PARALLEL, new ThreadFactory() {
            @Override public Thread newThread(Runnable task) {
                Thread thread = new Thread(task, "outputs-media");
                thread.setDaemon(true);
                return thread;
            }
        });
    }

    /**
     * Runs {@code attempt} until the device does not answer 503 (busy), at most {@link #TRIES} times with {@link #RETRY_MILLIS} between them; returns the last status.
     * The transport reports a status only, so the host's Retry-After (1 s) is not read: the wait is the fixed 2 s. An interrupt ends the retries with 503.
     */
    static int fetching(Attempt attempt, Pause pause) throws IOException {
        int status = attempt.run();
        for (int tries = 1; status == 503 && tries < TRIES; tries++) {
            try {
                pause.sleep(RETRY_MILLIS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return status;
            }
            status = attempt.run();
        }
        return status;
    }

    /** Why a fetch gave no file, as the screens word it. */
    enum Why {
        /** 404: the file or picture is not there (or the host is older than the route; the caller knows which, see {@link AcpFolders#routeMissing}). */
        GONE,
        /** 503: the host is sending other files. */
        BUSY,
        /** Over {@link PhoneLink#MAX_DOWNLOAD}: this phone does not take it. */
        TOO_LARGE,
        /** The device refused this phone's pairing for good (a 403, or the phone's key is gone): not an outage, so no copy the phone holds may stand in; they go. */
        REVOKED,
        /** No answer from the host (offline): a copy the phone still holds may do. */
        OFFLINE,
        /** Any other answer, or this phone could not store the bytes. */
        FAILED
    }

    /** What a failed fetch (the {@link IOException} of {@code AcpOpen.fetchToCache} or of {@link AcpLink}) means. */
    static Why why(IOException failed) {
        if (failed instanceof PhoneLink.NotPairedException) return Why.REVOKED;
        if (failed instanceof AcpLink.Failure) {
            int status = ((AcpLink.Failure) failed).status;
            return status == 404 ? Why.GONE : status == 503 ? Why.BUSY : Why.FAILED;
        }
        if (failed instanceof PhoneLink.DownloadException) return ((PhoneLink.DownloadException) failed).tooLarge ? Why.TOO_LARGE : Why.FAILED;
        return Why.OFFLINE;
    }

    /**
     * Whether a linked file is still asked of the file route after the host's list could not be had: for a busy host (503) or a connection that failed, yes (the list and the file
     * route are separate, and the file route may have a free slot); never for a refused pairing, which ends the screen's business with the host, and not for a host that has no list
     * route (404) or any other refusal, which have their own handling.
     */
    static boolean opensByRouteAfterListFailure(IOException failed) {
        Why why = why(failed);
        return why == Why.BUSY || why == Why.OFFLINE;
    }

    /** One run at a time per file: {@link #begin} says whether the caller may start, {@link #end} (always, in a finally) frees the file. Any thread. */
    static final class Once {
        private final Map<String, Object> running = new HashMap<>();

        /** The file a tap or a link names: the same string for the same backend, session and path, however the link spells the path ("./a//b" is "a/b"). */
        static String key(String backend, String session, String path) {
            String cleaned = path == null ? null : AcpFolders.Listing.clean(path);
            return backend + "\n" + session + "\n" + (cleaned == null ? String.valueOf(path) : cleaned);
        }

        /** True when nothing runs for {@code key}; the caller then owns it until {@link #end}. */
        synchronized boolean begin(String key) { return claim(key) != null; }

        synchronized void end(String key) { running.remove(key); }

        /** Like {@link #begin}, but the owner gets a token (null when something runs): only {@link #release} with that token frees the key, so a run that was cancelled and a later run never free each other's. */
        synchronized Object claim(String key) {
            if (running.containsKey(key)) return null;
            Object token = new Object();
            running.put(key, token);
            return token;
        }

        /** Frees {@code key} if {@code token} still owns it and says so; false when it was released before (a cancel), and then a new claim may hold the key: nothing is freed. */
        synchronized boolean release(String key, Object token) {
            if (running.get(key) != token) return false;
            running.remove(key);
            return true;
        }
    }

    /** The real pause. */
    static final Pause SLEEP = new Pause() { @Override public void sleep(long millis) throws InterruptedException { Thread.sleep(millis); } };
}
