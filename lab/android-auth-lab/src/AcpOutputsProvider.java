package com.vokativ.phoneagent.authlab;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Hands the agent's files, once the phone has fetched them, to other apps and to the PDF screen (docs/ACP_CLIENT.md "Opening what the agent made").
 * Our build has no AndroidX, so there is no {@code FileProvider}: this is the small provider of our own. {@code exported=false} with
 * {@code grantUriPermissions=true}: nothing outside this app reads it without an exact per-intent grant ({@code FLAG_GRANT_READ_URI_PERMISSION} and a
 * {@code ClipData}), and the app's own processes (the PDF screen) read it as the same user.
 *
 * It serves only a complete copy made by {@link AcpOutputsCache}, named by an opaque random token ({@code content://<authority>/<token>/<name>}: the name
 * after the token is only for the receiving app to see; the display name it is shown comes from the record, never from the address). Read only; the
 * columns are {@link OpenableColumns}. A path is never built from the address: the token is looked up in the cache's folder.
 */
public final class AcpOutputsProvider extends ContentProvider {
    /** The manifest's authority: the application id of this install, so the lab app, its test copy and the Google Play app can be on one device. */
    static String authority(Context context) { return context.getPackageName() + ".outputs"; }
    private static AcpOutputsCache shared;

    @Override public boolean onCreate() {
        final Context context = getContext();
        if (context != null) {
            new Thread(new Runnable() { @Override public void run() { cache(context).purgeExpired(); } }, "outputs-purge").start(); // an expired copy goes at app start
        }
        return true;
    }

    static synchronized AcpOutputsCache cache(Context context) {
        if (shared == null) {
            shared = new AcpOutputsCache(new File(context.getCacheDir(), "outputs"), new AcpOutputsCache.Clock() {
                @Override public long now() { return System.currentTimeMillis(); }
            });
        }
        return shared;
    }

    /** The content address of a copy: the token, then its name (percent-encoded by {@link Uri}). */
    static Uri uri(Context context, AcpOutputsCache.Copy copy) {
        return new Uri.Builder().scheme("content").authority(authority(context)).appendPath(copy.token).appendPath(copy.name).build();
    }

    /** The task was deleted: its copies go (any thread). */
    static void purgeSession(Context context, String backend, String session) { cache(context).purgeSession(backend, session); }

    /** The phone unpaired (backend null: everything): the copies go (any thread). */
    static void purgeBackend(Context context, String backend) { cache(context).purgeBackend(backend); }

    /** The device pin of the phone's live pairing: null when it holds none, the device refused it (it is marked revoked on disk too, so this holds after a restart), or the link cannot start. */
    static String livePin(Context context) {
        try {
            Link link = Link.App.get(context);
            return PhoneLink.livePin(link.paired(), link.connection());
        } catch (java.io.IOException cannotStart) {
            return null;
        }
    }

    /**
     * Whether copies may be used now ({@link AcpOutputsCache#admit}). With a live pairing the copies of any other pairing go (a copy is bound to the pairing it was fetched under) and true
     * is returned. With none, or one the device refused, every copy goes at once and false is returned: nothing the agent made is opened, saved, shared or served to a receiving app's
     * earlier grant until the phone is paired again. A pairing restored from disk that the device has not answered yet is denied (false) and nothing is purged: it is not known to be refused.
     */
    static boolean pairedNow(Context context) {
        try {
            Link link = Link.App.get(context);
            PhoneLink.Pairing pairing = link.paired();
            PhoneLink.Connection connection = link.connection();
            return cache(context).admit(PhoneLink.standing(pairing, connection), PhoneLink.livePin(pairing, connection));
        } catch (java.io.IOException cannotStart) {
            return false; // the link could not start: nothing is known, so nothing is served and nothing is purged
        }
    }

    /**
     * For a screen that resumes work after the process died (a Save as whose picker returns into a new process), off the main thread: a pairing restored from disk and not yet answered is
     * first asked once whether the device still knows this phone ({@link PhoneLink#revalidate}), so that {@link #pairedNow} is not the first judge of a pairing nobody has asked yet: it
     * purges every copy when the pairing is not live. REFUSED: the pairing is gone or refused (the copies were purged when it was refused). UNANSWERED: the device could not be asked;
     * nothing is purged, nothing is served. A link that cannot start settles nothing either.
     */
    static PhoneLink.Revalidation revalidate(Context context) {
        try {
            return Link.App.get(context).revalidate();
        } catch (java.io.IOException cannotStart) {
            return PhoneLink.Revalidation.UNANSWERED;
        }
    }

    private AcpOutputsCache.Copy copyOf(Uri uri) {
        if (getContext() == null || !authority(getContext()).equals(uri.getAuthority())) return null;
        Context context = getContext();
        if (context == null || !pairedNow(context)) return null;
        AcpOutputsCache.Copy copy = cache(context).openAddress(uri.getPathSegments());
        return AcpOutputsCache.servable(copy, livePin(context)) ? copy : null;
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        AcpOutputsCache.Copy copy = copyOf(uri);
        if (copy == null) return null;
        String[] columns = projection == null ? new String[] {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE} : projection;
        MatrixCursor cursor = new MatrixCursor(columns, 1);
        cursor.addRow(AcpOutputsCache.row(copy, columns));
        return cursor;
    }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!AcpOutputsCache.readOnly(mode)) throw new SecurityException("read only");
        AcpOutputsCache.Copy copy = copyOf(uri);
        if (copy == null) throw new FileNotFoundException("not found");
        return ParcelFileDescriptor.open(copy.file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override public String getType(Uri uri) {
        AcpOutputsCache.Copy copy = copyOf(uri);
        return copy == null ? null : AcpFileTypes.shareMime(copy.name);
    }

    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException("read only"); }

    @Override public int delete(Uri uri, String selection, String[] selectionArgs) { throw new UnsupportedOperationException("read only"); }

    @Override public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) { throw new UnsupportedOperationException("read only"); }
}
