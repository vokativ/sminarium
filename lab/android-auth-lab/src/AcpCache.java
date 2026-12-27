package com.vokativ.phoneagent.authlab;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * A map of at most {@code max} entries that forgets the one used longest ago (a get or a put is a use). The process-wide screens' timelines and
 * snapshots live in these ({@link AcpApp}), so opening session after session never keeps every one of them. Plain Java, thread safe.
 */
final class AcpCache<V> {
    private final Map<String, V> map;

    AcpCache(final int max) {
        map = new LinkedHashMap<String, V>(16, 0.75f, true) {
            @Override protected boolean removeEldestEntry(Map.Entry<String, V> eldest) { return size() > max; }
        };
    }

    synchronized V get(String key) { return map.get(key); }

    synchronized void put(String key, V value) { map.put(key, value); }

    synchronized void remove(String key) { map.remove(key); }

    synchronized void clear() { map.clear(); }

    synchronized int size() { return map.size(); }
}
