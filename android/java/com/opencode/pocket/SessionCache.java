package com.opencode.pocket;

import org.json.JSONObject;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * In-memory cache of open chats. A chat stays in memory after leaving it and
 * is evicted only when it has not been opened for CACHE_TTL_MS (10 minutes).
 */
final class SessionCache {
    static final long CACHE_TTL_MS = 10 * 60 * 1000L;

    static final class Entry {
        JSONObject response;
        HashSet<String> expandedTools = new HashSet<String>();
        HashMap<String, Map<String, Object>> savedFormValues =
                new HashMap<String, Map<String, Object>>();
        String inputText = "";
        int scrollY = 0;
        long lastVisitMs = 0L;
    }

    private static final LinkedHashMap<String, Entry> ENTRIES =
            new LinkedHashMap<String, Entry>(8, 0.75f, true);

    private SessionCache() {}

    /** Returns the cached chat and marks it as visited now; null if absent/expired. */
    static synchronized Entry get(String sid) {
        evictExpired();
        if (sid == null) {
            return null;
        }
        Entry entry = ENTRIES.get(sid);
        if (entry != null) {
            entry.lastVisitMs = System.currentTimeMillis();
        }
        return entry;
    }

    static synchronized void put(String sid, Entry entry) {
        if (sid == null || entry == null) {
            return;
        }
        evictExpired();
        entry.lastVisitMs = System.currentTimeMillis();
        ENTRIES.put(sid, entry);
    }

    static synchronized void evictExpired() {
        long now = System.currentTimeMillis();
        Iterator<Map.Entry<String, Entry>> it = ENTRIES.entrySet().iterator();
        while (it.hasNext()) {
            Entry entry = it.next().getValue();
            if (entry == null || now - entry.lastVisitMs > CACHE_TTL_MS) {
                it.remove();
            }
        }
    }

    static synchronized void clear() {
        ENTRIES.clear();
    }
}
