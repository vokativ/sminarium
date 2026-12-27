package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Outline;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewOutlineProvider;
import android.widget.ImageView;
import android.widget.LinearLayout;

import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;

/**
 * The screenshots of Tailscale's own pages that the Away from home guide shows (owner, 20 November 2026, #140 R6-50 and R6-51): the sign-in page,
 * the Machines page's tags, the "Disable key expiry" menu. They are the owner's own, blurred and approved screenshots (private-artifacts/voice-shots/approved/general,
 * 22, 23, 24), cropped and with the one thing to look at ringed in teal, in {@code assets/away/} as WebP. A picture that cannot be read draws nothing: the words
 * above it say everything, the pictures are never the only carrier.
 */
final class AwayPictures {
    private AwayPictures() { }

    static final String SIGN_IN = "tailscale-sign-in", TAGS = "tailscale-machine-tags", MENU = "tailscale-disable-key-expiry";

    private static final Map<String, Bitmap> CACHE = new HashMap<>();

    private static synchronized Bitmap bitmap(Context context, String name) {
        Bitmap known = CACHE.get(name);
        if (known != null) return known;
        try (InputStream in = context.getAssets().open("away/" + name + ".webp")) {
            Bitmap decoded = BitmapFactory.decodeStream(in);
            if (decoded != null) CACHE.put(name, decoded);
            return decoded;
        } catch (IOException unreadable) {
            return null;
        }
    }

    /** The picture {@code name}, as wide as the room allows up to {@code maxWidthDp}, rounded and edged, never stretched; an empty gone view if it cannot be read. */
    static View picture(Context context, String name, String description, int maxWidthDp) {
        Bitmap bitmap = bitmap(context, name);
        if (bitmap == null) {
            View none = new View(context);
            none.setVisibility(View.GONE);
            return none;
        }
        final int radius = Ui.dp(context, 10);
        ImageView image = new ImageView(context);
        image.setImageBitmap(bitmap);
        image.setAdjustViewBounds(true);
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        image.setMaxWidth(Ui.dp(context, maxWidthDp));
        image.setContentDescription(description);
        image.setClipToOutline(true);
        image.setOutlineProvider(new ViewOutlineProvider() {
            @Override public void getOutline(View view, Outline outline) { outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), radius); }
        });
        LinearLayout frame = Ui.column(context);
        GradientDrawable edge = new GradientDrawable();
        edge.setColor(Ui.SURFACE);
        edge.setCornerRadius(radius);
        edge.setStroke(Ui.dp(context, 1), Ui.BORDER_STRONG);
        frame.setBackground(edge);
        int one = Ui.dp(context, 1);
        frame.setPadding(one, one, one, one);
        frame.addView(image, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams own = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        own.gravity = Gravity.START;
        frame.setLayoutParams(own);
        return frame;
    }
}
