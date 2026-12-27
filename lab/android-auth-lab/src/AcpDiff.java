package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;

/**
 * A line diff of an ACP {@code diff} tool content ({@code oldText} to {@code newText}) for the screen: the lines that changed, with up to
 * {@link #CONTEXT} unchanged lines around each change and a gap marker where more were left out. A new file ({@code oldText} empty) is all
 * additions. Two texts of more than {@link #MAX_LINES} lines are not compared line by line (the table would be too large): the old text is
 * shown as removed and the new one as added, which is still exact.
 */
final class AcpDiff {
    static final int CONTEXT = 2, MAX_LINES = 1500;
    static final char SAME = ' ', ADDED = '+', REMOVED = '-', GAP = '~';

    static final class Line {
        final char kind;
        final String text;
        final int oldNumber, newNumber; // 1-based, 0 where the line is not in that text

        Line(char kind, String text, int oldNumber, int newNumber) { this.kind = kind; this.text = text; this.oldNumber = oldNumber; this.newNumber = newNumber; }
    }

    private AcpDiff() { }

    private static String[] lines(String text) {
        if (text.isEmpty()) return new String[0];
        String[] parts = text.replace("\r\n", "\n").split("\n", -1);
        if (parts.length > 0 && parts[parts.length - 1].isEmpty()) return java.util.Arrays.copyOf(parts, parts.length - 1); // a final newline is not a line
        return parts;
    }

    /** All lines of the comparison, unchanged ones included. */
    static List<Line> full(String oldText, String newText) {
        String[] a = lines(oldText), b = lines(newText);
        List<Line> out = new ArrayList<>();
        if (a.length > MAX_LINES || b.length > MAX_LINES) {
            for (int i = 0; i < a.length; i++) out.add(new Line(REMOVED, a[i], i + 1, 0));
            for (int j = 0; j < b.length; j++) out.add(new Line(ADDED, b[j], 0, j + 1));
            return out;
        }
        int[][] table = new int[a.length + 1][b.length + 1];
        for (int i = a.length - 1; i >= 0; i--) {
            for (int j = b.length - 1; j >= 0; j--) {
                table[i][j] = a[i].equals(b[j]) ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
            }
        }
        int i = 0, j = 0;
        while (i < a.length && j < b.length) {
            if (a[i].equals(b[j])) { out.add(new Line(SAME, a[i], i + 1, j + 1)); i++; j++; }
            else if (table[i + 1][j] >= table[i][j + 1]) { out.add(new Line(REMOVED, a[i], i + 1, 0)); i++; }
            else { out.add(new Line(ADDED, b[j], 0, j + 1)); j++; }
        }
        while (i < a.length) { out.add(new Line(REMOVED, a[i], i + 1, 0)); i++; }
        while (j < b.length) { out.add(new Line(ADDED, b[j], 0, j + 1)); j++; }
        return out;
    }

    /** The lines worth showing: changes with {@link #CONTEXT} lines around them; {@code GAP} lines say how many were left out in {@code text}. */
    static List<Line> changes(String oldText, String newText) {
        List<Line> all = full(oldText, newText);
        boolean[] keep = new boolean[all.size()];
        for (int i = 0; i < all.size(); i++) {
            if (all.get(i).kind == SAME) continue;
            for (int k = Math.max(0, i - CONTEXT); k <= Math.min(all.size() - 1, i + CONTEXT); k++) keep[k] = true;
        }
        List<Line> out = new ArrayList<>();
        int skipped = 0;
        for (int i = 0; i < all.size(); i++) {
            if (keep[i]) {
                if (skipped > 0) { out.add(new Line(GAP, Integer.toString(skipped), 0, 0)); skipped = 0; }
                out.add(all.get(i));
            } else {
                skipped++;
            }
        }
        if (skipped > 0 && !out.isEmpty()) out.add(new Line(GAP, Integer.toString(skipped), 0, 0));
        return out;
    }

    /** How many lines were added and removed. */
    static int[] counts(String oldText, String newText) {
        int added = 0, removed = 0;
        for (Line line : full(oldText, newText)) {
            if (line.kind == ADDED) added++;
            else if (line.kind == REMOVED) removed++;
        }
        return new int[] {added, removed};
    }
}
