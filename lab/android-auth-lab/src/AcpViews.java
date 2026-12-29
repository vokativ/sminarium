package com.vokativ.phoneagent.authlab;

import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.InputType;
import android.text.method.ScrollingMovementMethod;
import android.text.style.BackgroundColorSpan;
import android.text.style.ForegroundColorSpan;
import android.text.style.StyleSpan;
import android.text.style.TypefaceSpan;
import android.text.style.UnderlineSpan;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewParent;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The views of a session and of the board: an agent's message as Markdown, the user's own, thoughts, tool calls with their diffs and text,
 * the plan, the permission and question cards. They are drawn from model objects and hold no sentence of their own: every word is in
 * {@link AcpWording}. Text is sp-sized and wraps (large text works), touch targets are at least 48 dp, and what a glance conveys by a colour
 * or a mark also has a word or a content description.
 */
final class AcpViews {
    /** What the cards ask the screen to do. */
    interface Actions {
        void choose(String requestId, String optionId);

        void answerForm(String requestId, String action, AcpElicit elicit, Map<String, String> input);

        /** Opens a supported URL-mode request's link in the system browser; the screen answers "accept" only once the browser has started. */
        void openLink(String requestId, AcpElicit elicit);

        void toggle(long itemId);

        /** Open a file of the session's work directory (a name relative to it) in the Files screen. */
        void openFile(String name);

        /** Takes a waiting prompt (by the JSON-RPC id the phone gave it) out of the host's queue. */
        void dequeue(String rpcId);

        /** Puts a message that was never sent back into the message box. */
        void reuse(String text);

        /** Opens a web address from an answer in the phone's browser (D62); an address the browser cannot take is told on the screen. */
        void openUrl(String url);

        /** Shows a long output of a tool call whole, or its first lines again. */
        void toggleFull(long itemId);

        /** A tap on a picture of the conversation: full screen, with the other pictures a swipe away. */
        void openImage(AcpTimeline.Image image);

        /** Touch and hold on a picture: the share sheet. */
        void shareImage(AcpTimeline.Image image);

        /**
         * The picture the host stored ({@code pba-media:}, at most 12 MiB) as a thumbnail, fetched off the main thread; {@code done} runs on the main thread
         * with the bitmap, or with null when the picture could not be got or shown: {@code absent} then says the host answered 404 (a host with no media route,
         * an older app or Linux mode, or a picture it no longer has), not that the connection failed.
         */
        void loadStoredPicture(AcpTimeline.Image image, PictureLoaded done);

    }

    /** The answer of {@link Actions#loadStoredPicture}. */
    interface PictureLoaded { void loaded(android.graphics.Bitmap bitmap, boolean absent); }

    private AcpViews() { }

    /**
     * A scroll view that takes at most half the screen's height: a long form or a card with a big diff must not push the message box off the
     * screen (the list above it keeps the rest).
     */
    static final class CappedScroll extends android.widget.ScrollView {
        CappedScroll(Context context) { super(context); }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int cap = getResources().getDisplayMetrics().heightPixels / 2;
            super.onMeasure(widthSpec, View.MeasureSpec.makeMeasureSpec(cap, View.MeasureSpec.AT_MOST));
        }
    }

    /** The id of the session on screen and its folder on the device (the snapshot's {@code work_dir}), for showing paths in the app's own words ({@link AcpPaths}, R4-07). */
    static String workId = "", workDir = "";

    /** A tool's path as one short line: relative to this task's folder when it is inside it, the app's workspace words for another place in the app's storage, else as it is. */
    static String shorten(String path) { return AcpPaths.inTask(path, workDir, workId); }

    /** Text from the agent with every path of the app's storage in the short form (a tool's title, command and output). */
    static String plain(String text) { return AcpPaths.rewrite(text, workDir, workId, false); }

    static String place(AcpTimeline.Location location) { return location.line > 0 ? shorten(location.path) + ":" + location.line : shorten(location.path); }

    /** Shows where a path of the app's storage really is: the words the screen uses for it, the full path on the device and a Copy button (R4-07: the real path stays one tap away). */
    static void showRealPath(final Context context, final String real, String shown) {
        String device = AcpApp.deviceName(context);
        android.app.AlertDialog.Builder dialog = new android.app.AlertDialog.Builder(context).setTitle(AcpWording.PATH_TITLE)
            .setMessage((shown == null || shown.isEmpty() ? "" : shown + "\n\n") + AcpWording.pathExplain(device) + "\n\n" + real)
            .setPositiveButton(AcpWording.PATH_COPY, new android.content.DialogInterface.OnClickListener() {
                @Override public void onClick(android.content.DialogInterface d, int which) { copy(context, real); }
            })
            .setNegativeButton(AcpWording.PATH_CLOSE, null);
        android.app.AlertDialog shownDialog = dialog.show();
        TextView message = (TextView) shownDialog.findViewById(android.R.id.message);
        if (message != null) message.setTextIsSelectable(true);
    }

    /** True if two texts say the same thing (ignoring a leading "$ " and white space): a card shows it once. */
    static boolean same(String a, String b) {
        return normal(a).equals(normal(b));
    }

    private static String normal(String text) {
        String t = text.trim();
        if (t.startsWith("$ ")) t = t.substring(2);
        return t.trim();
    }

    static int dp(Context context, int value) { return Ui.dp(context, value); }

    static GradientDrawable fill(Context context, int color, int radiusDp) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(context, radiusDp));
        return shape;
    }

    static LinearLayout panel(Context context, int color, int padDp) {
        LinearLayout box = Ui.column(context);
        box.setBackground(fill(context, color, Ui.RADIUS_BUTTON));
        int pad = dp(context, padDp);
        box.setPadding(pad, pad, pad, pad);
        return box;
    }

    static TextView mono(Context context, String text, int sp, int color) {
        TextView view = Ui.text(context, text, sp, color, false);
        view.setTypeface(Typeface.MONOSPACE);
        return view;
    }

    static void heading(View view) { view.setAccessibilityHeading(true); }

    static void copy(Context context, String text) {
        ClipboardManager clipboard = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE);
        if (clipboard != null) clipboard.setPrimaryClip(ClipData.newPlainText("", text));
    }

    // --- Markdown --------------------------------------------------------------------------------------------------------------

    /** An agent's text as Markdown blocks in one column. */
    static LinearLayout markdown(final Context context, String text) { return markdown(context, text, null); }

    /** An agent's text as Markdown blocks in one column; {@code links} (null: none) says which links in it open and what opening one does (D62). */
    static LinearLayout markdown(final Context context, String text, Links links) {
        LinearLayout column = Ui.column(context);
        updateMarkdown(context, column, new Shown(), text, links);
        return column;
    }

    /**
     * What a column of Markdown shows (its tag, for an answer that is still being written): the key of each block in order and the child it made (null:
     * none), so the next text keeps the children of the leading blocks that did not change and builds only the rest. A block's view is made from the
     * block alone (and the links, which a different {@link #signature} replaces), and its top margin from its place, so an equal key at the same index
     * gives the same child. The tail is what follows the Markdown in the same column (an answer's pictures and link chips), kept while its signature holds.
     */
    static final class Shown {
        final List<String> keys = new ArrayList<>();
        final List<View> views = new ArrayList<>();
        AcpMarkdown.Parsed parsed; // the text as last read, so the next read starts at its last complete block
        int children; // the Markdown's children, the first of the column
        String signature = "";
        int tail; // the children after them
        String tailSignature = "";
    }

    /**
     * Brings the first {@code shown.children} children of {@code column} up to {@code text}: the text is read from its last complete block on
     * ({@link AcpMarkdown#parsed}), and only the blocks from the first one that differs are made again, so an answer that grows by a few words rebuilds its last block, not all of them (a full rebuild on every
     * change cost 36 ms at 5 KB and 212 ms at 30 KB on the main thread of an emulator, 12 December 2026). Children after the Markdown are left in place.
     */
    static void updateMarkdown(Context context, LinearLayout column, Shown shown, String text, Links links) {
        shown.parsed = AcpMarkdown.parsed(text, shown.parsed);
        List<AcpMarkdown.Block> blocks = shown.parsed.blocks;
        int same = 0, kept = 0;
        List<String> keys = new ArrayList<>(blocks.size());
        for (AcpMarkdown.Block block : blocks) keys.add(AcpMarkdown.key(block));
        while (same < keys.size() && same < shown.keys.size() && keys.get(same).equals(shown.keys.get(same))) {
            if (shown.views.get(same) != null) kept++;
            same++;
        }
        if (shown.children > kept) column.removeViews(kept, shown.children - kept);
        shown.keys.subList(same, shown.keys.size()).clear();
        shown.views.subList(same, shown.views.size()).clear();
        int at = kept;
        for (int i = same; i < blocks.size(); i++) {
            AcpMarkdown.Block block = blocks.get(i);
            View view = blockView(context, block, links);
            shown.keys.add(keys.get(i));
            shown.views.add(view);
            if (view == null) continue;
            column.addView(view, at, Ui.wide(context, at == 0 ? 0 : block.type == AcpMarkdown.Type.LIST_ITEM ? 2 : 8));
            at++;
        }
        shown.children = at;
    }

    /** Which links of an answer open (a web address, a file of the work folder) and how; every other link is plain text. */
    interface Links {
        boolean opens(String url);

        void open(String url);
    }

    /** The text of a block in the view: links tappable when there are any (a text with links cannot also be selected: the two share one gesture), else selectable. */
    private static void fillText(TextView view, List<AcpMarkdown.Span> spans, Links links) {
        view.setText(spans(spans, links));
        boolean linked = false;
        if (spans != null) for (AcpMarkdown.Span span : spans) {
            if (span.link != null && links != null && links.opens(span.link)) linked = true;
            else if (!AcpPaths.find(span.text, workDir, workId, true).isEmpty()) linked = true; // a path in the workspace's words is tappable: the real path is one tap away
        }
        if (linked) view.setMovementMethod(android.text.method.LinkMovementMethod.getInstance());
        else view.setTextIsSelectable(true);
    }

    private static View blockView(final Context context, final AcpMarkdown.Block block, Links links) {
        switch (block.type) {
            case HEADING: {
                TextView view = Ui.text(context, "", block.level <= 1 ? 22 : block.level == 2 ? 20 : 18, Ui.TEXT, true);
                fillText(view, block.spans, links);
                heading(view);
                return view;
            }
            case LIST_ITEM: {
                LinearLayout row = new LinearLayout(context);
                row.setOrientation(LinearLayout.HORIZONTAL);
                row.setPadding(dp(context, 4 + block.level * 16), 0, 0, 0);
                TextView marker = Ui.text(context, block.marker, 16, Ui.TEXT, false);
                marker.setMinWidth(dp(context, 22));
                marker.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                row.addView(marker);
                TextView body = Ui.text(context, "", 16, Ui.TEXT, false);
                fillText(body, block.spans, links);
                row.addView(body, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
                return row;
            }
            case CODE: return codeBlock(context, block);
            case TABLE: return block.cells == null ? codeBlock(context, block) : tableView(context, block, links);
            case QUOTE: {
                LinearLayout row = new LinearLayout(context);
                row.setOrientation(LinearLayout.HORIZONTAL);
                View bar = new View(context);
                bar.setBackgroundColor(Ui.MUTED);
                row.addView(bar, new LinearLayout.LayoutParams(dp(context, 3), ViewGroup.LayoutParams.MATCH_PARENT));
                TextView body = Ui.text(context, "", 16, Ui.MUTED, false);
                fillText(body, block.spans, links);
                body.setPadding(dp(context, 10), 0, 0, 0);
                row.addView(body, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
                return row;
            }
            case RULE: {
                View line = new View(context);
                line.setBackgroundColor(Ui.DECORATIVE_BORDER);
                line.setMinimumHeight(dp(context, 1));
                line.setLayoutParams(new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(context, 1)));
                line.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                return line;
            }
            default: {
                TextView body = Ui.text(context, "", 16, Ui.TEXT, false);
                fillText(body, block.spans, links);
                return body;
            }
        }
    }

    private static View codeBlock(final Context context, final AcpMarkdown.Block block) {
        LinearLayout box = panel(context, Ui.CODE_BG, 8);
        if (block.type == AcpMarkdown.Type.CODE) {
            LinearLayout top = Ui.row(context);
            TextView language = Ui.text(context, block.language.isEmpty() ? AcpWording.CODE : block.language, 12, Ui.MUTED, false);
            top.addView(language, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            final Button copy = Ui.button(context, Ui.Kind.OUTLINE, AcpWording.COPY, null);
            copy.setTextSize(12);
            copy.setMinHeight(dp(context, 48));
            copy.setContentDescription(AcpWording.COPY_CODE);
            copy.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) { copy(context, block.raw); copy.setText(AcpWording.COPIED); }
            });
            top.addView(copy);
            box.addView(top);
        }
        HorizontalScrollView scroll = new HorizontalScrollView(context);
        scroll.setHorizontalScrollBarEnabled(true);
        TextView code = mono(context, block.raw, 13, Ui.TEXT);
        code.setTextIsSelectable(true);
        scroll.addView(code);
        box.addView(scroll);
        return box;
    }

    /**
     * A Markdown table as a grid: the header row on the table-header fill in bold, hairlines between rows and columns, 8 dp of padding, sp-sized wrapping
     * text aligned by column. A column is as wide as its longest cell up to 240 dp (longer text wraps); a table wider than the screen scrolls sideways.
     * Cells are selectable like other text. The hairlines are the 1 dp the border-coloured background shows between the cells.
     */
    /** A cell that is only a number: optional sign or currency mark, digits with separators, optional percent. */
    private static final java.util.regex.Pattern NUMBER_CELL = java.util.regex.Pattern.compile("[+\\-\u2212\u20ac$\u00a3]?\\s?[0-9][0-9.,\\u00a0 ]{0,24}%?");

    private static View tableView(Context context, AcpMarkdown.Block block, Links links) {
        int pad = dp(context, 8), line = dp(context, 1), widest = dp(context, 240);
        int columns = block.align.length;
        List<List<TextView>> grid = new ArrayList<>();
        int[] widths = new int[columns];
        for (int r = 0; r < block.cells.size(); r++) {
            List<TextView> row = new ArrayList<>();
            for (int c = 0; c < columns; c++) {
                TextView cell = Ui.text(context, "", Ui.SP_SECONDARY, Ui.TEXT, r == 0);
                fillText(cell, block.cells.get(r).get(c), links);
                cell.setGravity(block.align[c] == AcpMarkdown.RIGHT ? Gravity.END | Gravity.TOP : block.align[c] == AcpMarkdown.CENTER ? Gravity.CENTER_HORIZONTAL | Gravity.TOP : Gravity.START | Gravity.TOP);
                cell.setBackgroundColor(r == 0 ? Ui.TABLE_HEADER : Ui.SURFACE);
                cell.setPadding(pad, pad, pad, pad);
                int wanted = (int) Math.ceil(android.text.Layout.getDesiredWidth(cell.getText(), cell.getPaint())) + 2 * pad;
                widths[c] = Math.max(widths[c], Math.min(wanted, widest));
                row.add(cell);
            }
            grid.add(row);
        }
        for (int c = 0; c < columns; c++) { // a column of numbers reads best flush right, unless the author chose another alignment
            if (block.align[c] != AcpMarkdown.LEFT || grid.size() < 2) continue;
            boolean numbers = true, any = false;
            for (int r = 1; r < grid.size() && numbers; r++) {
                String text = grid.get(r).get(c).getText().toString().trim();
                if (text.isEmpty()) continue;
                any = true;
                numbers = NUMBER_CELL.matcher(text).matches();
            }
            if (!any || !numbers) continue;
            for (List<TextView> row : grid) row.get(c).setGravity(Gravity.END | Gravity.TOP);
        }
        LinearLayout table = Ui.column(context);
        table.setBackgroundColor(Ui.DECORATIVE_BORDER);
        table.setPadding(line, line, 0, 0);
        for (List<TextView> row : grid) {
            LinearLayout strip = new LinearLayout(context);
            strip.setOrientation(LinearLayout.HORIZONTAL);
            for (int c = 0; c < columns; c++) {
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(widths[c], ViewGroup.LayoutParams.MATCH_PARENT);
                params.rightMargin = line;
                strip.addView(row.get(c), params);
            }
            LinearLayout.LayoutParams below = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            below.bottomMargin = line;
            table.addView(strip, below);
        }
        HorizontalScrollView scroll = new HorizontalScrollView(context);
        scroll.setHorizontalScrollBarEnabled(true);
        scroll.setScreenReaderFocusable(true); // read as one table, row by row, in the order the cells were added
        scroll.addView(table);
        return scroll;
    }

    static SpannableStringBuilder spans(List<AcpMarkdown.Span> spans) { return spans(spans, null); }

    /** The spans as styled text. A link the screen opens ({@link Links#opens}) is underlined, coloured and tappable; any other link is plain text, so nothing that looks tappable does nothing. */
    static SpannableStringBuilder spans(List<AcpMarkdown.Span> spans, final Links links) {
        SpannableStringBuilder out = new SpannableStringBuilder();
        if (spans == null) return out;
        for (AcpMarkdown.Span span : spans) {
            int start = out.length();
            List<AcpPaths.Hit> paths = AcpPaths.find(span.text, workDir, workId, true); // a path of the app's storage is shown in the workspace's words, the real one a tap away (R4-07)
            int copied = 0;
            final List<int[]> pathRanges = new ArrayList<>();
            for (AcpPaths.Hit hit : paths) {
                out.append(span.text, copied, hit.start);
                pathRanges.add(new int[] {out.length(), out.length() + hit.shown.length()});
                out.append(hit.shown);
                copied = hit.end;
            }
            out.append(span.text, copied, span.text.length());
            int end = out.length();
            if (end == start) continue;
            boolean opensLink = span.link != null && links != null && links.opens(span.link);
            for (int i = 0; i < paths.size() && !opensLink; i++) {
                final String real = paths.get(i).real, shown = paths.get(i).shown;
                out.setSpan(new android.text.style.ClickableSpan() {
                    @Override public void onClick(View widget) { showRealPath(widget.getContext(), real, shown); }

                    @Override public void updateDrawState(android.text.TextPaint paint) {
                        paint.setColor(Ui.LINK);
                        paint.setUnderlineText(true);
                    }
                }, pathRanges.get(i)[0], pathRanges.get(i)[1], Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
            if (span.bold) out.setSpan(new StyleSpan(Typeface.BOLD), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            if (span.italic) out.setSpan(new StyleSpan(Typeface.ITALIC), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            if (span.code) {
                out.setSpan(new TypefaceSpan("monospace"), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new BackgroundColorSpan(Ui.CODE_BG), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
            if (span.link != null && links != null && links.opens(span.link)) {
                final String url = span.link;
                out.setSpan(new android.text.style.ClickableSpan() {
                    @Override public void onClick(View widget) { links.open(url); }

                    @Override public void updateDrawState(android.text.TextPaint paint) {
                        paint.setColor(Ui.LINK);
                        paint.setUnderlineText(true);
                    }
                }, start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
        }
        return out;
    }

    /** A small spinning ring for a wait (R2-32). Android's own animation: it stands still where the user turned animations off. */
    static android.widget.ProgressBar spinner(Context context, int sizeDp) {
        android.widget.ProgressBar bar = new android.widget.ProgressBar(context);
        bar.setIndeterminate(true);
        bar.setIndeterminateTintList(android.content.res.ColorStateList.valueOf(Ui.ACCENT));
        bar.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO); // the words beside it say what is going on
        bar.setLayoutParams(new LinearLayout.LayoutParams(dp(context, sizeDp), dp(context, sizeDp)));
        return bar;
    }

    /** A wait: the spinner and what is being waited for, one row (a live region, so a screen reader says it once). */
    static LinearLayout working(Context context, String text) {
        LinearLayout row = Ui.row(context);
        row.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams ring = new LinearLayout.LayoutParams(dp(context, 22), dp(context, 22));
        ring.rightMargin = dp(context, 10);
        row.addView(spinner(context, 22), ring);
        TextView words = Ui.text(context, text, 16, Ui.MUTED, false);
        words.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        row.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.setTag(words);
        return row;
    }

    /** The text view of a row made by {@link #working}. */
    static TextView workingText(View row) { return (TextView) row.getTag(); }

    /** A 48 dp tap target holding one line icon, with its words for a screen reader and a tooltip (the back arrow, a menu). */
    static View iconButton(Context context, Glyphs.Icon icon, String description, View.OnClickListener onClick) {
        LinearLayout box = Ui.row(context);
        box.setGravity(Gravity.CENTER);
        box.addView(Glyphs.icon(context, icon, Ui.TEXT));
        box.setMinimumWidth(dp(context, 48));
        box.setMinimumHeight(dp(context, 48));
        box.setBackground(Ui.ripple(context));
        box.setClickable(true);
        box.setFocusable(true);
        box.setContentDescription(description);
        box.setTooltipText(description);
        box.setOnClickListener(onClick);
        return box;
    }

    /** The height of the small buttons above the message box: slimmer than a 48 dp button (R4-16: "too bulky ... less high"); the box is the tap target and the row is 4 dp clear above and below it. */
    static final int CHIP_HEIGHT_DP = 40;

    /** A tonal chip with a line icon and a label ("Add photo"): the icon is decoration, the label is what is read. */
    static View iconLabelButton(Context context, Glyphs.Icon icon, String label, String description, View.OnClickListener onClick) {
        LinearLayout box = Ui.row(context);
        box.setGravity(Gravity.CENTER_VERTICAL);
        int pad = dp(context, 10);
        box.setPadding(pad, 0, pad + dp(context, 2), 0);
        box.setMinimumHeight(dp(context, CHIP_HEIGHT_DP));
        if (icon != null) box.addView(Glyphs.icon(context, icon, Ui.TEXT));
        TextView words = Ui.text(context, label, 13, Ui.TEXT, true);
        words.setPadding(icon == null ? 0 : dp(context, 6), 0, 0, 0);
        box.addView(words);
        box.setTag(words);
        box.setBackground(fill(context, Ui.SURFACE2, Ui.RADIUS_BUTTON));
        box.setClickable(true);
        box.setFocusable(true);
        box.setContentDescription(description);
        box.setOnClickListener(onClick);
        return box;
    }

    /** Changes what a chip made by {@link #iconLabelButton} says (and what a screen reader says). */
    static void setChip(View chip, String label, String description) {
        ((TextView) chip.getTag()).setText(label);
        chip.setContentDescription(description);
    }

    // --- the items of a session ---------------------------------------------------------------------------------------------------

    static android.widget.ImageView imageView(Context context, android.graphics.Bitmap bitmap, String description) {
        android.widget.ImageView picture = new android.widget.ImageView(context);
        picture.setImageBitmap(bitmap);
        picture.setAdjustViewBounds(true);
        picture.setMaxHeight(dp(context, 240));
        picture.setScaleType(android.widget.ImageView.ScaleType.FIT_START);
        picture.setContentDescription(description);
        picture.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return picture;
    }

    private static View agentImage(final Context context, long itemId, int index, final AcpTimeline.Image image, final Actions actions) {
        if (!image.data.isEmpty()) {
            android.graphics.Bitmap bitmap = thumb(itemId, index, image.data);
            if (bitmap != null) return tappable(imageView(context, bitmap, AcpWording.AGENT_IMAGE), image, actions);
        }
        if (image.stored() && image.bytes <= AcpImageActivity.MAX_FETCH) return new StoredPicture(context, image, actions);
        String label = image.stored() ? AcpWording.imageOnDevice(image.bytes, AcpApp.deviceName(context)) : AcpWording.IMAGE_NOT_SHOWN;
        return Ui.text(context, label, 13, Ui.MUTED, false);
    }

    /** A tap opens the picture full screen; touch and hold shares it. */
    private static View tappable(View picture, final AcpTimeline.Image image, final Actions actions) {
        picture.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { actions.openImage(image); } });
        picture.setOnLongClickListener(new View.OnLongClickListener() { @Override public boolean onLongClick(View view) { actions.shareImage(image); return true; } });
        return picture;
    }

    /**
     * A picture the host stored because it was large: a line of words until it is on screen, then the thumbnail, fetched once the card is visible (a
     * long conversation does not fetch its pictures all at once). When the picture cannot be got the words stay: "A picture (1.0 MB) is on the device." if the host has
     * no such picture to give (a 404: an older host, Linux mode), "Could not get the picture" if the connection failed.
     */
    /**
     * A stored picture, fetched once it is in view. It looks when it is attached, on every scroll and on every layout until the fetch starts: the list keeps
     * its rows attached while it changes (AcpSessionActivity.syncTimeline), so a row above that folds can bring the picture into view with no scroll.
     */
    private static final class StoredPicture extends android.widget.FrameLayout
        implements android.view.ViewTreeObserver.OnScrollChangedListener, android.view.ViewTreeObserver.OnGlobalLayoutListener {
        private final AcpTimeline.Image image;
        private final Actions actions;
        private boolean started;

        StoredPicture(Context context, AcpTimeline.Image image, Actions actions) {
            super(context);
            this.image = image;
            this.actions = actions;
            addView(Ui.text(context, AcpWording.imageLoading(AcpApp.deviceName(context)), 13, Ui.MUTED, false));
            setMinimumHeight(dp(context, 48));
        }

        @Override protected void onAttachedToWindow() {
            super.onAttachedToWindow();
            if (started) return;
            getViewTreeObserver().addOnScrollChangedListener(this);
            getViewTreeObserver().addOnGlobalLayoutListener(this);
            post(new Runnable() { @Override public void run() { onScrollChanged(); } });
        }

        @Override protected void onDetachedFromWindow() {
            stopLooking();
            super.onDetachedFromWindow();
        }

        private void stopLooking() {
            getViewTreeObserver().removeOnScrollChangedListener(this);
            getViewTreeObserver().removeOnGlobalLayoutListener(this);
        }

        @Override public void onGlobalLayout() { onScrollChanged(); }

        @Override public void onScrollChanged() {
            if (started || !isAttachedToWindow() || !getLocalVisibleRect(new android.graphics.Rect())) return;
            started = true;
            stopLooking();
            final Context context = getContext();
            actions.loadStoredPicture(image, new PictureLoaded() { @Override public void loaded(android.graphics.Bitmap bitmap, boolean absent) {
                if (!isAttachedToWindow() && getParent() == null) return;
                removeAllViews();
                if (bitmap == null) addView(Ui.text(context, absent ? AcpWording.imageOnDevice(image.bytes, AcpApp.deviceName(context)) : AcpWording.imageLoadFailed(AcpApp.deviceName(context)), 13, Ui.MUTED, false));
                else addView(tappable(imageView(context, bitmap, AcpWording.AGENT_IMAGE), image, actions));
            } });
        }
    }

    /**
     * An agent's message: its Markdown, then the pictures it sent, then the links it gave (a link into the work directory opens in Files). {@code previous}
     * (null: none) is the view this method made for the same item before: while the answer is written it is brought up to date and returned, so the list
     * keeps the same child and only the blocks that changed are made again.
     */
    static View agentMessage(Context context, AcpTimeline.Text item, final Actions actions, final String workDir, View previous) {
        String signature = workDir + "\0" + AcpViews.workDir + "\0" + workId; // what the links and paths of the blocks were made with
        LinearLayout box;
        Shown shown;
        if (previous instanceof LinearLayout && previous.getTag() instanceof Shown && ((Shown) previous.getTag()).signature.equals(signature)) {
            box = (LinearLayout) previous;
            shown = (Shown) box.getTag();
        } else {
            box = Ui.column(context);
            shown = new Shown();
            shown.signature = signature;
            box.setTag(shown);
        }
        updateMarkdown(context, box, shown, item.text.toString(), new Links() {
            @Override public boolean opens(String url) { return AcpLinks.kind(url, workDir) != AcpLinks.Kind.NONE; }

            @Override public void open(String url) { openLink(actions, url, workDir); }
        });
        StringBuilder tail = new StringBuilder(); // pictures and links are only ever added, and each is final once it is there
        for (AcpTimeline.Image image : item.images) tail.append(image.mime).append('\0').append(image.uri).append('\0').append(image.bytes).append('\0').append(image.data.hashCode()).append('\0');
        tail.append('|');
        for (String[] link : item.links) tail.append(link[0]).append('\0').append(link[1]).append('\0');
        if (shown.tail > 0 && tail.toString().equals(shown.tailSignature)) return box;
        if (shown.tail > 0) box.removeViews(shown.children, shown.tail);
        int before = box.getChildCount();
        for (int i = 0; i < item.images.size(); i++) {
            box.addView(agentImage(context, item.id, i, item.images.get(i), actions), Ui.wide(context, 8));
        }
        for (final String[] link : item.links) {
            final AcpLinks.Kind kind = AcpLinks.kind(link[1], workDir);
            Button chip = Ui.button(context, Ui.Kind.TONAL, AcpWording.linkLabel(plain(link[0]), kind == AcpLinks.Kind.WORK_FILE), new View.OnClickListener() {
                @Override public void onClick(View view) { openLink(actions, link[1], workDir); }
            });
            chip.setEnabled(kind != AcpLinks.Kind.NONE);
            chip.setAllCaps(false);
            box.addView(chip, Ui.wide(context, 6));
        }
        shown.tail = box.getChildCount() - before;
        shown.tailSignature = tail.toString();
        return box;
    }

    /** A web address goes to the phone's browser, a file of the work folder to the Files screen; nothing else is opened. */
    private static void openLink(Actions actions, String url, String workDir) {
        switch (AcpLinks.kind(url, workDir)) {
            case WEB: actions.openUrl(url); break;
            case WORK_FILE: actions.openFile(AcpDocs.relativeToWork(url, workDir)); break;
            default: break;
        }
    }

    /** The user's message. {@code position} is its place in the host's queue (1 = sent next) while it waits, else 0. */
    static View userMessage(Context context, final AcpTimeline.Text item, boolean mine, final Actions actions, int position) {
        LinearLayout box = panel(context, item.queued ? Ui.SURFACE : Ui.USER_BG, 10);
        if (item.queued) box.setBackground(fillStroke(context, Ui.SURFACE, Ui.ACCENT));
        String label = item.queued ? AcpWording.NEXT_UP + (position > 1 ? " \u00b7 " + position : "") : item.steering ? AcpWording.YOU_STEER : item.app ? AcpWording.YOU_IN_APP : mine ? AcpWording.YOU : AcpWording.ANOTHER_PHONE;
        TextView who = Ui.text(context, label, 12, item.queued ? Ui.ACCENT : Ui.MUTED, true);
        who.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO); // read once, as the start of the message
        box.addView(who);
        for (int i = 0; i < item.images.size(); i++) {
            android.graphics.Bitmap bitmap = thumb(item.id, i, item.images.get(i).data);
            if (bitmap == null) continue;
            android.widget.ImageView picture = new android.widget.ImageView(context);
            picture.setImageBitmap(bitmap);
            picture.setAdjustViewBounds(true);
            picture.setMaxHeight(dp(context, 200));
            picture.setScaleType(android.widget.ImageView.ScaleType.FIT_START);
            picture.setContentDescription(AcpWording.SENT_IMAGE);
            tappable(picture, item.images.get(i), actions);
            box.addView(picture, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        }
        for (String[] file : item.files) {
            TextView line = Ui.text(context, AcpWording.sentFile(file[0], file[1].isEmpty() ? -1 : Long.parseLong(file[1])), 14, Ui.TEXT, true);
            line.setBackground(fill(context, Ui.SURFACE, 8));
            int pad = dp(context, 8);
            line.setPadding(pad, pad, pad, pad);
            box.addView(line, Ui.wide(context, 4));
        }
        if (item.text.length() > 0) {
            TextView body = Ui.text(context, item.text.toString(), 16, Ui.TEXT, false);
            body.setTextIsSelectable(true);
            body.setContentDescription((item.app ? AcpWording.YOU_IN_APP : mine ? AcpWording.YOU : AcpWording.ANOTHER_PHONE) + ": " + item.text);
            box.addView(body, Ui.wide(context, 2));
        }
        if (item.queued) {
            Button remove = Ui.button(context, Ui.Kind.TEXT_ONLY, AcpWording.REMOVE_NEXT, new View.OnClickListener() { @Override public void onClick(View view) { actions.dequeue(item.rpcId); } });
            box.addView(remove, Ui.wide(context, 4));
        }
        if (!item.dropped.isEmpty()) {
            box.addView(Ui.text(context, AcpWording.droppedWhy(item.dropped, AcpApp.deviceName(context)), 13, Ui.MUTED, false), Ui.wide(context, 4));
            if (item.text.length() > 0 && !"dequeued".equals(item.dropped)) {
                box.addView(Ui.button(context, Ui.Kind.TONAL, AcpWording.PUT_BACK, new View.OnClickListener() { @Override public void onClick(View view) { actions.reuse(item.text.toString()); } }), Ui.wide(context, 2));
            }
        }
        if (item.steering) {
            String said = item.steerOutcome.isEmpty() ? AcpWording.STEER_SENDING : item.steerOutcome.equals("injected") ? AcpWording.STEER_INJECTED
                : item.steerOutcome.equals("promptRequired") ? AcpWording.steerLate(item.fallback) : AcpWording.STEER_FAILED;
            boolean bad = item.steerOutcome.equals("failed") || AcpSteering.FAILED.equals(item.fallback);
            box.addView(Ui.text(context, said, 13, bad ? Ui.BAD : Ui.MUTED, false), Ui.wide(context, 4));
            if (AcpSteering.FAILED.equals(item.fallback) && item.steerOutcome.equals("promptRequired")) {
                box.addView(Ui.button(context, Ui.Kind.TONAL, AcpWording.PUT_BACK, new View.OnClickListener() { @Override public void onClick(View view) { actions.reuse(item.text.toString()); } }), Ui.wide(context, 2));
            }
        }
        box.setContentDescription(null);
        return box;
    }

    private static final android.util.LruCache<String, android.graphics.Bitmap> THUMBS = new android.util.LruCache<>(16);

    /** A small copy of a picture the phone sent (the host's transcript holds the whole picture); null if the data is not a picture. */
    static android.graphics.Bitmap thumb(long itemId, int index, String base64) {
        // Item ids count from 1 in every timeline, so the id alone names a different picture in another session: the picture itself is part of the key.
        String key = itemId + ":" + index + ":" + base64.length() + ":" + base64.hashCode();
        android.graphics.Bitmap known = THUMBS.get(key);
        if (known != null) return known;
        try {
            byte[] data = android.util.Base64.decode(base64, android.util.Base64.DEFAULT);
            android.graphics.BitmapFactory.Options bounds = new android.graphics.BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            android.graphics.BitmapFactory.decodeByteArray(data, 0, data.length, bounds);
            android.graphics.BitmapFactory.Options options = new android.graphics.BitmapFactory.Options();
            options.inSampleSize = AcpImages.sampleSize(bounds.outWidth, bounds.outHeight, AcpImages.THUMB_EDGE * 2);
            android.graphics.Bitmap bitmap = android.graphics.BitmapFactory.decodeByteArray(data, 0, data.length, options);
            if (bitmap != null) THUMBS.put(key, bitmap);
            return bitmap;
        } catch (IllegalArgumentException | OutOfMemoryError broken) {
            return null;
        }
    }

    static View thought(Context context, AcpTimeline.Text item, final Actions actions, boolean expanded, boolean live) {
        final long id = item.id;
        LinearLayout box = Ui.column(context);
        Button head = Ui.button(context, Ui.Kind.TONAL, (expanded ? "\u25be " : "\u25b8 ") + (live ? AcpWording.THINKING : AcpWording.THOUGHT), new View.OnClickListener() {
            @Override public void onClick(View view) { actions.toggle(id); }
        });
        head.setBackground(null);
        head.setTextColor(Ui.MUTED);
        head.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        head.setContentDescription((expanded ? AcpWording.HIDE_THOUGHT : AcpWording.SHOW_THOUGHT));
        box.addView(head);
        if (expanded) {
            if (item.text.length() > 0 || item.images.isEmpty()) { // a thought that is only a picture has no empty line above it
                TextView body = Ui.text(context, item.text.toString(), 14, Ui.MUTED, false);
                body.setTypeface(body.getTypeface(), Typeface.ITALIC);
                body.setTextIsSelectable(true);
                body.setPadding(dp(context, 12), 0, 0, 0);
                box.addView(body);
            }
            for (int i = 0; i < item.images.size(); i++) { // the brokers spill agent_thought_chunk pictures too: show or say they are stored, as in a message
                box.addView(agentImage(context, item.id, i, item.images.get(i), actions), Ui.wide(context, 8));
            }
        }
        return box;
    }

    static int statusColor(String status) {
        switch (status) {
            case "completed": return Ui.GOOD;
            case "failed": return Ui.BAD;
            case "in_progress": return Ui.WORKING_WORD;
            default: return Ui.MUTED;
        }
    }

    /**
     * A tool call as one line (what it did, and how it ended: "Run: make · Finished"); a tap opens the details (command, places, diffs, output) and a
     * second tap on the line folds them again, as the "thought" block does (R2-31). {@code full}: the long outputs are shown whole, not their first or
     * last lines. The status is a word in its own colour, never a pill that looks like a button.
     */
    static View tool(Context context, AcpTimeline.Tool tool, final Actions actions, boolean expanded, boolean full) {
        final long id = tool.id;
        LinearLayout box = panel(context, Ui.TOOL_BG, 10); // a quiet row, as T3 Code's work log: the row is the 48 dp tap target and the box has no frame until it is open
        box.setBackground(expanded ? fillStroke(context, Ui.TOOL_BG, Ui.DECORATIVE_BORDER) : fill(context, Ui.TOOL_BG, 12));
        if (!expanded) box.setPadding(dp(context, 10), 0, dp(context, 10), 0);
        LinearLayout head = Ui.row(context);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setMinimumHeight(dp(context, 48));
        TextView arrow = Ui.text(context, expanded ? "\u25be" : "\u25b8", 14, Ui.MUTED, true);
        arrow.setPadding(0, 0, dp(context, 8), 0);
        arrow.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        head.addView(arrow);
        String kindWord = AcpWording.toolKind(tool.kind);
        TextView line = Ui.text(context, kindWord + (tool.title.isEmpty() ? "" : ": " + plain(tool.title)), 15, Ui.TEXT, true);
        line.setMaxLines(1);
        line.setEllipsize(android.text.TextUtils.TruncateAt.END);
        head.addView(line, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView status = Ui.text(context, AcpWording.toolStatus(tool.status), 13, statusColor(tool.status), true);
        status.setPadding(dp(context, 8), 0, 0, 0);
        head.addView(status);
        head.setClickable(true);
        head.setFocusable(true);
        head.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { actions.toggle(id); } });
        // One stop for all of it: "Run, Running: make. Show details."
        head.setContentDescription(AcpWording.toolFoldDescription(expanded, AcpWording.toolSummary(kindWord, AcpWording.toolStatus(tool.status), plain(tool.title))));
        line.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        status.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        box.addView(head);
        if (!expanded) return box;
        if (!tool.title.isEmpty()) {
            TextView titleView = Ui.text(context, plain(tool.title), 15, Ui.TEXT, false); // the whole title: the line above may cut it
            titleView.setTextIsSelectable(true);
            box.addView(titleView, Ui.wide(context, 4));
        }
        if (!tool.command.isEmpty() && !same(tool.command, tool.title)) {
            TextView command = mono(context, "$ " + plain(tool.command), 13, Ui.TEXT);
            command.setTextIsSelectable(true);
            box.addView(command, Ui.wide(context, 4));
        }
        for (final AcpTimeline.Location location : tool.locations) box.addView(placeView(context, location), Ui.wide(context, 2));
        int shownLines = 0, imageIndex = 0;
        boolean cut = false;
        for (AcpTimeline.Content content : tool.content) {
            if (content.type.equals("diff")) {
                box.addView(diff(context, content), Ui.wide(context, 6));
            } else if (content.type.equals("text")) {
                if (same(content.text, tool.title) || same(content.text, tool.command)) continue; // the card already says it
                String text = plain(content.text);
                String[] lines = text.split("\n", -1);
                if (!full && lines.length > AcpWording.TEXT_PREVIEW_LINES) {
                    StringBuilder head2 = new StringBuilder();
                    for (int i = 0; i < AcpWording.TEXT_PREVIEW_LINES; i++) { if (i > 0) head2.append('\n'); head2.append(lines[i]); }
                    text = head2.toString();
                    cut = true;
                }
                shownLines += lines.length;
                HorizontalScrollView scroll = new HorizontalScrollView(context);
                LinearLayout holder = panel(context, Ui.CODE_BG, 6);
                TextView body = mono(context, text, 12, Ui.TEXT);
                body.setTextIsSelectable(true);
                holder.addView(body);
                scroll.addView(holder);
                box.addView(scroll, Ui.wide(context, 6));
                if (lines.length > AcpWording.TEXT_PREVIEW_LINES && !full) box.addView(Ui.text(context, AcpWording.showingFirst(AcpWording.TEXT_PREVIEW_LINES, lines.length), 12, Ui.MUTED, false), Ui.wide(context, 2));
            } else if (content.type.equals("image")) {
                box.addView(agentImage(context, tool.id, 50 + imageIndex++, content.image, actions), Ui.wide(context, 6));
            } else if (content.type.equals("terminal")) {
                continue; // its output is below, from the update's _meta; the command is the card's title
            } else {
                box.addView(Ui.text(context, AcpWording.contentNotShown(content.text), 13, Ui.MUTED, false), Ui.wide(context, 4));
            }
        }
        if (tool.output.length() > 0 || tool.exit != AcpTimeline.NO_EXIT) {
            String text = plain(tool.output.toString());
            String[] lines = text.split("\n", -1);
            if (!full && lines.length > AcpWording.TEXT_PREVIEW_LINES) {
                StringBuilder tail = new StringBuilder(); // a command's last lines are the ones that matter
                for (int i = lines.length - AcpWording.TEXT_PREVIEW_LINES; i < lines.length; i++) { if (tail.length() > 0) tail.append('\n'); tail.append(lines[i]); }
                text = tail.toString();
                cut = true;
            }
            shownLines += lines.length;
            if (tool.outputCut) box.addView(Ui.text(context, AcpWording.OUTPUT_CUT, 12, Ui.MUTED, false), Ui.wide(context, 6));
            if (!text.isEmpty()) {
                HorizontalScrollView scroll = new HorizontalScrollView(context);
                LinearLayout holder = panel(context, Ui.CODE_BG, 6);
                TextView body = mono(context, text, 12, Ui.TEXT);
                body.setTextIsSelectable(true);
                body.setContentDescription(AcpWording.outputOf(text));
                holder.addView(body);
                scroll.addView(holder);
                box.addView(scroll, Ui.wide(context, 6));
                if (lines.length > AcpWording.TEXT_PREVIEW_LINES && !full) box.addView(Ui.text(context, AcpWording.showingLast(AcpWording.TEXT_PREVIEW_LINES, lines.length), 12, Ui.MUTED, false), Ui.wide(context, 2)); // R4-17: a cut output says it is cut
            }
            if (tool.exit != AcpTimeline.NO_EXIT) box.addView(Ui.text(context, AcpWording.exitLine(tool.exit), 12, tool.exit == 0 ? Ui.MUTED : Ui.BAD, false), Ui.wide(context, 2));
        }
        if (cut || (full && shownLines > AcpWording.TEXT_PREVIEW_LINES)) {
            box.addView(Ui.button(context, Ui.Kind.TONAL, cut ? AcpWording.showAllLines(shownLines) : AcpWording.SHOW_LESS, new View.OnClickListener() {
                @Override public void onClick(View view) { actions.toggleFull(id); }
            }), Ui.wide(context, 4));
        }
        return box;
    }

    /** A location relative to the task's folder; a tap shows where it really is on the device (R4-07), and the spoken description names the place in the app's words. */
    static View placeView(final Context context, final AcpTimeline.Location location) {
        final TextView view = mono(context, place(location), 12, Ui.MUTED);
        final String real = location.path;
        view.setContentDescription(AcpPaths.describe(real, workDir, workId) == null ? real : AcpPaths.describe(real, workDir, workId));
        view.setMinHeight(dp(context, 32));
        view.setGravity(Gravity.CENTER_VERTICAL);
        view.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) { showRealPath(context, real, AcpPaths.describe(real, workDir, workId)); } });
        return view;
    }

    static GradientDrawable fillStroke(Context context, int color, int stroke) {
        GradientDrawable shape = fill(context, color, 12);
        shape.setStroke(Math.max(1, dp(context, 1)), stroke);
        return shape;
    }

    static View diff(Context context, AcpTimeline.Content content) {
        LinearLayout box = Ui.column(context);
        int[] counts = AcpDiff.counts(content.oldText, content.newText);
        TextView path = mono(context, content.path, 12, Ui.TEXT);
        path.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        path.setContentDescription(AcpWording.diffSummary(shorten(content.path), counts[0], counts[1]));
        path.setText(shorten(content.path));
        final String realPath = content.path;
        path.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) { showRealPath(v.getContext(), realPath, AcpPaths.describe(realPath, workDir, workId)); } });
        box.addView(path);
        box.addView(Ui.text(context, AcpWording.diffCounts(counts[0], counts[1]), 12, Ui.MUTED, false));
        HorizontalScrollView scroll = new HorizontalScrollView(context);
        LinearLayout lines = Ui.column(context);
        List<AcpDiff.Line> all = AcpDiff.changes(content.oldText, content.newText);
        int shown = 0;
        for (AcpDiff.Line line : all) {
            if (shown++ >= AcpWording.DIFF_MAX_LINES) {
                lines.addView(Ui.text(context, AcpWording.diffMore(all.size() - AcpWording.DIFF_MAX_LINES), 12, Ui.MUTED, false));
                break;
            }
            TextView row;
            if (line.kind == AcpDiff.GAP) {
                row = mono(context, "\u22ef " + AcpWording.diffGap(line.text), 12, Ui.MUTED);
            } else {
                row = mono(context, line.kind + " " + line.text, 12, Ui.TEXT);
                if (line.kind == AcpDiff.ADDED) row.setBackgroundColor(Ui.ADD_BG);
                if (line.kind == AcpDiff.REMOVED) row.setBackgroundColor(Ui.DEL_BG);
                row.setContentDescription(AcpWording.diffLine(line.kind, line.text));
            }
            lines.addView(row);
        }
        scroll.addView(lines);
        box.addView(scroll, Ui.wide(context, 2));
        return box;
    }

    static View plan(Context context, AcpTimeline.Plan plan) {
        LinearLayout box = panel(context, Ui.TOOL_BG, 10);
        box.setBackground(fillStroke(context, Ui.TOOL_BG, Ui.DECORATIVE_BORDER));
        TextView title = Ui.text(context, AcpWording.PLAN, 14, Ui.TEXT, true);
        heading(title);
        box.addView(title);
        for (AcpTimeline.PlanEntry entry : plan.entries) {
            String text = plain(entry.content);
            TextView line = Ui.text(context, planMark(entry.status) + " " + text, 15, "completed".equals(entry.status) ? Ui.MUTED : Ui.TEXT, "in_progress".equals(entry.status));
            line.setContentDescription(AcpWording.planEntry(entry.status, text));
            box.addView(line, Ui.wide(context, 4));
        }
        return box;
    }

    static String planMark(String status) {
        switch (status) {
            case "completed": return "\u2713";
            case "in_progress": return "\u25d0";
            default: return "\u25cb";
        }
    }

    /** The agent tidying its memory: a line with the state, and the summary it kept behind a tap. */
    static View compaction(Context context, final AcpTimeline.Compaction item, final Actions actions, boolean expanded) {
        LinearLayout box = panel(context, Ui.TOOL_BG, 10);
        box.setBackground(fillStroke(context, Ui.TOOL_BG, Ui.DECORATIVE_BORDER));
        TextView head = Ui.text(context, AcpWording.compactionLine(item.status, item.error), 14, "failed".equals(item.status) ? Ui.BAD : Ui.TEXT, true);
        box.addView(head);
        if (item.summary.length() > 0) {
            Button toggle = Ui.button(context, Ui.Kind.TONAL, expanded ? AcpWording.HIDE_SUMMARY : AcpWording.SHOW_SUMMARY, new View.OnClickListener() {
                @Override public void onClick(View view) { actions.toggle(item.id); }
            });
            box.addView(toggle, Ui.wide(context, 4));
            if (expanded) {
                TextView body = Ui.text(context, item.summary.toString(), 14, Ui.MUTED, false);
                body.setTextIsSelectable(true);
                box.addView(body, Ui.wide(context, 4));
            }
        }
        return box;
    }

    /** A notice from the agent: its title in bold with a severity word, and its description under it. */
    static View notice(Context context, String severity, String title, String description) {
        LinearLayout box = panel(context, "error".equals(severity) ? Ui.DIDNT_TINT : "warning".equals(severity) ? Ui.NEEDS_TINT : Ui.TOOL_BG, 10);
        TextView head = Ui.text(context, AcpWording.noticeTitle(severity, title), 14, "error".equals(severity) ? Ui.DIDNT_WORD : "warning".equals(severity) ? Ui.NEEDS_WORD : Ui.TEXT, true);
        head.setTextIsSelectable(true);
        box.addView(head);
        if (!description.isEmpty()) {
            TextView body = Ui.text(context, description, 13, Ui.TEXT, false);
            body.setTextIsSelectable(true);
            box.addView(body, Ui.wide(context, 2));
        }
        return box;
    }

    /** A failed turn: one plain sentence, and the agent's own text behind a "Show details" tap (it can be raw JSON). */
    static View errorNote(Context context, String words, String raw) {
        LinearLayout box = new LinearLayout(context);
        box.setOrientation(LinearLayout.VERTICAL);
        box.addView(note(context, words, Ui.BAD));
        if (raw == null || raw.trim().isEmpty() || raw.trim().equals(words)) return box;
        final TextView toggle = Ui.text(context, AcpWording.ERROR_DETAILS, 14, Ui.ACCENT, true);
        final TextView details = Ui.text(context, raw, 13, Ui.MUTED, false);
        details.setTextIsSelectable(true);
        details.setVisibility(View.GONE);
        toggle.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View v) {
            boolean show = details.getVisibility() != View.VISIBLE;
            details.setVisibility(show ? View.VISIBLE : View.GONE);
            toggle.setText(show ? AcpWording.ERROR_DETAILS_HIDE : AcpWording.ERROR_DETAILS);
        } });
        box.addView(toggle);
        box.addView(details);
        return box;
    }

    static View note(Context context, String text, int color) {
        TextView view = Ui.text(context, text, 14, color, false);
        view.setTypeface(view.getTypeface(), Typeface.ITALIC);
        view.setTextIsSelectable(true);
        return view;
    }

    // --- the cards that need the user -----------------------------------------------------------------------------------------------

    /**
     * The command a permission asks about, as the second thing on the card (R6-33): a small label, then the command in small mono type, cut to two lines
     * with "Show all" under it when it is longer. The task's own folder is already in the app's words ({@link #plain}), so a long path does not bury it.
     */
    static View exactCommand(final Context context, final String command) {
        LinearLayout box = Ui.column(context);
        box.addView(Ui.text(context, AcpWording.PERMISSION_EXACT, 12, Ui.MUTED, false));
        final TextView text = mono(context, "$ " + command, 12, Ui.TEXT);
        text.setTextIsSelectable(true);
        text.setMaxLines(2);
        text.setEllipsize(android.text.TextUtils.TruncateAt.END);
        box.addView(text);
        final boolean[] all = { false };
        final Button more = Ui.button(context, Ui.Kind.TEXT_ONLY, AcpWording.PERMISSION_EXACT_MORE, null);
        more.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                all[0] = !all[0];
                text.setMaxLines(all[0] ? Integer.MAX_VALUE : 2);
                text.setEllipsize(all[0] ? null : android.text.TextUtils.TruncateAt.END);
                more.setText(all[0] ? AcpWording.PERMISSION_EXACT_LESS : AcpWording.PERMISSION_EXACT_MORE);
            }
        });
        more.setVisibility(command.indexOf('\n') >= 0 || command.length() > 40 ? View.VISIBLE : View.GONE);
        text.post(new Runnable() { @Override public void run() { // the real test: the two lines as drawn cut something off (any font size, any newlines)
            android.text.Layout layout = text.getLayout();
            boolean cut = layout != null && (layout.getLineCount() > 2 || layout.getEllipsisCount(Math.max(0, layout.getLineCount() - 1)) > 0);
            if (cut || all[0]) more.setVisibility(View.VISIBLE);
        } });
        box.addView(more);
        return box;
    }

    static View permissionCard(Context context, final AcpTimeline.Request request, AcpPermission permission, final Actions actions, boolean busy, String message) {
        LinearLayout box = panel(context, Ui.NEEDS_TINT, 14);
        box.setBackground(fillStroke(context, Ui.NEEDS_TINT, Ui.NEEDS_WORD));
        TextView title = Ui.text(context, AcpWording.PERMISSION_TITLE, 14, Ui.NEEDS_WORD, true);
        heading(title);
        box.addView(title);
        box.addView(Ui.text(context, permission.sentence(), 18, Ui.TEXT, true), Ui.wide(context, 4)); // the plain sentence first (R6-33); the agent's own title and the exact command follow, smaller
        String shownTitle = permission.title.isEmpty() ? "" : plain(permission.title);
        boolean titleAdds = !shownTitle.isEmpty() && !same(shownTitle, permission.sentence()) && !same(permission.title, permission.command); // the agent's own purpose ("Run tests")
        if (!permission.command.isEmpty()) { // always the exact command when there is one; a title equal to it is not shown twice (review of #147)
            if (titleAdds) {
                TextView said = Ui.text(context, shownTitle, 13, Ui.MUTED, false);
                said.setTextIsSelectable(true);
                box.addView(said, Ui.wide(context, 4));
            }
            box.addView(exactCommand(context, permission.command), Ui.wide(context, 6)); // as the broker sent it (already redacted): the "exact" command is not rewritten
        } else if (titleAdds) {
            TextView said = Ui.text(context, shownTitle, 13, Ui.MUTED, false);
            said.setTextIsSelectable(true);
            box.addView(said, Ui.wide(context, 4));
        }
        for (AcpTimeline.Location location : permission.locations) box.addView(placeView(context, location), Ui.wide(context, 2));
        for (AcpTimeline.Content content : permission.content) {
            if (content.type.equals("diff")) box.addView(diff(context, content), Ui.wide(context, 6));
            else if (content.type.equals("text")) {
                if (same(content.text, permission.title) || same(content.text, permission.command)) continue;
                TextView body = mono(context, content.text.length() > 600 ? content.text.substring(0, 600) + "\u2026" : content.text, 12, Ui.TEXT);
                body.setBackground(fill(context, Ui.CODE_BG, 8));
                body.setPadding(dp(context, 6), dp(context, 6), dp(context, 6), dp(context, 6));
                box.addView(body, Ui.wide(context, 6));
            }
        }
        if (!permission.answerable()) {
            box.addView(Ui.text(context, AcpWording.PERMISSION_NO_CHOICES, 15, Ui.BAD, false), Ui.wide(context, 8));
            return box;
        }
        for (final AcpPermission.Option option : permission.options) {
            Button button = Ui.button(context, option.weight() == AcpPermission.Weight.PRIMARY ? Ui.Kind.PRIMARY : Ui.Kind.TONAL, option.label(), new View.OnClickListener() {
                @Override public void onClick(View view) { actions.choose(request.requestId, option.id); }
            });
            button.setEnabled(!busy);
            button.setContentDescription(AcpWording.optionDescription(option));
            box.addView(button, Ui.wide(context, 8));
            String hint = AcpWording.optionHint(option);
            if (!hint.isEmpty()) {
                TextView note = Ui.text(context, hint, 12, Ui.MUTED, false);
                note.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO); // the button's own description carries it
                box.addView(note, Ui.wide(context, 0));
            }
        }
        if (message != null && !message.isEmpty()) box.addView(Ui.text(context, message, 14, Ui.BAD, false), Ui.wide(context, 6));
        return box;
    }

    /** The values the user typed into a form: read on the tap that sends it. */
    static final class FormReader {
        final Map<String, android.view.View> inputs = new HashMap<>();

        Map<String, String> read() {
            Map<String, String> out = new HashMap<>();
            for (Map.Entry<String, View> entry : inputs.entrySet()) {
                View view = entry.getValue();
                if (view instanceof RadioGroup) {
                    RadioGroup group = (RadioGroup) view;
                    int checked = group.getCheckedRadioButtonId();
                    RadioButton button = checked < 0 ? null : (RadioButton) group.findViewById(checked);
                    out.put(entry.getKey(), button == null || button.getTag() == null ? "" : String.valueOf(button.getTag()));
                } else if (view instanceof LinearLayout && "multi".equals(view.getTag())) {
                    StringBuilder picked = new StringBuilder();
                    LinearLayout list = (LinearLayout) view;
                    for (int i = 0; i < list.getChildCount(); i++) {
                        CheckBox box = (CheckBox) list.getChildAt(i);
                        if (box.isChecked()) picked.append(picked.length() > 0 ? "\n" : "").append(box.getTag());
                    }
                    out.put(entry.getKey(), picked.toString());
                } else if (view instanceof CheckBox) {
                    out.put(entry.getKey(), ((CheckBox) view).isChecked() ? "true" : "false");
                } else if (view instanceof EditText) {
                    out.put(entry.getKey(), ((EditText) view).getText().toString());
                }
            }
            return out;
        }
    }

    static View elicitationCard(Context context, final AcpTimeline.Request request, final AcpElicit elicit, final Actions actions, boolean busy, String message, Map<String, String> draft, final FormReader reader) {
        LinearLayout box = panel(context, Ui.NEEDS_TINT, 14);
        box.setBackground(fillStroke(context, Ui.NEEDS_TINT, Ui.NEEDS_WORD));
        TextView title = Ui.text(context, AcpWording.QUESTION_TITLE, 14, Ui.NEEDS_WORD, true);
        heading(title);
        box.addView(title);
        if (!elicit.message.isEmpty()) {
            TextView ask = Ui.text(context, elicit.message, 17, Ui.TEXT, true);
            ask.setTextIsSelectable(true);
            box.addView(ask, Ui.wide(context, 4));
        }
        if (elicit.link && elicit.supported) {
            TextView host = Ui.text(context, elicit.host, 17, Ui.TEXT, true);
            box.addView(host, Ui.wide(context, 8));
            TextView address = Ui.text(context, elicit.url, 13, Ui.MUTED, false); // plain text, selectable to copy: never a clickable link
            address.setTextIsSelectable(true);
            box.addView(address, Ui.wide(context, 2));
            if (elicit.punycode) box.addView(Ui.text(context, AcpWording.LINK_PUNYCODE, 14, Ui.BAD, false), Ui.wide(context, 6));
            box.addView(Ui.text(context, AcpWording.LINK_HINT, 12, Ui.MUTED, false), Ui.wide(context, 6));
            Button open = Ui.button(context, Ui.Kind.PRIMARY, AcpWording.LINK_OPEN, new View.OnClickListener() {
                @Override public void onClick(View view) { actions.openLink(request.requestId, elicit); }
            });
            open.setEnabled(!busy);
            box.addView(open, Ui.wide(context, 12));
            Button decline = Ui.button(context, Ui.Kind.TEXT_ONLY, AcpWording.DECLINE, new View.OnClickListener() {
                @Override public void onClick(View view) { actions.answerForm(request.requestId, "decline", elicit, new HashMap<String, String>()); }
            });
            decline.setEnabled(!busy);
            box.addView(decline, Ui.wide(context, 6));
            if (message != null && !message.isEmpty()) box.addView(Ui.text(context, message, 14, Ui.BAD, false), Ui.wide(context, 6));
            return box;
        }
        if (!elicit.supported) {
            String why = !elicit.link ? AcpWording.QUESTION_UNSUPPORTED : "url:redacted".equals(elicit.why) ? AcpWording.LINK_ALTERED : AcpWording.LINK_UNSUPPORTED;
            box.addView(Ui.text(context, why, 15, Ui.TEXT, false), Ui.wide(context, 8));
            Button decline = Ui.button(context, Ui.Kind.TEXT_ONLY, AcpWording.DECLINE, new View.OnClickListener() {
                @Override public void onClick(View view) { actions.answerForm(request.requestId, "decline", elicit, new HashMap<String, String>()); }
            });
            decline.setEnabled(!busy);
            box.addView(decline, Ui.wide(context, 8));
            box.addView(Ui.text(context, AcpWording.DECLINE_HINT, 12, Ui.MUTED, false));
            if (message != null && !message.isEmpty()) box.addView(Ui.text(context, message, 14, Ui.BAD, false), Ui.wide(context, 6));
            return box;
        }
        for (AcpElicit.Field field : elicit.fields) {
            String label = field.title + (field.required ? "" : " " + AcpWording.OPTIONAL);
            TextView name = Ui.text(context, label, 14, Ui.TEXT, true);
            box.addView(name, Ui.wide(context, 10));
            if (!field.description.isEmpty()) box.addView(Ui.text(context, field.description, 13, Ui.MUTED, false));
            String saved = draft == null ? null : draft.get(field.name);
            View input;
            switch (field.type) {
                case YES_NO: {
                    CheckBox check = new CheckBox(context);
                    check.setText(AcpWording.YES);
                    check.setChecked(saved != null ? "true".equals(saved) : Boolean.TRUE.equals(field.defaultValue));
                    check.setMinHeight(dp(context, 48));
                    input = check;
                    break;
                }
                case MULTI: {
                    LinearLayout list = Ui.column(context);
                    list.setTag("multi");
                    List<String> chosen = new ArrayList<>();
                    if (saved != null) { for (String one : saved.split("\n")) chosen.add(one); }
                    else for (Object one : AcpValues.list(field.defaultValue)) if (one instanceof String) chosen.add((String) one);
                    for (int i = 0; i < field.values.size(); i++) {
                        CheckBox each = new CheckBox(context);
                        each.setText(field.labels.get(i));
                        each.setTag(field.values.get(i));
                        each.setMinHeight(dp(context, 48));
                        each.setChecked(chosen.contains(field.values.get(i)));
                        list.addView(each);
                    }
                    input = list;
                    break;
                }
                case CHOICE: {
                    RadioGroup group = new RadioGroup(context);
                    String current = saved != null ? saved : field.defaultValue instanceof String ? (String) field.defaultValue : "";
                    for (int i = 0; i < field.values.size(); i++) {
                        RadioButton button = new RadioButton(context);
                        button.setText(field.labels.get(i));
                        button.setTag(field.values.get(i));
                        button.setId(View.generateViewId());
                        button.setMinHeight(dp(context, 48));
                        group.addView(button);
                        if (field.values.get(i).equals(current)) group.check(button.getId());
                    }
                    input = group;
                    break;
                }
                default: {
                    EditText edit = new EditText(context);
                    edit.setText(saved != null ? saved : field.defaultValue == null ? "" : String.valueOf(field.defaultValue));
                    edit.setMinHeight(dp(context, 48));
                    edit.setContentDescription(field.title);
                    if (field.type == AcpElicit.Type.NUMBER) edit.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL | InputType.TYPE_NUMBER_FLAG_SIGNED);
                    else if (field.type == AcpElicit.Type.INTEGER) edit.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_SIGNED);
                    else edit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
                    input = edit;
                }
            }
            reader.inputs.put(field.name, input);
            box.addView(input, Ui.wide(context, 2));
        }
        Button send = Ui.button(context, Ui.Kind.PRIMARY, AcpWording.SEND_ANSWER, new View.OnClickListener() {
            @Override public void onClick(View view) { actions.answerForm(request.requestId, "accept", elicit, reader.read()); }
        });
        send.setEnabled(!busy);
        box.addView(send, Ui.wide(context, 12));
        Button decline = Ui.button(context, Ui.Kind.TEXT_ONLY, AcpWording.DECLINE, new View.OnClickListener() {
            @Override public void onClick(View view) { actions.answerForm(request.requestId, "decline", elicit, new HashMap<String, String>()); }
        });
        decline.setEnabled(!busy);
        box.addView(decline, Ui.wide(context, 6));
        if (message != null && !message.isEmpty()) box.addView(Ui.text(context, message, 14, Ui.BAD, false), Ui.wide(context, 6));
        return box;
    }

    /**
     * A request that has been answered (or lost), as one quiet line in the session. A permission is always folded to what happened ("Allowed once \u25b8"); the
     * command it was about opens on a tap and folds again (owner, 27 November 2026, after many approvals in a row). A
     * question is folded the same way only when its text is long or has several lines; a short one stays a single line.
     */
    static View requestRecord(Context context, AcpTimeline.Request request, AcpPermission permission, AcpElicit elicit, String ourClient, final Actions actions, boolean expanded) {
        String command = permission == null ? "" : permission.command; // exactly what was approved, as the pending card shows it
        String title = permission == null ? "" : plain(permission.title);
        String what = request.isPermission() ? (command.isEmpty() ? title : command) : (elicit == null ? "" : elicit.message); // the command the card showed, else the tool's title
        boolean mine = request.by.isEmpty() || request.by.equals(ourClient);
        String outcome = request.outcome;
        AcpPermission.Option chosen = null;
        if (permission != null) for (AcpPermission.Option option : permission.options) if (option.id.equals(outcome)) { chosen = option; outcome = option.label(); } // the host records the option's id
        String resolution = request.resolution == null ? "" : request.resolution;
        boolean permissionAsked = request.isPermission();
        if (what.isEmpty() || !permissionAsked && what.indexOf('\n') < 0 && what.length() <= AcpWording.RECORD_SHORT) {
            return note(context, AcpWording.requestRecord(permissionAsked, resolution, mine, what, outcome, chosen), Ui.MUTED);
        }
        final long id = request.id;
        String head = AcpWording.requestHead(permissionAsked, resolution, mine, outcome, chosen);
        LinearLayout box = Ui.column(context);
        Button line = Ui.button(context, Ui.Kind.TONAL, (expanded ? "\u25be " : "\u25b8 ") + head, new View.OnClickListener() {
            @Override public void onClick(View view) { actions.toggle(id); }
        });
        line.setBackground(null);
        line.setMaxLines(1);
        line.setEllipsize(android.text.TextUtils.TruncateAt.END);
        line.setTextColor(Ui.MUTED);
        line.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        line.setContentDescription(AcpWording.toolFoldDescription(expanded, head));
        box.addView(line);
        if (expanded) {
            if (permissionAsked && !title.isEmpty() && !command.isEmpty() && !same(title, command)) box.addView(expandedBody(context, title, false)); // "bash" above the command it ran
            box.addView(expandedBody(context, what, permissionAsked));
        }
        return box;
    }

    private static View expandedBody(Context context, String text, boolean command) {
        TextView body = command ? mono(context, text, 12, Ui.MUTED) : Ui.text(context, text, 14, Ui.MUTED, false);
        body.setTextIsSelectable(true);
        body.setPadding(dp(context, 12), 0, 0, 0);
        return body;
    }

    /** A small coloured dot with a spoken meaning, for the board's gutter. */
    static View dot(Context context, int color, String description, boolean ring) {
        View view = new View(context);
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        if (ring) { shape.setColor(Color.TRANSPARENT); shape.setStroke(dp(context, 2), color); } else shape.setColor(color);
        view.setBackground(shape);
        view.setContentDescription(description);
        view.setLayoutParams(new LinearLayout.LayoutParams(dp(context, 12), dp(context, 12)));
        return view;
    }

    static List<View> children(ViewGroup group) {
        List<View> out = new ArrayList<>();
        for (int i = 0; i < group.getChildCount(); i++) out.add(group.getChildAt(i));
        return out;
    }

    // --- bottom sheet chrome & effort pills (D94) ---------------------------------------------------------------------------------

    interface EffortPick { void pick(String value, int stopIndex, boolean isAuto); }

    /**
     * Scroll container for bottom sheets. Its height is capped to a percentage of the window, then further to the space the parent actually
     * leaves after the header above and the footer below, so the pinned footer stays on screen in short landscape and split-screen windows.
     * Only a parent that gives no bound (UNSPECIFIED) falls back to an estimate: the display height less reserveDp for what surrounds it.
     */
    static final class SheetScroll extends android.widget.ScrollView {
        private final int maxPercent;
        private final int reserveDp;

        SheetScroll(Context context, int maxPercent) {
            this(context, maxPercent, 0);
        }

        SheetScroll(Context context, int maxPercent, int reserveDp) {
            super(context);
            this.maxPercent = maxPercent;
            this.reserveDp = reserveDp;
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int h = getResources().getDisplayMetrics().heightPixels;
            int cap = (h * maxPercent) / 100;
            int specMode = View.MeasureSpec.getMode(heightSpec);
            if (specMode == View.MeasureSpec.UNSPECIFIED) {
                if (reserveDp > 0) cap = Math.min(cap, Math.max(0, h - dp(getContext(), reserveDp)));
            } else {
                // The parent already took off its own padding, the siblings above and this view's margins; subtract the footer siblings below.
                int left = View.MeasureSpec.getSize(heightSpec);
                ViewParent p = getParent();
                if (p instanceof ViewGroup) {
                    ViewGroup parent = (ViewGroup) p;
                    int own = parent.indexOfChild(this);
                    int ownMargins = horizontalMargins(getLayoutParams());
                    for (int i = own + 1; i < parent.getChildCount(); i++) {
                        View sibling = parent.getChildAt(i);
                        if (sibling.getVisibility() == View.GONE) continue;
                        ViewGroup.LayoutParams lp = sibling.getLayoutParams();
                        // As the parent will measure it: its own width, margins and explicit height, with room for the height it wants.
                        int widthFor = ViewGroup.getChildMeasureSpec(widthSpec, horizontalMargins(lp) - ownMargins, lp.width);
                        int heightFor = ViewGroup.getChildMeasureSpec(View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED), 0, lp.height);
                        sibling.measure(widthFor, heightFor);
                        int verticalMargins = lp instanceof ViewGroup.MarginLayoutParams ? ((ViewGroup.MarginLayoutParams) lp).topMargin + ((ViewGroup.MarginLayoutParams) lp).bottomMargin : 0;
                        left -= sibling.getMeasuredHeight() + verticalMargins;
                    }
                }
                cap = Math.min(cap, Math.max(0, left));
            }
            super.onMeasure(widthSpec, View.MeasureSpec.makeMeasureSpec(cap, View.MeasureSpec.AT_MOST));
        }
    }

    private static int horizontalMargins(ViewGroup.LayoutParams lp) {
        return lp instanceof ViewGroup.MarginLayoutParams ? ((ViewGroup.MarginLayoutParams) lp).leftMargin + ((ViewGroup.MarginLayoutParams) lp).rightMargin : 0;
    }

    static GradientDrawable fillStroke(Context context, int fill, int strokeColor, int radiusDp, int strokeDp) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(fill);
        shape.setCornerRadius(dp(context, radiusDp));
        if (strokeDp > 0) shape.setStroke(dp(context, strokeDp), strokeColor);
        return shape;
    }

    static GradientDrawable sheetSurface(Context context) {
        float r = dp(context, 22);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Ui.SURFACE);
        shape.setCornerRadii(new float[] { r, r, r, r, 0f, 0f, 0f, 0f });
        shape.setStroke(dp(context, 2), Ui.BORDER_STRONG);
        return shape;
    }

    static View sheetGrabber(Context context) {
        LinearLayout wrap = Ui.column(context);
        wrap.setGravity(Gravity.CENTER_HORIZONTAL);
        wrap.setPadding(0, dp(context, 2), 0, dp(context, 8));
        wrap.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        View pill = new View(context);
        pill.setBackground(fill(context, Ui.DECORATIVE_BORDER, 4));
        wrap.addView(pill, new LinearLayout.LayoutParams(dp(context, 36), dp(context, 4)));
        return wrap;
    }

    static View sheetCloseButton(Context context, String description, View.OnClickListener onClick) {
        Button close = new Button(context);
        close.setText("\u2715");
        close.setTextSize(16);
        close.setTextColor(Ui.TEXT);
        close.setTypeface(Typeface.DEFAULT_BOLD);
        close.setAllCaps(false);
        close.setStateListAnimator(null);
        close.setMinWidth(dp(context, Ui.TARGET));
        close.setMinimumWidth(dp(context, Ui.TARGET));
        close.setMinHeight(dp(context, Ui.TARGET));
        close.setMinimumHeight(dp(context, Ui.TARGET));
        close.setPadding(0, 0, 0, 0);
        close.setBackground(fill(context, Ui.SURFACE2, 24));
        close.setContentDescription(description);
        close.setTooltipText(description);
        close.setOnClickListener(onClick);
        return close;
    }

    static android.app.Dialog showBottomSheet(android.app.Activity activity, View card, final int baseBottomPadPx) {
        card.setForceDarkAllowed(false);
        card.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override public android.view.WindowInsets onApplyWindowInsets(View v, android.view.WindowInsets insets) {
                int bottomInset = insets.getInsets(android.view.WindowInsets.Type.systemBars() | android.view.WindowInsets.Type.displayCutout()).bottom;
                v.setPadding(v.getPaddingLeft(), v.getPaddingTop(), v.getPaddingRight(), baseBottomPadPx + bottomInset);
                return insets;
            }
        });
        android.app.Dialog dialog = new android.app.Dialog(activity);
        dialog.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE);
        dialog.setContentView(card);
        dialog.setCanceledOnTouchOutside(true);
        if (dialog.getWindow() != null) {
            android.view.Window window = dialog.getWindow();
            window.setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(Color.TRANSPARENT));
            window.setDimAmount(0.36f);
            window.setGravity(Gravity.BOTTOM);
            window.getDecorView().setPadding(0, 0, 0, 0);
            int width = Math.min(activity.getResources().getDisplayMetrics().widthPixels, dp(activity, 560));
            window.setLayout(width, ViewGroup.LayoutParams.WRAP_CONTENT);
        }
        dialog.show();
        card.requestApplyInsets();
        return dialog;
    }

    /** Builds the selectable 48 dp Effort stop buttons (Default + teal-ramped stops) shared between bottom sheets. */
    static View effortPills(final Context context, final AcpThinking levels, final int initialIndex, final boolean initialAuto,
            final boolean enabled, final EffortPick onPick) {
        final LinearLayout track = Ui.row(context);
        track.setGravity(Gravity.CENTER_VERTICAL);
        final int[] curIdx = { initialIndex };
        final boolean[] curAuto = { initialAuto };
        final Runnable[] restyle = new Runnable[1];

        class StopSpec {
            final TextView btn;
            final boolean isAuto;
            final int index;
            StopSpec(TextView btn, boolean isAuto, int index) { this.btn = btn; this.isAuto = isAuto; this.index = index; }
        }
        final List<StopSpec> specs = new ArrayList<>();

        restyle[0] = new Runnable() {
            @Override public void run() {
                for (StopSpec s : specs) {
                    boolean active = s.isAuto ? curAuto[0] : (!curAuto[0] && s.index == curIdx[0]);
                    s.btn.setSelected(active);
                    if (!enabled) {
                        s.btn.setBackground(fillStroke(context, active ? Ui.DECORATIVE_BORDER : Ui.SURFACE2, Ui.DECORATIVE_BORDER, 10, 1));
                        s.btn.setTextColor(Ui.DISABLED_INK);
                        continue;
                    }
                    if (!active) {
                        s.btn.setBackground(fillStroke(context, Ui.SURFACE, Ui.BORDER_STRONG, 10, 1));
                        s.btn.setTextColor(Ui.TEXT);
                        s.btn.setTypeface(Typeface.DEFAULT);
                    } else if (s.isAuto) {
                        s.btn.setBackground(fillStroke(context, Ui.TEXT, Ui.TEXT, 10, 2));
                        s.btn.setTextColor(Ui.ON_ACCENT);
                        s.btn.setTypeface(Typeface.DEFAULT_BOLD);
                    } else {
                        int fill = ThinkingViews.ramp(levels.fraction(s.index));
                        s.btn.setBackground(fillStroke(context, fill, Ui.TEXT, 10, 2));
                        s.btn.setTextColor(Color.luminance(fill) > 0.34f ? Ui.TEXT : Ui.ON_ACCENT);
                        s.btn.setTypeface(Typeface.DEFAULT_BOLD);
                    }
                }
            }
        };

        boolean tight = levels.levels.size() + (levels.auto != null ? 1 : 0) >= 6;
        if (levels.auto != null) {
            TextView pill = buildStopView(context, levels.auto.name,
                AcpWording.thinkingDefaultDescription(levels.label, curAuto[0]), enabled, tight);
            final StopSpec spec = new StopSpec(pill, true, -1);
            specs.add(spec);
            if (enabled) pill.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) {
                    curAuto[0] = true; curIdx[0] = -1;
                    restyle[0].run();
                    if (onPick != null) onPick.pick(levels.auto.value, -1, true);
                }
            });
            LinearLayout.LayoutParams lp = tight
                ? new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                : new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            lp.rightMargin = dp(context, 4);
            track.addView(pill, lp);
        }
        int totalStops = levels.levels.size();
        for (int i = 0; i < totalStops; i++) {
            final int idx = i;
            String shortLabel = levels.shortName(i, tight);
            String desc = AcpWording.thinkingDescription(levels.label, levels.longName(i), i + 1, totalStops);
            TextView pill = buildStopView(context, shortLabel, desc, enabled, tight);
            specs.add(new StopSpec(pill, false, i));
            if (enabled) pill.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) {
                    curAuto[0] = false; curIdx[0] = idx;
                    restyle[0].run();
                    if (onPick != null) onPick.pick(levels.value(idx), idx, false);
                }
            });
            LinearLayout.LayoutParams lp = tight
                ? new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                : new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            if (i + 1 < totalStops) lp.rightMargin = dp(context, 4);
            track.addView(pill, lp);
        }
        restyle[0].run();
        if (!tight) return track;
        HorizontalScrollView scroll = new HorizontalScrollView(context);
        scroll.setHorizontalScrollBarEnabled(false);
        scroll.addView(track, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return scroll;
    }

    private static TextView buildStopView(Context context, String label, String desc, boolean enabled, boolean tight) {
        TextView view = Ui.text(context, label, 13, enabled ? Ui.TEXT : Ui.DISABLED_INK, false);
        view.setGravity(Gravity.CENTER);
        view.setSingleLine(true);
        view.setEllipsize(android.text.TextUtils.TruncateAt.END);
        int minPx = dp(context, Ui.TARGET);
        view.setMinWidth(minPx);
        view.setMinimumWidth(minPx);
        view.setMinHeight(minPx);
        view.setMinimumHeight(minPx);
        int hPad = dp(context, tight ? 10 : 4);
        view.setPadding(hPad, 0, hPad, 0);
        view.setContentDescription(desc);
        view.setClickable(enabled);
        view.setFocusable(true);
        return view;
    }
}
