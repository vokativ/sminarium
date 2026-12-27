package com.vokativ.phoneagent.authlab;

import java.util.Map;

/**
 * How many earlier conversations the device says it holds that are not on the board yet: the sum of the {@code GET /importable} answers of the backends the
 * phone uses (docs/ACP.md 6.7, docs/PHONE_CLIENT.md section 6.5). The board shows its "Bring them in" line only when {@link #show} is true. An answer that has no
 * usable count (an older host that lacks the route, a count of null while the host has not looked yet, anything that is not a non-negative whole number) adds
 * nothing, so with no count the entry stays hidden; nothing is guessed. No Android in this class.
 */
final class AcpImportCount {
    /** The most one answer may add: a number past this is not believed. */
    static final long LIMIT = 100_000;

    private long total;
    private boolean more;

    /** Adds one backend's answer ({@code {count, more, harnesses, scanned_at}}, or null when the backend gave none). */
    void add(Map<String, Object> answer) {
        if (answer == null) return;
        Object count = answer.get("count");
        if (!(count instanceof Number)) return; // null: the host has not looked yet; absent: not this route's answer
        double value = ((Number) count).doubleValue();
        if (Double.isNaN(value) || value < 1 || value > LIMIT || value != Math.rint(value)) return; // zero, negative, fractional or absurd: nothing to show
        total += (long) value;
        more |= Boolean.TRUE.equals(answer.get("more"));
    }

    long count() { return total; }

    /** True when the count has more behind it than the host read (its first pages): the line says "at least". */
    boolean more() { return more; }

    /** Whether the board offers the entry: the host reported at least one. */
    boolean show() { return total > 0; }
}
