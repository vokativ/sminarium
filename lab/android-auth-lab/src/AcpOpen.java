package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.LinkedHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * Opening, saving and sharing one file of the agent's work folder (docs/ACP_CLIENT.md "Opening what the agent made"). The phone fetches the file over
 * the paired channel into {@link AcpOutputsCache} (a copy kept at most 24 hours), then:
 * <ul>
 * <li>a picture opens in {@link AcpImageActivity}, a PDF in {@link AcpPdfActivity} (the :pdf process: it isolates a crash only, same user ID), text up to 2 MB in {@link AcpTextActivity};
 *     the bytes are checked first, so a "picture" that is not one is offered as Save or Share only;</li>
 * <li>everything else goes to the phone's own apps with {@code ACTION_VIEW} and an exact read grant with a {@code ClipData}; when no app takes it, a
 *     sheet says so and offers Save and Share;</li>
 * <li>a program (.apk .sh .exe .bat .jar .dex .py ...) is never opened, only saved or shared;</li>
 * <li>a file the host marked {@code secret_hint} asks "This file may hold a password or key. Share anyway?" before Save, Share or Open in another app
 *     (never before the in-app viewers, and never a block: the file is the user's); over 50 MB asks before the download.</li>
 * </ul>
 * One tap fetches and acts; the screen shows the progress of a slow fetch with a Cancel. A file that cannot be fetched because the phone is offline
 * opens from a copy the phone still holds, if one is younger than 24 hours. One fetch of a file (backend, session, path) runs at a time: a second tap on it
 * while the first runs does nothing, the first one's progress is on screen.
 */
final class AcpOpen {
    static final long SNIFF = 256 * 1024;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final ExecutorService WORKERS = Executors.newCachedThreadPool(new ThreadFactory() {
        @Override public Thread newThread(Runnable task) {
            Thread thread = new Thread(task, "outputs-open");
            thread.setDaemon(true);
            return thread;
        }
    });

    private static final ExecutorService MEDIA = AcpMediaFetch.pool();
    /** The files being fetched, and the links being looked up in the host's list first (a link tap is the only way in that asks the host before it fetches). */
    private static final AcpMediaFetch.Once FETCHES = new AcpMediaFetch.Once(), LOOKUPS = new AcpMediaFetch.Once();

    private enum Action { OPEN, SAVE, SHARE, BROWSER }

    private AcpOpen() { }

    /** Opens {@code relPath} (relative to the session's work folder) as described above. {@code size} is what the host listed, for the progress bar only (0 when no list holds the file): what decides the 50 MB question is the reply's own Content-Length ({@link AcpTransfer}). */
    static void open(Activity activity, String backend, String session, String relPath, long size, boolean secretHint) {
        start(Action.OPEN, activity, backend, session, relPath, size, secretHint);
    }

    /** Fetches the file and saves it to Pictures or Downloads. */
    static void save(Activity activity, String backend, String session, String relPath, long size, boolean secretHint) {
        start(Action.SAVE, activity, backend, session, relPath, size, secretHint);
    }

    /** Fetches the file and offers it to the share sheet. */
    static void share(Activity activity, String backend, String session, String relPath, long size, boolean secretHint) {
        start(Action.SHARE, activity, backend, session, relPath, size, secretHint);
    }

    // --- a link of the conversation ---------------------------------------------------------------------------------------------------

    /**
     * A tap on a link to a file of the work folder: the progress shows at once, the host's list (off the main thread) gives the file's size and {@code secret_hint}
     * ({@link AcpFolders#findLinked}: the normal list, then the one with the generated folders), then the file opens as from the Files screen, with the secret and
     * the 50 MB question (a file no list holds has an unknown size: the transfer reads the reply's Content-Length before the body, closes and asks when it is over 50 MiB or absent, and fetches again on yes). When the list cannot be had, the name alone decides the secret question; a host that has no list route (an older app) gets
     * {@code tarFiles}, the Files screen's tar list, which is what a link opened before the routes existed. A second tap on the same link while this runs does nothing; Cancel frees the link at once, so a new tap starts a new lookup and the cancelled one's answer is dropped.
     */
    static void openLinked(final Activity activity, final String backend, final String session, final String linked, final Runnable tarFiles) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        final String name = AcpUri.relativePath(linked); // the one spelling: the list is asked for it, the key is made of it and the file is requested by it
        if (name == null) { // a link the host's file route would refuse
            new AlertDialog.Builder(activity).setMessage(AcpWording.OPEN_GONE).setPositiveButton(AcpWording.OPEN_CLOSE, null).show();
            return;
        }
        final String key = AcpMediaFetch.Once.key(backend, session, name);
        final Object token = LOOKUPS.claim(key);
        if (token == null) return;
        final AcpTransfer progress = new AcpTransfer(true);
        final FetchDialog dialog = new FetchDialog(activity, AcpFileTypes.cleanName(name), 0, progress, new Runnable() { @Override public void run() { LOOKUPS.release(key, token); } });
        dialog.now();
        WORKERS.submit(new Runnable() { @Override public void run() {
            AcpFolders.Item listed = null;
            boolean older = false;
            try {
                final AcpLink link = AcpApp.link(activity, backend);
                listed = AcpFolders.findLinked(new AcpFolders.Lister() {
                    @Override public AcpFolders.Listing list(boolean generated) throws IOException { return AcpFolders.Listing.parse(link.listFiles(session, null, generated)); }
                }, name);
            } catch (AcpLink.Failure refused) {
                older = AcpFolders.routeMissing(refused.status, refused.body);
            } catch (IOException | RuntimeException unavailable) {
                listed = null; // busy, offline, refused: the file route is still asked; a refusal of the pairing shows there
            }
            final long size = listed == null ? 0 : listed.size; // for display only
            final boolean secret = AcpFolders.Listing.secretLink(listed, name), noRoute = older;
            MAIN.post(new Runnable() { @Override public void run() {
                if (!LOOKUPS.release(key, token)) return; // cancelled meanwhile: the key is free (or a newer lookup's) and this answer is stale
                dialog.dismiss();
                if (!progress.mayDispatch() || activity.isFinishing() || activity.isDestroyed()) return;
                if (noRoute) tarFiles.run(); else open(activity, backend, session, name, size, secret);
            } });
        } });
    }

    // --- the questions, then the fetch -------------------------------------------------------------------------------------------------

    private static void start(final Action action, final Activity activity, final String backend, final String session, final String spelled, final long size, final boolean secretHint) {
        final String relPath = AcpUri.relativePath(spelled); // one canonical path for the key, the request and the copy's record
        if (relPath == null) {
            if (!activity.isFinishing() && !activity.isDestroyed()) new AlertDialog.Builder(activity).setMessage(AcpWording.OPEN_GONE).setPositiveButton(AcpWording.OPEN_CLOSE, null).show();
            return;
        }
        final String name = AcpFileTypes.cleanName(relPath);
        if (action == Action.OPEN && AcpFileTypes.isExecutable(name)) {
            programSheet(activity, backend, session, relPath, size, secretHint);
            return;
        }
        if (action == Action.OPEN && AcpHtml.drawable(relPath)) { // a page or an SVG opens as a picture drawn on the host; a page's text and the phone's browser are offered after it (AcpPage)
            AcpPage.open(activity, backend, session, relPath, name, size, secretHint);
            return;
        }
        final boolean askSecret = secretHint && (action != Action.OPEN || !AcpFileTypes.inApp(name));
        final Runnable fetch = new Runnable() { @Override public void run() { fetch(action, activity, backend, session, relPath, name, size, secretHint, false, null); } };
        if (askSecret) confirmSecret(activity, action == Action.SAVE ? AcpWording.SECRET_SAVE : action == Action.SHARE ? AcpWording.SECRET_SHARE : AcpWording.SECRET_OPEN, fetch); else fetch.run();
    }

    /**
     * Fetches an HTML page's file and shows it as text, with {@code note} above it ({@link AcpPage}: the device could not draw the page). In-app text up to 2 MB, else the phone's own
     * apps behind the "Open in the browser" question; the note is then a toast.
     */
    static void openAsText(Activity activity, String backend, String session, String relPath, long size, boolean secretHint, String note) {
        fetch(Action.OPEN, activity, backend, session, relPath, AcpFileTypes.cleanName(relPath), size, secretHint, false, note);
    }

    /** The warning for a page run by the phone's own browser, then (the secret question first, for a file marked as one) the fetch and the browser. Never the first thing offered. */
    static void browser(final Activity activity, final String backend, final String session, final String relPath, final long size, final boolean secretHint) {
        ask(activity, AcpWording.OPEN_BROWSER_QUESTION, AcpWording.OPEN_BROWSER_YES,
            new Runnable() { @Override public void run() { start(Action.BROWSER, activity, backend, session, relPath, size, secretHint); } });
    }

    /** "This file may hold a password or key. Share anyway?" ({@code what}: AcpWording.SECRET_SAVE, SECRET_SHARE or SECRET_OPEN); {@code go} runs on yes. */
    static void confirmSecret(Activity activity, int what, Runnable go) { ask(activity, AcpWording.openSecretQuestion(what), AcpWording.openSecretYes(what), go); }

    private static void ask(Activity activity, String message, String yes, final Runnable go) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        new AlertDialog.Builder(activity).setMessage(message).setNegativeButton(AcpWording.OPEN_CANCEL, null)
            .setPositiveButton(yes, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface dialog, int which) { go.run(); } }).show();
    }

    private static void programSheet(final Activity activity, final String backend, final String session, final String relPath, final long size, final boolean secretHint) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        new AlertDialog.Builder(activity).setMessage(AcpWording.OPEN_PROGRAM)
            .setPositiveButton(AcpWording.OPEN_SAVE, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { save(activity, backend, session, relPath, size, secretHint); } })
            .setNeutralButton(AcpWording.OPEN_SHARE, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { share(activity, backend, session, relPath, size, secretHint); } })
            .setNegativeButton(AcpWording.OPEN_CLOSE, null).show();
    }

    // --- the fetch -----------------------------------------------------------------------------------------------------------------------

    /** The bytes counted as they pass; stops the fetch when the user cancels. */
    private static final class CountingSink extends FilterOutputStream implements PhoneLink.Lengthed, PhoneLink.Abortable {
        private final AcpTransfer progress;

        CountingSink(OutputStream out, AcpTransfer progress) { super(out); this.progress = progress; }

        /** The gate: {@link AcpTransfer#declared}. A transfer with no {@link AcpTransfer} (a stored picture of the conversation) is never asked about: it goes on unless it is over the phone's own download limit. */
        @Override public boolean declared(long length) { return progress == null ? AcpTransfer.unattended(length) : progress.declared(length); }

        @Override public void attach(java.io.Closeable connection) {
            if (progress == null) return;
            try { progress.attach(connection); } catch (IOException cancelled) { /* the connection is closed: the exchange fails and says why */ }
        }

        @Override public boolean aborted() { return progress != null && progress.cancelled; }

        @Override public void write(int b) throws IOException {
            if (progress != null && progress.cancelled) throw new IOException("cancelled");
            out.write(b);
            if (progress != null) progress.done++;
        }

        @Override public void write(byte[] buffer, int offset, int length) throws IOException {
            if (progress != null && progress.cancelled) throw new IOException("cancelled");
            out.write(buffer, offset, length);
            if (progress != null) progress.done += length;
        }
    }

    /**
     * Fetches one file ({@code media}: a stored picture by its sha256, else a path in the work folder) into the cache and returns the complete copy.
     * Off the main thread. {@link AcpLink.Failure} for a refusal (404: gone; 503: the host is busy), another {@link IOException} for a broken connection.
     */
    static AcpOutputsCache.Copy fetchToCache(android.content.Context context, String backend, String session, String key, String displayName, boolean media, AcpTransfer progress)
        throws IOException {
        return fetchToCache(context, backend, session, key, displayName, media, progress, null);
    }

    /** As above; {@code expectSha256} (lower-case hex, or null): the download must be exactly those bytes, else it is dropped before it is committed (IOException). */
    static AcpOutputsCache.Copy fetchToCache(android.content.Context context, String backend, String session, String key, String displayName, boolean media, AcpTransfer progress, String expectSha256)
        throws IOException {
        return fetchToCache(context, backend, session, key, displayName, media, progress, expectSha256, media ? "media:" : "file:");
    }

    /**
     * As above, under the cache key {@code keyPrefix + key}. The ordinary copies of a work file are {@code file:<path>}: what Files, Save, Share and the offline fallback find. A copy that is not
     * the user's own request (the Pictures grid's preview source, {@code thumb:<path>}) is kept under another key, so that nothing the user can do with a file ever finds or serves it.
     */
    static AcpOutputsCache.Copy fetchToCache(android.content.Context context, String backend, String session, String key, String displayName, boolean media, AcpTransfer progress, String expectSha256, String keyPrefix)
        throws IOException {
        AcpLink acp = AcpApp.link(context, backend);
        AcpOutputsCache cache = AcpOutputsProvider.cache(context);
        Link link = Link.App.get(context);
        PhoneLink.Pairing issuer = link.paired(); // the pairing that makes the request; its generation is what the answer must still belong to
        // Staged under the issuer's pin from the start, so the provider's sweep of other pairings (pairedNow) never deletes a download in flight; a restored pairing has no live pin, and
        // AcpOutputsProvider.pairedNow purges nothing for it
        AcpOutputsCache.Pending pending = cache.begin(backend, session, keyPrefix + key, displayName, issuer == null ? "" : issuer.devicePin);
        boolean done = false;
        try {
            int status;
            final OutputStream sink = new CountingSink(new FileOutputStream(pending.part), progress);
            try {
                final AcpLink acpLink = acp;
                final String id = session, what = key;
                if (media) { // a busy host (503: three streams already) is asked again a few times before the picture counts as failed
                    status = AcpMediaFetch.fetching(new AcpMediaFetch.Attempt() { @Override public int run() throws IOException { return acpLink.fetchMedia(id, what, sink); } }, AcpMediaFetch.SLEEP);
                } else {
                    status = acp.fetchFile(session, key, sink);
                }
            } finally {
                sink.close();
            }
            if (status != 200) throw new AcpLink.Failure(status, status == 404 ? "not_found" : status == 503 ? "busy" : "", "the device answered " + status, 0, new LinkedHashMap<String, Object>());
            verifyIssuer(link, issuer); // read after the successful reply: the pairing that authenticated this download is still the one in force
            // a file that must be one given file (an SVG's original: the bytes the host drew) is checked while it is still staged: another file is dropped before it is visible or counts toward the cache's cap
            if (expectSha256 != null && !expectSha256.equals(AcpImageActivity.fileSha256(pending.part))) {
                if ((context.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) android.util.Log.i("PbaOpen", "download rejected: sha256 differs for " + key); // test builds only: read by the emulator scenario as proof that this very download was made and refused
                throw new IOException("the file changed since it was drawn");
            }
            AcpOutputsCache.Copy copy = cache.commit(pending);
            verifyIssuer(link, issuer); // replaced while the copy was being committed: it does not stay (the finally removes it)
            done = true;
            return copy;
        } finally {
            if (!done) cache.abort(pending);
        }
    }

    /**
     * {@link PhoneLink#stillIssuedBy}: the pairing that was in force when the request was made is still in force and live now, after the reply (a download that reached the device after a
     * restart is what makes a restored pairing live). {@link PhoneLink.StaleAnswerException} when it was replaced, forgotten or refused meanwhile: nothing is committed under another pairing.
     */
    private static void verifyIssuer(Link link, PhoneLink.Pairing issuer) throws IOException {
        if (!PhoneLink.stillIssuedBy(issuer, link.paired(), link.connection())) throw new PhoneLink.StaleAnswerException();
    }

    /** {@code confirmed}: the user said yes to this transfer's size (after the reply declared it over 50 MiB or declared none); only then does a big body stream. */
    private static void fetch(final Action action, final Activity activity, final String backend, final String session, final String relPath, final String name, final long size,
        final boolean secretHint, final boolean confirmed, final String preface) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        final String key = AcpMediaFetch.Once.key(backend, session, relPath);
        if (!FETCHES.begin(key)) return; // this file is already being fetched: its progress is on screen
        final AcpTransfer progress = new AcpTransfer(confirmed);
        final FetchDialog dialog = new FetchDialog(activity, name, size, progress, null);
        dialog.later();
        WORKERS.submit(new Runnable() { @Override public void run() {
            AcpOutputsCache.Copy copy = null;
            String problem = null, note = null;
            try {
                copy = fetchToCache(activity, backend, session, relPath, name, false, progress);
            } catch (IOException failed) {
                String device = AcpApp.deviceName(activity);
                AcpMediaFetch.Why why = AcpMediaFetch.why(failed);
                if (progress.cancelled) problem = null;
                else if (progress.declined) problem = null; // asked about below; nothing was fetched
                else if (why == AcpMediaFetch.Why.GONE) problem = AcpWording.OPEN_GONE; // this screen got the file from the host's list, so the host has the routes: the file went
                else if (why == AcpMediaFetch.Why.BUSY) problem = AcpWording.openBusy(device);
                else if (why == AcpMediaFetch.Why.TOO_LARGE) problem = AcpWording.OPEN_TOO_LARGE;
                else if (why == AcpMediaFetch.Why.REVOKED) problem = Wording.UNPAIRED; // never an old copy: the copies are gone (fetchToCache)
                else {
                    copy = why == AcpMediaFetch.Why.OFFLINE && AcpOutputsProvider.pairedNow(activity) ? AcpOutputsProvider.cache(activity).find(backend, session, "file:" + relPath) : null; // offline: the copy the phone still holds
                    if (copy != null) note = AcpWording.openOldCopy(device); else problem = AcpWording.openFailed(device);
                }
            } catch (RuntimeException unexpected) {
                problem = AcpWording.openFailed(AcpApp.deviceName(activity));
            } finally {
                FETCHES.end(key);
            }
            final AcpOutputsCache.Copy found = copy;
            final String shownProblem = problem, shownNote = note;
            final boolean fits = found == null || action != Action.OPEN || sniff(found);
            MAIN.post(new Runnable() { @Override public void run() {
                dialog.dismiss();
                if (!progress.mayDispatch() || activity.isFinishing() || activity.isDestroyed()) return; // the live state: a Cancel tapped since the worker finished wins; nothing is opened, saved, shared or asked
                if (progress.declined) { // the reply declared over 50 MiB, or no length: ask, and transfer again only on yes
                    final long told = progress.declaredLength;
                    ask(activity, told >= 0 ? AcpWording.openBig(name, told) : AcpWording.openBigUnknown(name), AcpWording.OPEN_DOWNLOAD,
                        new Runnable() { @Override public void run() { fetch(action, activity, backend, session, relPath, name, Math.max(told, 0), secretHint, true, preface); } });
                    return;
                }
                if (shownProblem != null) { new AlertDialog.Builder(activity).setMessage(shownProblem).setPositiveButton(AcpWording.OPEN_CLOSE, null).show(); return; }
                if (found == null) return; // cancelled
                if (shownNote != null) Toast.makeText(activity, shownNote, Toast.LENGTH_LONG).show();
                AcpApp.records(activity).acted(AcpRecords.key(backend, session), System.currentTimeMillis());
                if (action == Action.SHARE) share(activity, found);
                else if (action == Action.SAVE) saveCopy(activity, found);
                else if (action == Action.BROWSER) view(activity, found);
                else openCopy(activity, backend, session, found, fits, secretHint, preface);
            } });
        } });
    }

    /** The progress dialog: shown only if the fetch is still running after a moment, so a small file opens with no flicker. */
    static final class FetchDialog {
        private final Activity activity;
        private final String name;
        private final long total;
        private final AcpTransfer progress;
        private AlertDialog dialog;
        private TextView line;
        private ProgressBar bar;
        private boolean dismissed;
        private final Runnable onCancel;
        private final String message;
        private final Runnable tick = new Runnable() { @Override public void run() { update(); } };

        /** {@code onCancel} (or null) runs when the user taps Cancel, after {@code progress} says so. */
        FetchDialog(Activity activity, String name, long total, AcpTransfer progress, Runnable onCancel) { this(activity, name, total, progress, onCancel, null); }

        /** {@code message}: what the dialog says instead of "Getting <name> from <device>". */
        FetchDialog(Activity activity, String name, long total, AcpTransfer progress, Runnable onCancel, String message) {
            this.activity = activity; this.name = name; this.total = total; this.progress = progress; this.onCancel = onCancel; this.message = message;
        }

        void later() {
            MAIN.postDelayed(new Runnable() { @Override public void run() { show(); } }, 400);
        }

        /** At once (the host's list comes first: nothing else on screen says that something is happening). */
        void now() { show(); }

        private void show() {
            if (dismissed || activity.isFinishing() || activity.isDestroyed()) return;
            LinearLayout box = Ui.column(activity);
            int pad = Ui.dp(activity, 20);
            box.setPadding(pad, pad, pad, pad);
            box.addView(Ui.text(activity, message != null ? message : AcpWording.openFetching(name, AcpApp.deviceName(activity)), 16, Ui.TEXT, false));
            bar = new ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal);
            bar.setIndeterminate(total <= 0);
            bar.setMax(1000);
            box.addView(bar, Ui.wide(activity, 12));
            line = Ui.text(activity, bytes(0), 13, Ui.MUTED, false);
            box.addView(line, Ui.wide(activity, 6));
            dialog = new AlertDialog.Builder(activity).setView(box).setCancelable(false)
                .setNegativeButton(AcpWording.OPEN_CANCEL, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { progress.cancel(); if (onCancel != null) onCancel.run(); dismiss(); } }).show();
            update();
        }

        /** The bytes so far; nothing while the size is unknown and none came (the host's list is being asked). */
        private String bytes(long done) { return done == 0 && total <= 0 ? "" : AcpWording.openProgress(done, total); }

        private void update() {
            if (dismissed || dialog == null) return;
            long done = progress.done;
            line.setText(bytes(done));
            if (total > 0) bar.setProgress((int) Math.min(1000, done * 1000 / total));
            MAIN.postDelayed(tick, 300);
        }

        void dismiss() {
            dismissed = true;
            MAIN.removeCallbacks(tick);
            if (dialog != null && dialog.isShowing()) { try { dialog.dismiss(); } catch (RuntimeException gone) { /* the window is already gone */ } }
        }
    }

    // --- looking at the bytes ------------------------------------------------------------------------------------------------------------

    /** Checks the first bytes against the kind the name claims (a "picture" that is not one, a "PDF" without %PDF, text with NUL bytes). Off the main thread. */
    static boolean sniff(AcpOutputsCache.Copy copy) {
        int kind = AcpFileTypes.kind(copy.name);
        if (kind != AcpFileTypes.PICTURE && kind != AcpFileTypes.PDF && kind != AcpFileTypes.TEXT && kind != AcpFileTypes.HTML) return true;
        byte[] head;
        try (InputStream in = new FileInputStream(copy.file)) {
            byte[] buffer = new byte[(int) SNIFF];
            int total = 0;
            for (int n; total < buffer.length && (n = in.read(buffer, total, buffer.length - total)) > 0; ) total += n;
            head = java.util.Arrays.copyOf(buffer, total);
        } catch (IOException unreadable) {
            return false;
        }
        return AcpFileTypes.bytesFit(kind, head);
    }

    // --- what to do with a copy ----------------------------------------------------------------------------------------------------------

    private static void openCopy(Activity activity, String backend, String session, AcpOutputsCache.Copy copy, boolean fits, boolean secretHint, String preface) {
        int kind = AcpFileTypes.kind(copy.name);
        if (!fits) { // its bytes are not what its name says: Save or Share only
            sheet(activity, copy, kind == AcpFileTypes.PICTURE ? AcpWording.OPEN_NOT_PICTURE : kind == AcpFileTypes.PDF ? AcpWording.OPEN_NOT_PDF : AcpWording.OPEN_NOT_TEXT, secretHint);
            return;
        }
        if (AcpFileTypes.opensInApp(copy.name, copy.size()) || (preface != null && kind == AcpFileTypes.HTML)) { // a page the device could not draw is read as text whatever its size (the text view shows its first 256 KB); the browser is a separate, explicit button
            switch (kind) {
                case AcpFileTypes.PICTURE:
                    AcpImageActivity.showCopy(activity, backend, session, copy, secretHint);
                    return;
                case AcpFileTypes.PDF:
                    activity.startActivity(new Intent(activity, AcpPdfActivity.class).putExtra(AcpPdfActivity.EXTRA_TOKEN, copy.token).putExtra(AcpPdfActivity.EXTRA_SECRET, secretHint));
                    return;
                default: // text and HTML up to 2 MB (the view itself shows the first 256 KB)
                    activity.startActivity(new Intent(activity, AcpTextActivity.class).putExtra(AcpTextActivity.EXTRA_TOKEN, copy.token).putExtra(AcpTextActivity.EXTRA_SECRET, secretHint)
                        .putExtra(AcpTextActivity.EXTRA_NOTE, preface));
                    return;
            }
        }
        // The phone's own apps. {@link #start} asked the secret question already for a file the app does not show itself: not again.
        if (preface != null) Toast.makeText(activity, preface, Toast.LENGTH_LONG).show();
        elsewhere(activity, copy, secretHint && AcpFileTypes.inApp(copy.name));
    }

    /**
     * "Open with": the question for an HTML page first ("Open in the browser", never skipped), then the secret question when {@code secretHint}, then the phone's own
     * apps; else the sheet.
     */
    static void elsewhere(final Activity activity, final AcpOutputsCache.Copy copy, boolean secretHint) {
        final Runnable go = new Runnable() { @Override public void run() { view(activity, copy); } };
        final Runnable secret = !secretHint ? go : new Runnable() { @Override public void run() { confirmSecret(activity, AcpWording.SECRET_OPEN, go); } };
        if (AcpFileTypes.browserQuestion(copy.name)) ask(activity, AcpWording.OPEN_BROWSER_QUESTION, AcpWording.OPEN_BROWSER_YES, secret); else secret.run();
    }

    private static void view(Activity activity, AcpOutputsCache.Copy copy) {
        String mime = AcpFileTypes.viewMime(copy.name);
        if (mime == null) { sheet(activity, copy, AcpWording.OPEN_NO_APP, false); return; }
        Uri uri = AcpOutputsProvider.uri(activity, copy);
        Intent view = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        view.setClipData(ClipData.newRawUri(copy.name, uri));
        try {
            activity.startActivity(view);
        } catch (ActivityNotFoundException | SecurityException none) {
            sheet(activity, copy, AcpWording.OPEN_NO_APP, false);
        }
    }

    /** The sheet for a file nothing here shows: {@code message}, then Save and Share. */
    static void sheet(final Activity activity, final AcpOutputsCache.Copy copy, String message, final boolean secretHint) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        new AlertDialog.Builder(activity).setMessage(message)
            .setPositiveButton(AcpWording.OPEN_SAVE, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { saveCopy(activity, copy, secretHint); } })
            .setNeutralButton(AcpWording.OPEN_SHARE, new DialogInterface.OnClickListener() { @Override public void onClick(DialogInterface d, int w) { share(activity, copy, secretHint); } })
            .setNegativeButton(AcpWording.OPEN_CLOSE, null).show();
    }

    /** Share a copy (the secret question, if the file is marked, is the caller's). */
    static void share(Activity activity, AcpOutputsCache.Copy copy) {
        Uri uri = AcpOutputsProvider.uri(activity, copy);
        Intent send = new Intent(Intent.ACTION_SEND).setType(AcpFileTypes.shareMime(copy.name)).putExtra(Intent.EXTRA_STREAM, uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        send.setClipData(ClipData.newRawUri(copy.name, uri));
        try {
            Intent chooser = Intent.createChooser(send, null);
            chooser.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            activity.startActivity(chooser);
        } catch (ActivityNotFoundException | SecurityException none) {
            sheet(activity, copy, AcpWording.OPEN_NO_APP, false);
        }
    }

    /** Share, asking first when the file is marked as possibly holding a secret. */
    static void share(final Activity activity, final AcpOutputsCache.Copy copy, boolean secretHint) {
        if (secretHint) confirmSecret(activity, AcpWording.SECRET_SHARE, new Runnable() { @Override public void run() { share(activity, copy); } });
        else share(activity, copy);
    }

    /** Save to Pictures or Downloads and say where. */
    static void saveCopy(final Activity activity, final AcpOutputsCache.Copy copy) {
        WORKERS.submit(new Runnable() { @Override public void run() {
            String told;
            try {
                AcpSave.toPhone(activity, copy.file, copy.name);
                told = AcpSave.toPictures(copy.name) ? AcpWording.OPEN_SAVED_PICTURES : AcpWording.OPEN_SAVED_DOWNLOADS;
            } catch (IOException | RuntimeException failed) {
                told = AcpWording.OPEN_SAVE_FAILED;
            }
            final String said = told;
            MAIN.post(new Runnable() { @Override public void run() { Toast.makeText(activity, said, Toast.LENGTH_LONG).show(); } });
        } });
    }

    static void saveCopy(final Activity activity, final AcpOutputsCache.Copy copy, boolean secretHint) {
        if (secretHint) confirmSecret(activity, AcpWording.SECRET_SAVE, new Runnable() { @Override public void run() { saveCopy(activity, copy); } });
        else saveCopy(activity, copy);
    }

    /** Runs the fetch of a stored picture of the conversation: at most {@link AcpMediaFetch#MAX_PARALLEL} at a time, the rest wait their turn. */
    static void backgroundMedia(Runnable task) { MEDIA.submit(task); }

    /** Runs {@code task} off the main thread (the screens of this feature share one pool). */
    static void background(Runnable task) { WORKERS.submit(task); }

    /** Runs {@code task} on the main thread. */
    static void main(Runnable task) { MAIN.post(task); }
}
