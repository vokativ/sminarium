package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * The host's memory of how many of an agent's own conversations are not on the board yet (docs/ACP.md 6.7, {@code GET /v1/acp/importable}). Listing a harness's
 * sessions starts its adapter (about 11 s), so the board never asks the adapter: it reads this cache, which a listing or the idle scan filled earlier. Per harness the
 * cache keeps the adapter's own session ids (at most {@link #CAP}), whether the listing had more, and when it was taken. The count is made at request time against
 * the ids the host's own sessions hold, so an import or a new task lowers it at once. It is lost with the process: nothing known is {@code count: null}.
 *
 * The scan schedule is here as well, as plain data: which harness is due and when, with the first scan late, a failed or busy try soon again and a good one after
 * the period. Pure Java, no I/O; guarded by this.
 */
final class AcpImportable {
    /** The most adapter session ids kept per harness. */
    static final int CAP = 1000;
    /** The most pages one scan reads (the lookup of an import reads at most as many). */
    static final int SCAN_PAGES = 5;
    /** The default wait before a busy device or a failed scan is tried again (docs/ACP.md 6.7); the broker's configuration may shorten it for a test. */
    static final long RETRY_MILLIS = 600_000;

    private static final class Entry {
        final Set<String> ids = new LinkedHashSet<String>();
        boolean more;
        long at;
    }

    private final long retryMillis;
    private final Map<String, Entry> entries = new HashMap<String, Entry>();
    private final Map<String, Long> nextScan = new HashMap<String, Long>();
    private final Map<String, Long> lastScan = new HashMap<String, Long>();
    private final Map<String, Integer> failures = new HashMap<String, Integer>();

    AcpImportable(long retryMillis) { this.retryMillis = retryMillis; }

    /** A listing without a cursor: the harness's entry is these ids. */
    synchronized void replace(String harness, Collection<String> ids, boolean more, long atMillis) {
        Entry entry = new Entry();
        fill(entry, ids, more, atMillis);
        entries.put(harness, entry);
    }

    /** A later page of a listing: its ids are added, {@code more} says whether another page follows. A page of a harness never listed starts its entry. */
    synchronized void add(String harness, Collection<String> ids, boolean more, long atMillis) {
        Entry entry = entries.get(harness);
        if (entry == null) { entry = new Entry(); entries.put(harness, entry); }
        fill(entry, ids, more, atMillis);
    }

    private static void fill(Entry entry, Collection<String> ids, boolean more, long atMillis) {
        for (String id : ids) {
            if (entry.ids.size() >= CAP) { more = true; break; }
            entry.ids.add(id);
        }
        entry.more = more;
        entry.at = atMillis;
    }

    /** The harness no longer has this conversation (its copy was deleted with the session). */
    synchronized void remove(String harness, String id) {
        Entry entry = entries.get(harness);
        if (entry != null) entry.ids.remove(id);
    }

    /**
     * The answer: {count, more, harnesses, scanned_at}. {@code countable} says which harnesses count (available and able to import), {@code onBoard} maps a harness to
     * the adapter session ids of the host's own sessions (imported, new or forked: all are on the board). Nothing cached for a countable harness: count null.
     */
    synchronized Map<String, Object> answer(Set<String> countable, Map<String, Set<String>> onBoard) {
        Map<String, Object> per = new TreeMap<String, Object>();
        long total = 0, newest = 0;
        boolean more = false;
        for (Map.Entry<String, Entry> item : entries.entrySet()) {
            if (!countable.contains(item.getKey())) continue;
            Set<String> held = onBoard.get(item.getKey());
            long n = 0;
            for (String id : item.getValue().ids) if (held == null || !held.contains(id)) n++;
            per.put(item.getKey(), AcpJson.num(n));
            total += n;
            more |= item.getValue().more;
            newest = Math.max(newest, item.getValue().at);
        }
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("count", per.isEmpty() ? null : AcpJson.num(total));
        out.put("more", more);
        out.put("harnesses", per);
        out.put("scanned_at", per.isEmpty() ? null : (Object) AcpJson.num(newest / 1000.0));
        return out;
    }

    // --- the schedule -------------------------------------------------------------------------------------------------------------------------------

    /**
     * The harness whose scan is due at {@code now}, or null: the one never scanned first, then the one scanned longest ago. {@code firstAt} is when a harness the
     * schedule has not seen yet becomes due (the broker's start plus the first delay). One at a time is the caller's rule.
     */
    synchronized String due(List<String> candidates, long now, long firstAt) {
        String best = null;
        long bestSince = Long.MAX_VALUE;
        for (String name : candidates) {
            Long at = nextScan.get(name);
            if (at == null) { at = firstAt; nextScan.put(name, at); }
            if (at > now) continue;
            Long last = lastScan.get(name);
            long since = last == null ? Long.MIN_VALUE : last;
            if (best == null || since < bestSince) { best = name; bestSince = since; }
        }
        return best;
    }

    /** Test knob: the scan of this harness is due at {@code now}. */
    synchronized void dueNow(String harness, long now) { nextScan.put(harness, now); }

    /** A scan filled the cache (or showed the harness cannot list): the next one is a period away. */
    synchronized void scanned(String harness, long now, long periodMillis) {
        lastScan.put(harness, now);
        nextScan.put(harness, now + periodMillis);
        failures.remove(harness);
    }

    /**
     * The device was busy or the scan failed: again after the retry wait, which doubles with each try in a row (up to 32 times the wait: 5 hours at the default), so an agent
     * that never answers, a sign-in that is missing, is not started every ten minutes for ever. A good scan starts the count again.
     */
    synchronized void retryLater(String harness, long now) {
        Integer tries = failures.get(harness);
        int n = tries == null ? 0 : tries;
        failures.put(harness, n + 1);
        nextScan.put(harness, now + (retryMillis << Math.min(n, 5)));
    }

    /** The session ids {@code harness} listed, for the tests. */
    synchronized Set<String> ids(String harness) {
        Entry entry = entries.get(harness);
        return entry == null ? new HashSet<String>() : new HashSet<String>(entry.ids);
    }

    /** The names with a cache entry, for the tests. */
    synchronized List<String> known() { return new ArrayList<String>(entries.keySet()); }
}
