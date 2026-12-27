package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.List;

/**
 * The "Changed this turn" line under "\u2713 Finished" and the same chips on the Files screen (design 24 November 2026 section 2.2): one chip per file the
 * agent changed that the phone can open (at most {@link AcpPointed#CHANGED_LINE}), each a tap away from the file; "+N more" goes to the Files screen.
 * The word is "changed", not "made": a modification time also moves for a copy or a generator. The caller lists the files (the host's list route
 * with {@code changed_since}) and picks them with {@link AcpPointed#changed}; this class only draws them.
 */
final class AcpChangedLine {
    /** What a tap does. */
    interface Listener {
        void open(AcpFolders.Item item);

        /** "+N more" and "All files": the Files screen. */
        void more();
    }

    private AcpChangedLine() { }

    /** The whole line: the label, the chips and "+N more" when there are more; null when there is nothing to show. */
    static View line(Context context, AcpPointed.Changed changed, Listener listener) {
        if (changed.shown.isEmpty()) return null;
        LinearLayout column = Ui.column(context);
        TextView label = Ui.text(context, AcpFilesWording.CHANGED_LINE_LABEL, Ui.SP_SECONDARY, Ui.MUTED, true);
        column.addView(label);
        column.addView(chips(context, changed, listener));
        return column;
    }

    /** The chips only, wrapped onto as many lines as the width needs, with "+N more" last when the host has more. */
    static ViewGroup chips(Context context, AcpPointed.Changed changed, final Listener listener) {
        Flow flow = new Flow(context);
        for (final AcpFolders.Item item : changed.shown) flow.addView(chip(context, item, listener));
        if (changed.more > 0) {
            TextView more = Ui.text(context, AcpFilesWording.changedMore(changed.more), Ui.SP_SECONDARY, Ui.LINK, true);
            more.setGravity(Gravity.CENTER_VERTICAL);
            more.setMinHeight(Ui.dp(context, Ui.TARGET));
            more.setPadding(Ui.dp(context, 8), 0, Ui.dp(context, 8), 0);
            more.setContentDescription(AcpFilesWording.CHANGED_ALL);
            more.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { listener.more(); } });
            flow.addView(more);
        }
        return flow;
    }

    private static View chip(Context context, final AcpFolders.Item item, final Listener listener) {
        LinearLayout chip = Ui.row(context);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(Ui.SURFACE2);
        shape.setCornerRadius(Ui.dp(context, 14));
        chip.setBackground(new android.graphics.drawable.InsetDrawable(shape, 0, Ui.dp(context, 6), 0, Ui.dp(context, 6)));
        chip.setMinimumHeight(Ui.dp(context, Ui.TARGET));
        int pad = Ui.dp(context, 10);
        chip.setPadding(pad, 0, pad, 0);
        TextView tag = Ui.text(context, tagOf(item.name), 10, Color.WHITE, true);
        GradientDrawable tagShape = new GradientDrawable();
        tagShape.setColor(tint(item.name));
        tagShape.setCornerRadius(Ui.dp(context, 4));
        tag.setBackground(tagShape);
        tag.setPadding(Ui.dp(context, 4), Ui.dp(context, 1), Ui.dp(context, 4), Ui.dp(context, 1));
        chip.addView(tag);
        TextView name = Ui.text(context, AcpFileTypes.cleanName(item.name), Ui.SP_SECONDARY, Ui.TEXT, false);
        name.setSingleLine(true);
        name.setEllipsize(android.text.TextUtils.TruncateAt.MIDDLE);
        name.setMaxWidth(Ui.dp(context, 180));
        LinearLayout.LayoutParams nameParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        nameParams.leftMargin = Ui.dp(context, 6);
        chip.addView(name, nameParams);
        TextView size = Ui.text(context, AcpFilesWording.size(item.size), Ui.SP_CAPTION, Ui.MUTED, false);
        LinearLayout.LayoutParams sizeParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sizeParams.leftMargin = Ui.dp(context, 6);
        chip.addView(size, sizeParams);
        chip.setContentDescription(AcpFilesWording.chipDescription(item.name, item.size));
        chip.setClickable(true);
        chip.setOnClickListener(new View.OnClickListener() { @Override public void onClick(View view) { listener.open(item); } });
        return chip;
    }

    /** The small label on a chip or a tile: the extension in capitals, at most four letters. */
    static String tagOf(String name) {
        String ext = AcpFileTypes.extension(name).toUpperCase(java.util.Locale.ROOT);
        if (ext.isEmpty()) return "FILE";
        return ext.length() > 4 ? ext.substring(0, 4) : ext;
    }

    /** The colour of a file type's tile and tag (decoration: the name and the word always carry the meaning). */
    static int tint(String name) {
        switch (AcpFileTypes.iconId(name)) {
            case "photo": return Color.rgb(0x5f, 0x84, 0x7f);
            case "pdf": return Color.rgb(0xa8, 0x43, 0x3a);
            case "docx": return Color.rgb(0x3f, 0x6a, 0xa8);
            case "xls": return Color.rgb(0x2f, 0x7d, 0x4f);
            case "ppt": return Color.rgb(0xc0, 0x62, 0x2f);
            case "svg": return Color.rgb(0x8a, 0x5a, 0x9a);
            case "html": return Color.rgb(0xb0, 0x76, 0x3c);
            case "music": case "video": return Color.rgb(0x4c, 0x4c, 0x5a);
            case "code": return Color.rgb(0x6a, 0x6a, 0x8a);
            default: return Color.rgb(0x6f, 0x7a, 0x80);
        }
    }

    /** A row of children that wraps onto the next line when the width runs out (the platform has none). */
    private static final class Flow extends ViewGroup {
        Flow(Context context) { super(context); }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int width = MeasureSpec.getSize(widthSpec), gap = Ui.dp(getContext(), 6);
            int x = 0, y = 0, rowHeight = 0;
            for (int i = 0; i < getChildCount(); i++) {
                View child = getChildAt(i);
                child.measure(MeasureSpec.makeMeasureSpec(width, MeasureSpec.AT_MOST), MeasureSpec.UNSPECIFIED);
                if (x > 0 && x + child.getMeasuredWidth() > width) { x = 0; y += rowHeight; rowHeight = 0; }
                x += child.getMeasuredWidth() + gap;
                rowHeight = Math.max(rowHeight, child.getMeasuredHeight());
            }
            setMeasuredDimension(width, y + rowHeight);
        }

        @Override protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
            int width = right - left, gap = Ui.dp(getContext(), 6);
            int x = 0, y = 0, rowHeight = 0;
            for (int i = 0; i < getChildCount(); i++) {
                View child = getChildAt(i);
                int w = child.getMeasuredWidth(), h = child.getMeasuredHeight();
                if (x > 0 && x + w > width) { x = 0; y += rowHeight; rowHeight = 0; }
                child.layout(x, y, x + w, y + h);
                x += w + gap;
                rowHeight = Math.max(rowHeight, h);
            }
        }
    }
}
