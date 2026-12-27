package com.vokativ.phoneagent.authlab;

/** The terms screen of agy 1.5.25 in AgyRemoteScreen, on the workstation (owner's choice of 8 December 2026). Prints PASS or FAIL per check and ALL PASS. */
public final class AgyTermsCheck {
    static int failures;

    static final String HEAD = "Terms of Service & Data Use";
    static final String TICKED = "> [x] Yes, I agree to help improve Antigravity CLI by allowing";
    static final String OPEN = "> [ ] Yes, I agree to help improve Antigravity CLI by allowing";
    static final String PLAIN_OPEN = "  [ ] Yes, I agree to help improve Antigravity CLI by allowing";
    static final String WRAP = "Google to collect and use my Interactions data,";
    static final String BUTTONS = "[Previous]      [Done]";
    static final String HINT = "\u2191/\u2193 Navigate \u00b7 enter Toggle";

    static void feed(AgyRemoteScreen s, String... lines) {
        for (String line : lines) { String t = line + "\r\n"; s.feed(t.toCharArray(), t.length()); }
    }

    static String at(int row, int col) { return "\033[" + row + ";" + col + "H"; }

    static AgyRemoteScreen screen(String... lines) {
        AgyRemoteScreen s = new AgyRemoteScreen();
        feed(s, lines);
        return s;
    }

    static void check(String name, boolean ok) {
        if (!ok) failures++;
        System.out.println((ok ? "PASS " : "FAIL ") + name);
    }

    public static void main(String[] args) {
        // Right after the theme screen's Enter, the screen exactly as the tablet draws it.
        AgyRemoteScreen s = screen("Choose a theme", "Press Enter to continue");
        s.enterPressed();
        feed(s, HEAD, TICKED, WRAP, BUTTONS, HINT);
        check("ticked terms screen: owner's, box [x], cursor on it", s.needsOwner() && "[x]".equals(s.termsBox()) && TICKED.equals(s.focusLine()));
        check("toggle allowed on the ticked box with the cursor and the hint", s.canToggle());
        check("accept and Enter refused while ticked", !s.acceptTerms() && !s.canPressTermsEnter() && s.needsOwner());

        feed(s, OPEN);
        check("[ ] read: toggle refused now, accepted, owner's no more", !s.canToggle() && s.acceptTerms() && !s.needsOwner() && "[ ]".equals(s.termsBox()));
        check("Enter refused while the cursor is on the box", !s.canPressTermsEnter());
        feed(s, PLAIN_OPEN, ">  Previous");
        check("Enter refused with the cursor on Previous", !s.canPressTermsEnter() && ">  Previous".equals(s.focusLine()));
        for (String done : new String[] {"> Done", ">  Done", "> [Done]"}) {
            feed(s, done);
            check("Enter allowed with the cursor on '" + done + "'", s.canPressTermsEnter());
        }
        feed(s, TICKED);
        check("ticked again: Enter and owner's again", !s.canPressTermsEnter() && s.needsOwner());

        // Done, then a Confirm; after the second Enter the terms screen is over.
        s = screen(HEAD, OPEN, HINT);
        s.acceptTerms();
        feed(s, PLAIN_OPEN, "> Done");
        s.termsEnterPressed();
        check("after Done the focus is forgotten: Enter refused", !s.canPressTermsEnter() && s.focusLine() == null && !s.needsOwner());
        feed(s, "Confirm", ">  Confirm");
        check("Confirm with the cursor: Enter allowed once more", s.canPressTermsEnter());
        s.termsEnterPressed();
        check("after Confirm nothing more is allowed", !s.canPressTermsEnter() && !s.canMoveOnTerms() && !s.needsOwner());

        s = screen(HEAD, PLAIN_OPEN.replace("[ ]", "[x]"), WRAP, HINT);
        check("toggle refused with the cursor off the box", !s.canToggle());
        s = screen(HEAD, TICKED, WRAP, BUTTONS);
        check("toggle refused without the hint", !s.canToggle());
        s = screen(HEAD, TICKED, HINT, "Please sign in to continue");
        check("a sign-in screen stays the owner's: no toggle, no accept", !s.canToggle() && !s.acceptTerms() && s.needsOwner());

        s = screen("Choose a theme", "> [x] Dark");
        check("no terms screen: nothing allowed", !s.canToggle() && !s.canMoveOnTerms() && !s.acceptTerms() && s.termsBox() == null);

        s = screen("> antigravity.google.com/r/ABCDEFGHIJKLMNOPQRSTUVWXYZ", "> " + new String(new char[100]).replace((char) 0, (char) 65));
        check("focus line masked to 80 characters, never a link line", s.focusLine().length() <= 80 && !s.focusLine().contains("antigravity"));

        // The redraw of the terms screen right after the second Enter does not bring it back.
        s = screen(HEAD, OPEN, HINT);
        s.acceptTerms();
        feed(s, "> Done"); s.termsEnterPressed(); feed(s, "> Done"); s.termsEnterPressed();
        feed(s, HEAD, TICKED);
        check("redraw right after Confirm does not bring the terms screen back", !s.needsOwner() && !s.canToggle());

        // ---- the terminal grid: agy redraws only the cells that changed ----
        String esc = "\033";
        s = new AgyRemoteScreen();
        feed(s, esc + "[2J" + esc + "[H" + esc + "[?25l" + at(2, 1) + esc + "[1m" + HEAD + esc + "[0m");
        feed(s, at(4, 1) + TICKED, at(5, 3) + WRAP, at(7, 1) + "  Previous", at(8, 1) + "  Done", at(10, 1) + HINT);
        check("grid: terms screen drawn with absolute positions", "[x]".equals(s.termsBox()) && s.canToggle() && TICKED.equals(s.focusLine()));
        feed(s, at(4, 4) + esc + "[7m " + esc + "[27m"); // only the x cell of "> [x]" is rewritten
        check("grid: a partial redraw that writes ' ' over the x makes terms_box [ ]", "[ ]".equals(s.termsBox()) && !s.canToggle() && s.acceptTerms() && !s.needsOwner());
        feed(s, at(4, 1) + " ", at(8, 1) + ">"); // a focus move rewrites only the `>` cells
        check("grid: focus move: focus_line is the row with the > now", "> Done".equals(s.focusLine()) && s.canPressTermsEnter());
        feed(s, at(8, 1) + " ", at(7, 1) + ">");
        check("grid: focus moved up: Previous, Enter refused", "> Previous".equals(s.focusLine()) && !s.canPressTermsEnter());
        feed(s, at(4, 1) + esc + "[2K" + "  [x] Yes, I agree to help improve Antigravity CLI by allowing");
        check("grid: a row erased and rewritten ticked again", "[x]".equals(s.termsBox()) && s.needsOwner() && !s.canPressTermsEnter());
        feed(s, at(4, 1) + esc + "[K" + "> [x] Yes, I agree to help improve Antigravity CLI by allowing", at(4, 4) + " ");
        check("grid: back to [ ] and the box row has the cursor", "[ ]".equals(s.termsBox()) && s.acceptTerms());

        s = new AgyRemoteScreen();
        StringBuilder many = new StringBuilder();
        for (int i = 0; i < 80; i++) many.append("line ").append(i).append("\r\n");
        feed(s, many.toString(), "Remote control on", "Hostname: tablet-1");
        check("grid: scrolling keeps the latest rows", s.remoteOn() && "tablet-1".equals(s.hostname()) && s.screenTail().contains("Hostname: tablet-1"));
        s = new AgyRemoteScreen();
        String split = "Remote control o";
        s.feed(split.toCharArray(), split.length());
        String rest = "n" + esc + "[";
        s.feed(rest.toCharArray(), rest.length());
        String end = "1m\r\n";
        s.feed(end.toCharArray(), end.length());
        check("grid: a row and an escape split across reads", s.remoteOn());

        // ---- the buttons share one row; the focused one has the `>` before it (tablet, 8 December 2026) ----
        String previous = "  >  Previous       [Done]";
        s = screen(HEAD, OPEN, HINT);
        check("right/left refused before the box is confirmed [ ]", !s.canMoveButtons());
        s.acceptTerms();
        check("right/left allowed once the box is confirmed [ ]", s.canMoveButtons());
        feed(s, PLAIN_OPEN, previous);
        check("cursor before Previous: focus row, item Previous, Enter refused", ">  Previous       [Done]".equals(s.focusLine()) && "Previous".equals(s.focusItem()) && !s.canPressTermsEnter());
        feed(s, "    [Previous]      >  Done");
        check("cursor before Done in the same row: Enter allowed", "Done".equals(s.focusItem()) && s.canPressTermsEnter());
        feed(s, "    [Previous]      > [Done]");
        check("cursor before [Done]: Enter allowed", "Done".equals(s.focusItem()) && s.canPressTermsEnter());
        feed(s, previous);
        check("cursor back on Previous: Enter refused", "Previous".equals(s.focusItem()) && !s.canPressTermsEnter());
        s = screen(HEAD, TICKED, HINT);
        check("box row: a focus row without an item, never Done", s.focusItem() == null && !s.canPressTermsEnter());
        // The grid: the toggle rewrites the x and the focus moves by writing `>  Previous` over the button row (`ESC[25;3H> ESC[7m Previous ESC[m`).
        s = new AgyRemoteScreen();
        feed(s, esc + "[2J" + esc + "[H" + at(8, 1) + HEAD, at(14, 3) + "> [x] Yes, I agree to help improve Antigravity CLI by allowing", at(25, 5) + "[Previous]      [Done]", at(28, 24) + "Toggle");
        feed(s, at(14, 6) + " ]", "\r    " + at(25, 3) + "> " + esc + "[34;7m Previous " + esc + "[m" + at(28, 24) + "Confirm");
        check("grid: toggle then the focus on the buttons row, as agy writes it", "[ ]".equals(s.termsBox()) && "Previous".equals(s.focusItem()) && s.acceptTerms() && !s.canPressTermsEnter());

        // ---- prompt_seen: no link fragment, no wrapped rest of a link, no device code ----
        s = screen("Sign in at https://example.com/very/long/path", "wrapped/accept/rest-of-link?code=1", "Press Enter to continue");
        check("prompt: a wrapped link row with a PROMPT word never reaches prompt_seen", s.promptSeen() != null && s.promptSeen().startsWith("Press Enter") && !s.promptSeen().contains("wrapped"));
        s = screen("Press Enter after code ABCD-EFGH, then");
        check("prompt: a device code with punctuation is masked", s.promptSeen() != null && !s.promptSeen().contains("ABCD-EFGH") && s.promptSeen().contains("<code>"));
        s = screen("see antigravity.google/accept for more");
        check("prompt: a antigravity.google fragment never reaches prompt_seen", s.promptSeen() == null);

        s = new AgyRemoteScreen();
        String openLink = "see antigravity.google" + esc + "[1m.com/" + esc + "[mr/SECRET"; // split by escapes, no line break yet: the row is still being written
        s.feed(openLink.toCharArray(), openLink.length());
        check("linkSeen: a link split by escapes on the row being written is noticed", s.linkSeen());
        s = screen("Terms at https://antigravity.google/terms");
        check("linkSeen: the terms page is not the dashboard link", !s.linkSeen());

        // ---- leaving the alternate screen ends the terms state: no key is accepted after it ----
        s = new AgyRemoteScreen();
        feed(s, esc + "[?1049h", HEAD, OPEN, HINT);
        s.acceptTerms();
        check("terms state active on the alternate screen", s.canMoveButtons() && s.termsUnticked());
        String leave = esc + "[?1049l";
        s.feed(leave.toCharArray(), leave.length());
        check("after leaving the alternate screen no terms key is accepted", !s.canMoveButtons() && !s.canMoveOnTerms() && !s.canToggle() && !s.canPressTermsEnter() && !s.termsUnticked() && !s.needsOwner());

        // ---- agy's raw pty: a line feed keeps the column, the alternate screen is dropped on leaving and the main screen is back ----
        s = new AgyRemoteScreen();
        feed(s, "Remote control on".substring(0, 0) + "main screen row");
        String alt = esc + "[?1049h" + esc + "[2J" + esc + "[H" + "ab" + "\n" + "cd";
        s.feed(alt.toCharArray(), alt.length());
        boolean lineFeedKeepsColumn = s.gridDump().contains("00| ab") && s.gridDump().contains("01|   cd");
        check("raw: a bare line feed keeps the column", lineFeedKeepsColumn);
        String back = esc + "[?1049l";
        s.feed(back.toCharArray(), back.length());
        check("raw: leaving the alternate screen brings the main screen back and the terms facts go", s.gridDump().size() == 1 && s.gridDump().get(0).endsWith("main screen row") && s.termsBox() == null);

        // ---- nothing that could be a link, a wrapped link or a device code reaches a recorded list ----
        s = screen("Open https://accounts.google.com/o/oauth2/v2/auth?client_id=123456789 to continue", "> https://accounts.google.com/o/oauth2/device",
                   "Visit www.example.com/activate now", "Enter the code ABCD-EFGH at the page", "Token " + new String(new char[26]).replace((char) 0, 'q') + " end");
        String shown = String.join("\n", s.screenTail()) + "\n" + String.join("\n", s.termsLines()) + "\n" + s.focusLine();
        check("leak: a non-Google OAuth URL and a www. row are dropped", !shown.contains("accounts.google") && !shown.contains("example.com") && !shown.contains("oauth") && s.screenTail().contains("[link line dropped]") && s.focusLine() == null);
        check("leak: a device code and a 24+ run are masked", !shown.contains("ABCD-EFGH") && s.screenTail().contains("Enter the code <code> at the page") && !shown.contains("qqqqqqqq"));
        s = screen("Sign in at https://example.com/very/long/path?state=1", "wrappedrest/of?the=link&code=XYZ", "and more wrapped_rest", "A row with spaces");
        shown = String.join("\n", s.screenTail());
        check("leak: a URL wrapped across rows: the rest is dropped, the next row with spaces stays", !shown.contains("wrappedrest") && !shown.contains("example.com") && shown.contains("A row with spaces"));
        check("leak: terms_lines never holds a link", !String.join("\n", s.termsLines()).contains("example.com"));
        s = screen("Terms of Service at https://policies.example.com/terms", "continuation_of_url");
        check("leak: a link row that mentions terms is a marker in terms_lines", s.termsLines().contains("[link line dropped]") && !String.join("", s.termsLines()).contains("continuation"));

        System.out.println(failures == 0 ? "ALL PASS" : "FAILURES " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
