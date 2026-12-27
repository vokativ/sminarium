package com.vokativ.phoneagent.authlab;

import java.util.HashSet;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * What the Antigravity Remote Control trial (SessionRunner action "remote") keeps of agy's terminal output. The output is read in memory only
 * and never stored: its banner holds a link that opens the running session on antigravity.google.com for whoever has it. This class
 * runs it through a small terminal grid (GRID_ROWS x GRID_COLS: printable text at the cursor, CR, LF, backspace, tab, cursor moves, erases, scrolling; colours,
 * titles and other escapes ignored), because agy redraws only the cells that changed (a cursor move and the new characters): every row that changed is read again
 * as rendered (scan) and the screen's current state, not its history, gives the terms box, the focus line and the hint. It keeps six facts, none of which can hold that link, and a short screen tail (screenTail):
 * the account line (an email and its plan in parentheses), whether "Remote control on" was shown, the session's host name, whether
 * "Remote control is not enabled" was shown, the CLI's version, and the number of distinct lines that mention remote control (a count,
 * not the lines), plus the first words of a first-run or trust screen when one appears. A line that holds a link or a URL is never a
 * source of any text; only the link's own line is counted. Plain Java: no Android object.
 */
final class AgyRemoteScreen {
    // The pty has no window size set, and agy 1.5.25 then draws for a terminal about 1,000 columns wide (it wrote at row 29, column 977 on the tablet,
    // 8 December 2026); a narrower grid clamps its writes together and garbles the rows.
    static final int MAX_ACCOUNT = 120, GRID_ROWS = 80, GRID_COLS = 1200, MAX_HELD = 4096, MAX_PROMPT = 80, MAX_DISTINCT = 1000;
    private static final String LINK_MARK = "antigravity.google.com/r/";
    private static final Pattern ACCOUNT = Pattern.compile("[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}\\s*\\([^()]{2,60}\\)");
    private static final Pattern REMOTE_ON = Pattern.compile("Remote control on\\b");
    private static final Pattern HOSTNAME = Pattern.compile("Hostname:\\s*([A-Za-z0-9._-]{1,100})");
    private static final Pattern VERSION = Pattern.compile("Antigravity CLI\\s+v?([0-9][0-9A-Za-z.+-]{0,30})");
    private static final Pattern LINK = Pattern.compile("(?i)(?:https?://|www\\.|antigravity\\.google\\.com/)\\S*");
    private static final Pattern PROMPT = Pattern.compile("(?i)\\b(?:trust|do you want|press (?:enter|any key)|\\(y/n\\)|\\[y/n\\]|sign in|log ?in|authenticat\\w*|accept)\\b");
    /** A screen that waits for nothing but Enter (the only key the trial may send). */
    private static final Pattern ENTER_HINT = Pattern.compile("(?i)press (?:enter|any key)|enter to continue");
    /**
     * Anything about signing in or choosing an account: the owner's to answer, never passed ("signed in" does not match). The terms screen's own words, its
     * privacy-policy lines included ("and Google Privacy Policy. I understand I can", tablet, 8 December 2026), belong to TERMS: matched here they made the whole
     * terms screen the owner's and every key was refused.
     */
    private static final Pattern SIGNIN = Pattern.compile("(?i)\\b(?:sign[ -]?in|log ?in|login|(?:choose|select|pick) an account|authenticat\\w*|google account)\\b");
    /** The words of the terms screen (agy 1.5.25 "Terms of Service & Data Use"): the owner's unless the runner unticked the data-sharing box (acceptTerms). */
    private static final Pattern TERMS = Pattern.compile("(?i)\\b(?:terms of service|data use|i agree|interactions data|privacy policy)\\b");
    /** The data-sharing line's box: "[x]" ticked, "[ ]" not. */
    private static final Pattern BOX = Pattern.compile("\\[([ xX])\\]");
    /** Diagnostic only (a tablet run whose screen tail never showed the box line): every distinct line with a box or the words agree, terms or data. */
    private static final Pattern TERMS_DIAG = Pattern.compile("(?i)\\[[x ]\\]|\\b(?:agree|terms|data)\\b");
    private static final int MAX_TERMS_LINES = 20, MAX_FOCUS = 80;
    /** agy 1.5.25's hint line on the terms screen: "↑/↓ Navigate · enter Toggle" (Enter toggles the focused box; space does nothing). */
    private static final Pattern TOGGLE_HINT = Pattern.compile("(?i)\\btoggle\\b");
    /** A row that has the cursor `>` anywhere in it (agy draws ">  Previous       [Done]": the buttons share one row and the focused one has the `>` before it). */
    private static final Pattern CURSOR = Pattern.compile("(?:^|\\s)>\\s*(?=\\[|\\w)");
    /** The cursor `>` right before Done or Confirm ("> Done", ">  Done", "> [Done]", "[Previous]    > Done"), never before Previous: the only place Enter may be written on the terms screen. */
    private static final Pattern BUTTON_FOCUS = Pattern.compile("(?i)(?:^|\\s)>\\s*\\[?\\s*(?:done|confirm)\\b");
    /** The item right after the cursor `>` ("Previous" in ">  Previous       [Done]"); none for a box row ("> [x] Yes, I agree ..."). */
    private static final Pattern FOCUS_ITEM = Pattern.compile("(?:^|\\s)>\\s*\\[?\\s*(\\w[\\w ]*?)\\]?(?:\\s{2,}|$)");
    /** After Enter was sent, the old screen may be redrawn once more; a prompt seen in this time is not a new screen. */
    private static final long QUIET_NANOS = 2_000_000_000L;
    private static final Pattern CODE = Pattern.compile("[A-Z0-9]{4}-[A-Z0-9]{4,5}");
    private static final Pattern LONG_TOKEN = Pattern.compile("[A-Za-z0-9_-]{24,}");
    private static final int TAIL_LINES = 15, MAX_TAIL_LINE = 120;
    private static final String LINK_DROPPED = "[link line dropped]";
    private static final Pattern LONG_RUN = Pattern.compile("[A-Za-z0-9_-]{24,}");

    private final StringBuilder held = new StringBuilder(); // an escape cut off at the end of the text read so far: the rest of it comes with the next read
    // The terminal grid, in memory only (it may hold the link): cells, each row's last rendering and the facts of each row as scan() read it.
    private char[][] cells;
    private boolean[] dirty, linkRow, rowTerms, rowHint, rowCursor;
    private char[] rowBox; // the box of a data-sharing line, 'x' or ' ', 0 when the row has none
    private String[] rowFocus; // a row that starts with the cursor `>`, masked (null otherwise, and for a link line)
    private boolean linkSeen;
    private boolean alt; // the alternate screen is shown: the main screen's grid is kept in `mainGrid` until it is left
    private Object[] mainGrid;
    private int mainRow, mainCol;
    private int row, col, savedRow, savedCol;
    private final Set<Integer> distinct = new HashSet<>(); // hashes of counted lines, in memory only: the lines themselves are not kept
    private String accountLine, hostname, cliVersion, promptSeen;
    private boolean remoteOn, notEnabled, promptPressable, otherOwner, termsSeen, termsAccepted, boxCursor, toggleHint;
    private int termsEnters; // Enters written on the terms screen (Done, then at most one Confirm)
    private String focusLine; // the row of the current grid that starts with the cursor `>`, masked, 80 characters at most; null when none, and after a terms Enter until a row is redrawn
    private long termsQuietUntil;
    private char termsBox; // the data-sharing box in the current grid: 'x', ' ' or 0 (none)
    private int remoteLines, version, promptSeq;
    private long quietUntil, bytesSeen, lastByteNanos;
    private final Deque<String> tail = new ArrayDeque<>(); // the last distinct lines, as shown by screenTail(): link lines already dropped, tokens masked
    private final Deque<String> termsLines = new ArrayDeque<>(); // diagnostic, as shown by termsLines(): the last distinct box/agree/terms/data lines, link lines dropped

    AgyRemoteScreen() { newGrid(); }

    private void newGrid() {
        cells = new char[GRID_ROWS][GRID_COLS];
        for (char[] r : cells) java.util.Arrays.fill(r, ' ');
        dirty = new boolean[GRID_ROWS]; linkRow = new boolean[GRID_ROWS]; rowTerms = new boolean[GRID_ROWS]; rowHint = new boolean[GRID_ROWS]; rowCursor = new boolean[GRID_ROWS];
        rowBox = new char[GRID_ROWS]; rowFocus = new String[GRID_ROWS];
    }

    /** CSI ?1049h, ?1047h, ?47h: a new blank screen; the main screen's grid and cursor are kept. */
    private void enterAlt() {
        if (alt) return;
        mainGrid = new Object[] {cells, dirty, linkRow, rowTerms, rowHint, rowCursor, rowBox, rowFocus};
        mainRow = row; mainCol = col;
        newGrid();
        alt = true; row = 0; col = 0;
    }

    /** CSI ?1049l, ?1047l, ?47l: the alternate screen is dropped, the main screen and its cursor are back as they were. */
    private void leaveAlt() {
        if (!alt) return;
        cells = (char[][]) mainGrid[0]; dirty = (boolean[]) mainGrid[1]; linkRow = (boolean[]) mainGrid[2]; rowTerms = (boolean[]) mainGrid[3]; rowHint = (boolean[]) mainGrid[4];
        rowCursor = (boolean[]) mainGrid[5]; rowBox = (char[]) mainGrid[6]; rowFocus = (String[]) mainGrid[7];
        mainGrid = null; alt = false; row = mainRow; col = mainCol;
        // The terms screen is over when agy leaves its screen: no key is accepted for it any more.
        forgetTermsRows();
        java.util.Arrays.fill(rowFocus, null);
        termsSeen = false; termsAccepted = false; termsBox = 0; boxCursor = false; toggleHint = false; termsEnters = 0; focusLine = null; version++;
    }

    /** Reads another chunk of the terminal's text. Returns true if any fact changed. */
    synchronized boolean feed(char[] chars, int n) {
        int before = version;
        held.append(chars, 0, n);
        String text = held.toString();
        held.setLength(0);
        int used = interpret(text);
        if (used < text.length() && text.length() - used <= MAX_HELD) held.append(text, used, text.length());
        refresh();
        return version != before;
    }

    // ---- the terminal grid ----

    /** Applies the text to the grid; returns where an escape cut off at its end starts (text.length() when none). */
    private int interpret(String text) {
        int n = text.length(), i = 0;
        while (i < n) {
            char c = text.charAt(i);
            if (c == '\u001B') {
                int end = escape(text, i);
                if (end < 0) return i;
                i = end;
                continue;
            }
            i++;
            if (c == '\r') col = 0;
            else if (c == '\n') lineFeed(); // a line feed only: the pty of a TUI is raw, the column stays (the capture holds explicit \r where agy means a carriage return)
            else if (c == '\b') { if (col > 0) col--; }
            else if (c == '\t') col = Math.min(GRID_COLS - 1, (col / 8 + 1) * 8);
            else if (c >= 0x20 && c != 0x7F && (c < 0x80 || c > 0x9F)) {
                if (col >= GRID_COLS) { col = 0; lineFeed(); }
                put(row, col, c);
                col++;
            }
        }
        return n;
    }

    /** One escape at text[i]; returns the index after it, or -1 when the text ends inside it. */
    private int escape(String text, int i) {
        int n = text.length();
        if (i + 1 >= n) return -1;
        char kind = text.charAt(i + 1);
        if (kind == '[') {
            int j = i + 2;
            while (j < n && text.charAt(j) >= 0x30 && text.charAt(j) <= 0x3F) j++;
            int paramsEnd = j;
            while (j < n && text.charAt(j) >= 0x20 && text.charAt(j) <= 0x2F) j++;
            if (j >= n) return -1;
            char last = text.charAt(j);
            if (last < 0x40 || last > 0x7E) return j; // outside the grammar: what was read is dropped, this character is text
            csi(text.substring(i + 2, paramsEnd), j > paramsEnd, last);
            return j + 1;
        }
        if (kind == ']' || kind == 'P' || kind == '_' || kind == '^') { // OSC, DCS, PM, APC: titles and hyperlinks leave no trace
            for (int j = i + 2; j < n; j++) {
                char d = text.charAt(j);
                if (d == '\u0007') return j + 1;
                if (d == '\u001B') { if (j + 1 >= n) return -1; return text.charAt(j + 1) == '\\' ? j + 2 : j; }
            }
            return -1;
        }
        if (kind == '(' || kind == ')' || kind == '*' || kind == '+') return i + 2 < n ? i + 3 : -1;
        switch (kind) {
            case '7': savedRow = row; savedCol = col; break;
            case '8': row = savedRow; col = savedCol; break;
            case 'M': if (row == 0) shiftRows(0, 1, false); else row--; break;
            case 'D': lineFeed(); break;
            case 'E': col = 0; lineFeed(); break;
            case 'c': clearAll(); break;
            default: break;
        }
        return i + 2;
    }

    private static int arg(int[] p, int index, int fallback) { return index < p.length && p[index] > 0 ? p[index] : fallback; }

    private void csi(String params, boolean intermediate, char last) {
        if (intermediate) return;
        if (!params.isEmpty() && "<=>?".indexOf(params.charAt(0)) >= 0) {
            if (params.charAt(0) == '?' && (last == 'h' || last == 'l') && (params.equals("?1049") || params.equals("?1047") || params.equals("?47"))) { if (last == 'h') enterAlt(); else leaveAlt(); }
            return;
        }
        int[] p = new int[8];
        int count = 0, value = 0;
        boolean any = false;
        for (int k = 0; k <= params.length() && count < p.length; k++) {
            char d = k < params.length() ? params.charAt(k) : ';';
            if (d >= '0' && d <= '9') { value = Math.min(9999, value * 10 + (d - '0')); any = true; }
            else if (d == ';' || d == ':') { p[count++] = any ? value : 0; value = 0; any = false; }
        }
        int[] a = java.util.Arrays.copyOf(p, count);
        int n = arg(a, 0, 1);
        switch (last) {
            case 'H': case 'f': row = clamp(arg(a, 0, 1) - 1, GRID_ROWS); col = clamp(arg(a, 1, 1) - 1, GRID_COLS); break;
            case 'A': row = Math.max(0, row - n); break;
            case 'B': row = Math.min(GRID_ROWS - 1, row + n); break;
            case 'C': col = Math.min(GRID_COLS - 1, col + n); break;
            case 'D': col = Math.max(0, col - n); break;
            case 'E': col = 0; row = Math.min(GRID_ROWS - 1, row + n); break;
            case 'F': col = 0; row = Math.max(0, row - n); break;
            case 'G': col = clamp(n - 1, GRID_COLS); break;
            case 'd': row = clamp(n - 1, GRID_ROWS); break;
            case 'K': { int mode = arg(a, 0, 0); if (mode == 0) blank(row, col, GRID_COLS); else if (mode == 1) blank(row, 0, col + 1); else if (mode == 2) blank(row, 0, GRID_COLS); break; }
            case 'J': {
                int mode = arg(a, 0, 0);
                if (mode == 0) { blank(row, col, GRID_COLS); for (int r = row + 1; r < GRID_ROWS; r++) blank(r, 0, GRID_COLS); }
                else if (mode == 1) { for (int r = 0; r < row; r++) blank(r, 0, GRID_COLS); blank(row, 0, col + 1); }
                else if (mode == 2 || mode == 3) for (int r = 0; r < GRID_ROWS; r++) blank(r, 0, GRID_COLS);
                break;
            }
            case 'X': blank(row, col, Math.min(GRID_COLS, col + n)); break;
            case 'P': for (int c = col; c < GRID_COLS; c++) put(row, c, c + n < GRID_COLS ? cells[row][c + n] : ' '); break;
            case '@': for (int c = GRID_COLS - 1; c >= col; c--) put(row, c, c - n >= col ? cells[row][c - n] : ' '); break;
            case 'L': shiftRows(row, n, false); break;
            case 'M': shiftRows(row, n, true); break;
            case 'S': shiftRows(0, n, true); break;
            case 'T': shiftRows(0, n, false); break;
            case 's': savedRow = row; savedCol = col; break;
            case 'u': row = savedRow; col = savedCol; break;
            default: break; // colours (m), modes, reports, cursor shape ...: no change to the text
        }
    }

    private static int clamp(int v, int limit) { return Math.max(0, Math.min(limit - 1, v)); }

    private void put(int r, int c, char ch) {
        if (cells[r][c] != ch) { cells[r][c] = ch; dirty[r] = true; }
    }

    private void blank(int r, int from, int to) {
        for (int c = Math.max(0, from); c < Math.min(GRID_COLS, to); c++) put(r, c, ' ');
    }

    private void clearAll() {
        for (int r = 0; r < GRID_ROWS; r++) blank(r, 0, GRID_COLS);
        row = 0; col = 0;
    }

    private void lineFeed() {
        if (row == GRID_ROWS - 1) shiftRows(0, 1, true); else row++;
    }

    /** Moves whole rows (rows keep their facts and whether they still have to be read): up deletes n rows at `at`, down inserts n blank rows there. */
    private void shiftRows(int at, int n, boolean up) {
        n = Math.min(n, GRID_ROWS - at);
        if (up) { for (int r = at; r < GRID_ROWS; r++) { if (r + n < GRID_ROWS) copyRow(r + n, r); else blankRow(r); } }
        else { for (int r = GRID_ROWS - 1; r >= at; r--) { if (r - n >= at) copyRow(r - n, r); else blankRow(r); } }
    }

    private void copyRow(int from, int to) {
        System.arraycopy(cells[from], 0, cells[to], 0, GRID_COLS);
        dirty[to] = dirty[from]; linkRow[to] = linkRow[from]; rowTerms[to] = rowTerms[from]; rowHint[to] = rowHint[from]; rowCursor[to] = rowCursor[from];
        rowBox[to] = rowBox[from]; rowFocus[to] = rowFocus[from];
    }

    private void blankRow(int r) {
        java.util.Arrays.fill(cells[r], ' ');
        dirty[r] = false; linkRow[r] = false; rowTerms[r] = false; rowHint[r] = false; rowCursor[r] = false; rowBox[r] = 0; rowFocus[r] = null;
    }

    private String rowText(int r) {
        int end = GRID_COLS;
        while (end > 0 && cells[r][end - 1] == ' ') end--;
        return new String(cells[r], 0, end);
    }

    /**
     * Reads every row that changed since the last time, as rendered. The row the cursor is on may still be being written: its facts count now and it stays marked,
     * so it is read again when it changes or the cursor leaves (the line itself reaches the tail only then). Then the screen's current terms box, hint and focus line
     * are taken from the rows' facts, not from what was seen before.
     */
    private void refresh() {
        for (int r = 0; r < GRID_ROWS; r++) {
            if (!dirty[r]) continue;
            boolean open = r == row;
            scan(rowText(r), !open, r);
            if (!open) dirty[r] = false;
        }
        boolean onScreen = false, hint = false, cursor = false;
        char box = 0;
        String focus = null;
        for (int r = 0; r < GRID_ROWS; r++) {
            if (rowTerms[r]) onScreen = true;
            if (rowBox[r] != 0) { box = rowBox[r]; cursor = rowCursor[r]; }
            if (rowHint[r]) hint = true;
            if (rowFocus[r] != null) focus = rowFocus[r];
        }
        if (onScreen && !termsSeen) { termsSeen = true; version++; }
        if (box != termsBox || cursor != boxCursor || hint != toggleHint || !java.util.Objects.equals(focus, focusLine)) {
            termsBox = box; boxCursor = cursor; toggleHint = hint; focusLine = focus; version++;
        }
        if (termsBox == 'x') termsAccepted = false;
    }

    /** Forgets what the rows said about the terms screen (it was left, or its Enter was pressed): they count again only when a row changes. */
    private void forgetTermsRows() {
        for (int r = 0; r < GRID_ROWS; r++) { rowTerms[r] = false; rowHint[r] = false; rowCursor[r] = false; rowBox[r] = 0; }
    }

    private void scan(String raw, boolean complete, int r) {
        String s = raw.replaceAll("[\\p{Cntrl}\\u2500-\\u257F]", " ").trim();
        rowTerms[r] = false; rowHint[r] = false; rowCursor[r] = false; rowBox[r] = 0; rowFocus[r] = null;
        if (s.isEmpty()) { linkRow[r] = false; return; }
        String lower = s.toLowerCase(Locale.ROOT);
        boolean url = lower.contains(LINK_MARK) || lower.contains("://") || lower.contains("www.");
        boolean link = isLinkLine(lower) || (r > 0 && linkRow[r - 1] && s.indexOf(' ') < 0); // a wrapped rest of a link has no spaces
        linkRow[r] = link;
        if (!linkSeen && (lower.contains("antigravity.google.com/r") || lower.contains("?p=c%2f"))) linkSeen = true; // also on the row being written
        if (complete && TERMS_DIAG.matcher(s).find()) { // diagnostic only, never a fact
            String entry = link ? LINK_DROPPED : shown(s);
            termsLines.remove(entry);
            termsLines.addLast(entry);
            while (termsLines.size() > MAX_TERMS_LINES) termsLines.removeFirst();
        }
        if (complete) addTail(s, link);
        if (complete && (lower.contains("remote control") || lower.contains(LINK_MARK)) && distinct.size() < MAX_DISTINCT && distinct.add(s.hashCode())) { remoteLines++; version++; }
        boolean cursor = CURSOR.matcher(s).find();
        if (!url && !link && cursor) rowFocus[r] = focusShown(s);
        if (url) s = LINK.matcher(s).replaceAll(" "); // the facts of a line that holds a link are read from what is left of it; the link itself is dropped here
        if (!remoteOn && REMOTE_ON.matcher(s).find()) { remoteOn = true; version++; }
        if (!notEnabled && s.contains("Remote control is not enabled")) { notEnabled = true; version++; }
        if (hostname == null) { Matcher m = HOSTNAME.matcher(s); if (m.find()) { hostname = m.group(1); version++; } }
        if (cliVersion == null) { Matcher m = VERSION.matcher(s); if (m.find()) { cliVersion = m.group(1); version++; } }
        boolean account = false;
        if (accountLine == null) {
            Matcher m = ACCOUNT.matcher(s);
            if (m.find()) { String found = m.group().replaceAll("\\s+", " "); accountLine = found.length() > MAX_ACCOUNT ? found.substring(0, MAX_ACCOUNT) : found; account = true; version++; }
        }
        // A screen that mentions signing in or an account is the owner's, whatever else it holds (checked also while the old screen may be redrawn: that one held no such words).
        if (!otherOwner && !account && SIGNIN.matcher(s).find()) { otherOwner = true; version++; }
        boolean terms = !account && !url && TERMS.matcher(s).find();
        // The data-sharing line is the one that holds the box and "I agree to help improve" (agy wraps it: "Interactions data" is on the next line).
        Matcher box = BOX.matcher(s);
        boolean boxLine = !account && !url && box.find() && (lower.contains("help improve") || lower.contains("i agree") || lower.contains("interactions data"));
        boolean afterTerms = termsQuietUntil != 0 && System.nanoTime() - termsQuietUntil < 0; // the terms screen's redraw right after its Done is not the screen again
        if (!url && TOGGLE_HINT.matcher(s).find()) rowHint[r] = true;
        if (!afterTerms) {
            rowTerms[r] = terms || boxLine;
            if (boxLine) { rowBox[r] = Character.toLowerCase(box.group(1).charAt(0)); rowCursor[r] = cursor; }
        }
        if (!account && !link && s.length() <= 200 && PROMPT.matcher(s).find()) {
            boolean hint = ENTER_HINT.matcher(s).find();
            if (!hint && !terms && !otherOwner) { otherOwner = true; version++; } // a trust, y/n or accept question is a decision, not a page to pass
            String words = firstWords(s);
            if ((quietUntil == 0 || System.nanoTime() - quietUntil >= 0) && (promptSeen == null || !promptSeen.equals(words))) { promptSeen = words; promptPressable = hint; promptSeq++; version++; }
        }
    }

    /** The first eight words of a screen, 80 characters at most, a device code or a long token in them masked. */
    private static String firstWords(String s) {
        StringBuilder out = new StringBuilder();
        int words = 0;
        for (String word : s.split("\\s+")) {
            if (words == 8) break;
            if (word.contains("@")) word = "<email>";
            if (out.length() > 0) out.append(' ');
            out.append(word);
            words++;
        }
        String masked = mask(out.toString()); // a device code (also with punctuation around it) and a token-like run
        return masked.length() > MAX_PROMPT ? masked.substring(0, MAX_PROMPT) : masked;
    }

    /** A row that holds a link, in any form: the dashboard link or any other URL (a OAuth link, a device-code page). A wrapped one's other part has no spaces (scan). */
    private static boolean isLinkLine(String lower) {
        return lower.contains(LINK_MARK) || lower.contains("antigravity.google") || lower.contains("?p=c%2f") || lower.contains("://") || lower.contains("www.") || lower.contains("http");
    }

    /** A device code and a token-like run masked: what any recorded string goes through. */
    private static String mask(String s) {
        return LONG_RUN.matcher(CODE.matcher(s).replaceAll("<code>")).replaceAll("<token>");
    }

    /** A focus line: long token-like runs masked, 80 characters at most. */
    private static String focusShown(String s) {
        String masked = mask(s);
        return masked.length() > MAX_FOCUS ? masked.substring(0, MAX_FOCUS) : masked;
    }

    /** The line as screenTail() shows it: long token-like runs masked, 120 characters at most. */
    private static String shown(String s) {
        String masked = mask(s);
        return masked.length() > MAX_TAIL_LINE ? masked.substring(0, MAX_TAIL_LINE) : masked;
    }

    /** Keeps a finished row for the tail: distinct (a redrawn row moves to the end), a link row or the wrapped rest of one replaced by LINK_DROPPED. */
    private void addTail(String s, boolean link) {
        String entry = link ? LINK_DROPPED : shown(s);
        tail.remove(entry);
        tail.addLast(entry);
        while (tail.size() > TAIL_LINES) tail.removeFirst();
    }

    /** The row the cursor is on while it may still be being written, as the tail would show it, or null when it is blank, empty or could be a link's start. */
    private String openRowShown() {
        if (!dirty[row]) return null;
        String rest = rowText(row).replaceAll("[\\p{Cntrl}\\u2500-\\u257F]", " ").trim();
        String lower = rest.toLowerCase(Locale.ROOT);
        boolean wrapped = row > 0 && linkRow[row - 1] && rest.indexOf(' ') < 0;
        if (rest.isEmpty() || wrapped || isLinkLine(lower) || lower.contains("antigr") || lower.contains("/r/")) return null;
        return shown(rest);
    }

    /** The last 15 distinct changed rows of the screen, 120 characters at most, a link row replaced by "[link line dropped]", 24+ character token-like runs and device codes masked; the row being written too when it cannot be a link's start. */
    synchronized List<String> screenTail() {
        List<String> out = new ArrayList<>(tail);
        String open = openRowShown();
        if (open != null) { out.remove(open); out.add(open); }
        while (out.size() > TAIL_LINES) out.remove(0);
        return out;
    }

    /** Diagnostic only: the last 20 distinct lines that held a box or the words agree, terms or data, as shown by screenTail() (link lines dropped, tokens masked). */
    synchronized List<String> termsLines() {
        List<String> out = new ArrayList<>(termsLines);
        String open = openRowShown();
        if (open != null && TERMS_DIAG.matcher(open).find()) { out.remove(open); out.add(open); }
        while (out.size() > MAX_TERMS_LINES) out.remove(0);
        return out;
    }

    /** Counts output bytes as they are read (before any decoding), and when the last one came. */
    synchronized void bytesRead(int n) {
        if (n <= 0) return;
        bytesSeen += n;
        lastByteNanos = System.nanoTime();
    }

    synchronized long bytesSeen() { return bytesSeen; }
    /** Seconds since the last byte of output, or -1 when there has been none: a silent process is told from a TUI that redraws. */
    synchronized double lastOutputAgeSeconds() { return bytesSeen == 0 ? -1 : (System.nanoTime() - lastByteNanos) / 1e9; }

    synchronized String accountLine() { return accountLine; }
    synchronized boolean remoteOn() { return remoteOn; }
    synchronized String hostname() { return hostname; }
    synchronized boolean notEnabled() { return notEnabled; }
    synchronized String cliVersion() { return cliVersion; }
    synchronized int remoteLines() { return remoteLines; }
    /** The latest first-run screen's first words (a screen that waits for Enter, or a question); null until the first one and since the last Enter. Never answered here. */
    synchronized String promptSeen() { return promptSeen; }
    /** How many screens were seen: grows when a new one replaces or follows the latest (promptSeen is cleared at each Enter). */
    synchronized int promptSeq() { return promptSeq; }
    /** True while a screen is the owner's: a sign-in, an account or a decision, or the terms screen unless the runner confirmed the data-sharing box unticked (acceptTerms). */
    synchronized boolean needsOwner() { return otherOwner || (termsSeen && !termsAccepted); }
    /** True when the latest screen waits for Enter only and no screen of the session asked about signing in or a decision. */
    synchronized boolean canPressEnter() { return promptSeen != null && promptPressable && !needsOwner() && !remoteOn && !notEnabled; }
    /** The owner's choice of 8 December 2026: terms accepted with the data-sharing box unticked. True (and the terms screen is no longer the owner's) only while the box shows "[ ]". */
    synchronized boolean acceptTerms() {
        if (!termsSeen || termsBox != ' ' || otherOwner) return false;
        if (!termsAccepted) { termsAccepted = true; version++; }
        return true;
    }
    /**
     * True while the terms screen is shown with the box confirmed unticked (acceptTerms), the cursor is on Done or Confirm and nothing else asked for the owner:
     * Enter (Done, then at most one Confirm) may be written. Never while the box shows "[x]" or the cursor is anywhere else.
     */
    synchronized boolean canPressTermsEnter() {
        return termsSeen && termsAccepted && (termsBox == ' ' || (termsBox == 0 && termsEnters > 0)) && termsEnters < 2 && focusLine != null && BUTTON_FOCUS.matcher(focusLine).find() && !otherOwner && !remoteOn && !notEnabled;
    }
    /** True while the terms screen's box is ticked with the cursor on it and the hint "Toggle" was seen: the one Enter that unticks it (key `toggle`) may be written. */
    synchronized boolean canToggle() { return termsSeen && termsBox == 'x' && boxCursor && toggleHint && termsEnters == 0 && !otherOwner && !remoteOn && !notEnabled; }
    /** True once the box is confirmed unticked and the terms screen goes on (Done, then a Confirm): right and left may be written to move between the buttons. */
    synchronized boolean canMoveButtons() { return canMoveOnTerms() && termsAccepted; }
    /** True while the terms screen's box has been seen and no other screen is the owner's: space, tab, up and down may be written to move on it. */
    synchronized boolean canMoveOnTerms() { return termsSeen && (termsBox != 0 || termsEnters > 0) && termsEnters < 2 && !otherOwner && !remoteOn && !notEnabled; }
    synchronized boolean termsUnticked() { return termsSeen && termsAccepted; }
    /** The box as the parser last read it: "[x]", "[ ]" or null (no terms screen seen). */
    synchronized String termsBox() { return termsSeen && termsBox != 0 ? (termsBox == 'x' ? "[x]" : "[ ]") : null; }
    /** The item right after the cursor `>` on the focus row ("Previous", "Done", "Confirm" ...), or null. */
    synchronized String focusItem() {
        if (focusLine == null) return null;
        Matcher m = FOCUS_ITEM.matcher(focusLine);
        return m.find() ? m.group(1).trim() : null;
    }
    /** True once any row, finished or being written, held the dashboard link's prefix: the raw capture ends (a link split by escapes is not in the raw bytes whole). */
    synchronized boolean linkSeen() { return linkSeen; }
    synchronized boolean toggleHint() { return toggleHint; }
    synchronized boolean boxCursor() { return boxCursor; }

    /** The grid as rendered, for tests/AgyReplay.java: "row| text" of every non-blank row, a link row (or the wrapped rest of one) as the marker, device codes and token runs masked. */
    synchronized List<String> gridDump() {
        List<String> out = new ArrayList<>();
        for (int r = 0; r < GRID_ROWS; r++) {
            String text = rowText(r);
            if (text.trim().isEmpty()) continue;
            String lower = text.toLowerCase(Locale.ROOT);
            out.add(String.format(Locale.ROOT, "%02d| %s", r, isLinkLine(lower) || linkRow[r] ? LINK_DROPPED : mask(text)));
        }
        return out;
    }

    /** The cursor as "row,col" (0-based), for tests/AgyReplay.java. */
    synchronized String cursorPosition() { return row + "," + col; }

    /** The latest line that started with the cursor `>` (masked, 80 characters), or null. */
    synchronized String focusLine() { return focusLine; }
    /** Enter was written on Done or Confirm (canPressTermsEnter): the focus is forgotten until the next redraw; after the second the terms screen is over. */
    synchronized void termsEnterPressed() {
        promptSeen = null; promptPressable = false; quietUntil = System.nanoTime() + QUIET_NANOS;
        focusLine = null; termsEnters++; version++;
        java.util.Arrays.fill(rowFocus, null); // the focus counts again only when a row with the cursor is redrawn
        if (termsEnters >= 2) { termsQuietUntil = quietUntil; forgetTermsRows(); termsSeen = false; termsAccepted = false; termsBox = 0; boxCursor = false; toggleHint = false; termsEnters = 0; }
    }
    /** Enter was written: the screen is over; the next prompt line (the same words too) is a new screen once the old one's redraw has passed. */
    synchronized void enterPressed() {
        promptSeen = null; promptPressable = false; quietUntil = System.nanoTime() + QUIET_NANOS;
        if (termsSeen) termsQuietUntil = quietUntil;
        forgetTermsRows();
        termsSeen = false; termsAccepted = false; termsBox = 0; boxCursor = false; toggleHint = false; termsEnters = 0; version++;
    }
}
