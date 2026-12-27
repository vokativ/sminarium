package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;

import java.io.IOException;

/**
 * An HTML page or an SVG picture of the agent's folder on the phone (docs/ACP_CLIENT.md "HTML pages"), in the order the owner chose: a picture of it made on the device by pba-browser,
 * as one long picture that scrolls in the zoom viewer ({@link AcpImageActivity}, with Save and Share); for a page, its text, one tap on; and last the phone's own browser, behind a
 * question that says the page runs on the phone and can load things from the internet. Nothing of the page runs on this phone unless the user says so at the last step. An SVG has no
 * text and no browser step: its Save and Share offer the PNG and the original file.
 *
 * <p>A tap on a page (a row of the Files screen, a chip, a link of the conversation: all {@link AcpOpen#open}) asks the device for the picture ({@link AcpLink#preview}, up to
 * 24 s, with a Cancel); the pictures and the text then come from the file route by name like a stored picture of the conversation. When the device cannot draw (an older app or
 * Linux mode, no browser, busy, too slow, a page it refuses) the page's file opens as text with a plain note (an SVG goes to the phone's own apps, with the note), as it did before; a
 * connection that failed is left to the ordinary fetch, which words an offline phone and may serve a copy the phone still holds.
 */
final class AcpPage {
    private AcpPage() { }

    /** The pages being drawn: a second tap on a page while one runs does nothing, and a Cancel frees the page at once ({@link AcpMediaFetch.Once#claim}). */
    private static final AcpMediaFetch.Once DRAWS = new AcpMediaFetch.Once();

    /** Draws {@code relPath} (already canonical, a page by its name) on the device and shows the result; {@code size} is what a list said (0 if none), for the fallback's progress bar only. */
    static void open(final Activity activity, final String backend, final String session, final String relPath, final String name, final long size, final boolean secretHint) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        final String key = AcpMediaFetch.Once.key(backend, session, relPath);
        final Object token = DRAWS.claim(key);
        if (token == null) return;
        final AcpTransfer progress = new AcpTransfer(true);
        final String device = AcpApp.deviceName(activity);
        final AcpOpen.FetchDialog dialog = new AcpOpen.FetchDialog(activity, name, 0, progress, new Runnable() { @Override public void run() { DRAWS.release(key, token); } }, AcpPreview.isSvg(relPath) ? AcpWording.svgDrawing(device) : AcpWording.pageDrawing(device));
        dialog.later();
        AcpOpen.background(new Runnable() { @Override public void run() {
            AcpHtml.Drawing drawing = null;
            AcpHtml.Why why = null;
            boolean unreachable = false;
            try {
                drawing = AcpHtml.parse(AcpApp.link(activity, backend).preview(session, relPath, progress));
                if (drawing == null) why = AcpHtml.Why.FAILED; // an answer that cannot be used
            } catch (IOException failed) {
                if (AcpHtml.fallsBackToText(failed)) why = AcpHtml.why((AcpLink.Failure) failed); else unreachable = true; // offline, a refused pairing: the ordinary fetch says which
            } catch (RuntimeException unexpected) {
                why = AcpHtml.Why.FAILED;
            }
            final AcpHtml.Drawing drawn = drawing;
            final AcpHtml.Why told = why;
            final boolean noAnswer = unreachable;
            AcpOpen.main(new Runnable() { @Override public void run() {
                if (!DRAWS.release(key, token)) return; // cancelled meanwhile: nothing is shown, and the key may be a newer tap's
                dialog.dismiss();
                if (!progress.mayDispatch() || activity.isFinishing() || activity.isDestroyed()) return;
                if (drawn != null) {
                    show(activity, backend, session, relPath, name, size, secretHint, drawn);
                } else {
                    AcpOpen.openAsText(activity, backend, session, relPath, size, secretHint, noAnswer ? null : AcpPreview.isSvg(relPath) ? AcpWording.svgFallback(told, AcpApp.deviceName(activity)) : AcpWording.pageFallback(told, AcpApp.deviceName(activity)));
                }
            } });
        } });
    }

    private static void show(Activity activity, String backend, String session, String relPath, String name, long size, boolean secretHint, AcpHtml.Drawing drawing) {
        AcpApp.records(activity).acted(AcpRecords.key(backend, session), System.currentTimeMillis());
        // the question rests on the listing's hint and on the host's hint for the very bytes it drew (an SVG replaced since the list was read is judged by what was drawn)
        AcpImageActivity.showPage(activity, backend, session, new AcpImageActivity.Page(relPath, name, size, secretHint || drawing.sourceSecret, drawing.text, drawing.textCut, drawing.tiles, drawing.width, drawing.sourceSha));
    }

    /**
     * The page's text, as the device read it from the drawn page, in the text view; a page with no text shows its file as text with a line saying so. The text is a file of the
     * device's media folder for the session, fetched like a picture (and kept in the cache for the 24 hours of any copy).
     */
    static void showText(final Activity activity, final String backend, final String session, final AcpImageActivity.Page page) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        if (page.text == null) {
            AcpOpen.openAsText(activity, backend, session, page.relPath, page.size, page.secret, AcpWording.OPEN_PAGE_NO_TEXT);
            return;
        }
        final String sha = page.text.media, name = AcpHtml.textName(page.name);
        final AcpTransfer progress = new AcpTransfer(true);
        final AcpOpen.FetchDialog dialog = new AcpOpen.FetchDialog(activity, name, page.text.bytes, progress, null);
        dialog.later();
        AcpOpen.background(new Runnable() { @Override public void run() {
            AcpOutputsCache.Copy copy = null;
            String problem = null;
            try {
                copy = AcpOutputsProvider.cache(activity).find(backend, session, "media:" + sha);
                if (copy == null) copy = AcpOpen.fetchToCache(activity, backend, session, sha, name, true, progress);
                copy = AcpOutputsProvider.cache(activity).named(copy, name); // the same text read from another page is kept once by its content; it is shown, saved and shared under this page's name
            } catch (IOException failed) {
                AcpMediaFetch.Why why = AcpMediaFetch.why(failed);
                String device = AcpApp.deviceName(activity);
                if (progress.cancelled) problem = null;
                else if (why == AcpMediaFetch.Why.REVOKED) problem = Wording.UNPAIRED;
                else if (why == AcpMediaFetch.Why.BUSY) problem = AcpWording.openBusy(device);
                else problem = AcpWording.openFailed(device); // the device may have dropped the copy it kept of the text: the picture is still here
            } catch (RuntimeException unexpected) {
                problem = AcpWording.openFailed(AcpApp.deviceName(activity));
            }
            final AcpOutputsCache.Copy found = copy;
            final String shown = problem;
            AcpOpen.main(new Runnable() { @Override public void run() {
                dialog.dismiss();
                if (!progress.mayDispatch() || activity.isFinishing() || activity.isDestroyed()) return;
                if (shown != null) { new AlertDialog.Builder(activity).setMessage(shown).setPositiveButton(AcpWording.OPEN_CLOSE, null).show(); return; }
                if (found == null) return;
                activity.startActivity(new Intent(activity, AcpTextActivity.class).putExtra(AcpTextActivity.EXTRA_TOKEN, found.token).putExtra(AcpTextActivity.EXTRA_SECRET, page.secret)
                    .putExtra(AcpTextActivity.EXTRA_HOST_CUT, page.textCut));
            } });
        } });
    }
}
