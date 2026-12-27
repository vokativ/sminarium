package com.vokativ.phoneagent.authlab;

import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * A text file of the agent's folder (a copy in the cache) read in the app (docs/ACP_CLIENT.md "Opening what the agent made"): the first 256 KiB in one view, as the
 * Files screen does, with a line saying so when the file is longer (a file opens here up to 2 MiB, {@link AcpFileTypes#MAX_TEXT}; a bigger one goes to the phone's own
 * apps). Markdown goes through the app's own Markdown view, everything else as monospace text; an HTML page shows as its
 * source, never as a page (a page the device could not draw comes here with a note above it, {@link AcpPage}), and "Open in this phone's browser" asks first (the page can run scripts and reach the internet there). Bottom bar: Save,
 * Share, Copy text; a file the host marked {@code secret_hint} asks before Save and Share. Binary content never gets here ({@link AcpOpen} checks the bytes).
 */
public final class AcpTextActivity extends android.app.Activity {
    static final String EXTRA_TOKEN = "token", EXTRA_SECRET = "secret", EXTRA_NOTE = "note", EXTRA_HOST_CUT = "host_cut";

    private AcpOutputsCache.Copy copy;
    private boolean secret;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        secret = getIntent().getBooleanExtra(EXTRA_SECRET, false);
        copy = AcpOutputsProvider.cache(this).open(String.valueOf(getIntent().getStringExtra(EXTRA_TOKEN)));
        if (copy == null) { finish(); return; }
        String text;
        boolean cut = false;
        try (InputStream in = new FileInputStream(copy.file)) {
            byte[] buffer = new byte[AcpFileTypes.VIEW_TEXT + 1];
            int total = 0;
            for (int n; total < buffer.length && (n = in.read(buffer, total, buffer.length - total)) > 0; ) total += n;
            if (total > AcpFileTypes.VIEW_TEXT) {
                total = AcpFileTypes.VIEW_TEXT;
                while (total > 0 && (buffer[total] & 0xC0) == 0x80) total--; // not in the middle of a character
                cut = true;
            }
            text = new String(buffer, 0, total, StandardCharsets.UTF_8);
        } catch (IOException unreadable) {
            finish();
            return;
        }
        final String all = text;
        LinearLayout root = Ui.column(this);
        ScrollView scroll = new ScrollView(this);
        LinearLayout page = Ui.column(this);
        int pad = Ui.dp(this, 16);
        page.setPadding(pad, pad, pad, pad);
        TextView title = Ui.text(this, copy.name, 18, Ui.TEXT, true);
        AcpViews.heading(title);
        page.addView(title);
        String note = getIntent().getStringExtra(EXTRA_NOTE);
        if (note != null) page.addView(Ui.text(this, note, 14, Ui.MUTED, false), Ui.wide(this, 4));
        if (cut) page.addView(Ui.text(this, AcpWording.OPEN_TEXT_CUT, 13, Ui.MUTED, false), Ui.wide(this, 4));
        if (getIntent().getBooleanExtra(EXTRA_HOST_CUT, false)) page.addView(Ui.text(this, AcpWording.OPEN_PAGE_TEXT_CUT, 13, Ui.MUTED, false), Ui.wide(this, 4));
        int kind = AcpFileTypes.kind(copy.name);
        boolean markdown = "md".equals(AcpFileTypes.extension(copy.name)) || "markdown".equals(AcpFileTypes.extension(copy.name));
        if (markdown) {
            page.addView(AcpViews.markdown(this, text), Ui.wide(this, 12)); // no links: a file's links are the agent's words, not ours to open
        } else {
            HorizontalScrollView sideways = new HorizontalScrollView(this);
            TextView body = AcpViews.mono(this, text, 13, Ui.TEXT);
            body.setTextIsSelectable(true);
            sideways.addView(body);
            page.addView(sideways, Ui.wide(this, 12));
        }
        if (kind == AcpFileTypes.HTML) {
            page.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_BROWSER, new View.OnClickListener() { @Override public void onClick(View view) { browser(); } }), Ui.wide(this, 12));
        }
        scroll.addView(page);
        root.addView(scroll, new LinearLayout.LayoutParams(android.view.ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        LinearLayout bar = Ui.row(this);
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SAVE, new View.OnClickListener() { @Override public void onClick(View view) { save(); } }), new LinearLayout.LayoutParams(0, android.view.ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TONAL, AcpWording.OPEN_SHARE, new View.OnClickListener() { @Override public void onClick(View view) { share(); } }), new LinearLayout.LayoutParams(0, android.view.ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        bar.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, AcpWording.OPEN_COPY, new View.OnClickListener() { @Override public void onClick(View view) { AcpViews.copy(AcpTextActivity.this, all); } }), new LinearLayout.LayoutParams(0, android.view.ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        root.addView(bar);
        Ui.fitSystemBars(root);
        setContentView(root);
    }

    private void save() { AcpOpen.saveCopy(this, copy, secret); }

    private void share() { AcpOpen.share(this, copy, secret); }

    /** The page in the phone's browser, behind a question: it runs there like any web page. */
    private void browser() {
        new AlertDialog.Builder(this).setMessage(AcpWording.OPEN_BROWSER_QUESTION).setNegativeButton(AcpWording.OPEN_CANCEL, null)
            .setPositiveButton(AcpWording.OPEN_BROWSER_YES, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface dialog, int which) {
                Runnable go = new Runnable() { @Override public void run() { view(); } };
                if (secret) AcpOpen.confirmSecret(AcpTextActivity.this, AcpWording.SECRET_OPEN, go); else go.run();
            } }).show();
    }

    private void view() {
        Uri uri = AcpOutputsProvider.uri(this, copy);
        Intent view = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, "text/html").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        view.setClipData(ClipData.newRawUri(copy.name, uri));
        try {
            startActivity(view);
        } catch (ActivityNotFoundException | SecurityException none) {
            Toast.makeText(this, AcpWording.OPEN_NO_APP, Toast.LENGTH_LONG).show();
        }
    }
}
