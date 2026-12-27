package com.vokativ.phoneagent.authlab;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Environment;
import android.provider.MediaStore;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Saving a copy of the agent's file for good (docs/ACP_CLIENT.md "Opening what the agent made"). {@link #toPhone}: through {@code MediaStore}, which needs
 * no storage permission: pictures to {@code Pictures/Sminarium}, everything else to {@code Download/Sminarium}, with {@code IS_PENDING} set while it is
 * written (no other app sees half a file); a name that exists becomes {@code name (1).ext}, never an overwrite (the system does that). {@link #askWhere}
 * and {@link #writeTo}: "Save as...", the user picks the place with the system's {@code ACTION_CREATE_DOCUMENT}, Drive included. A saved copy is the user's:
 * the app never deletes it. Both write from the cache copy that {@link AcpOutputsCache} holds; they run off the main thread.
 */
final class AcpSave {
    static final String FOLDER = AcpWording.SAVE_FOLDER;

    private AcpSave() { }

    /** A picture goes to Pictures, everything else to Downloads. */
    static boolean toPictures(String name) { return AcpFileTypes.kind(name) == AcpFileTypes.PICTURE; }

    /** Saves {@code source} as {@code name} and returns where it went (a MediaStore address); {@link IOException} if it could not be written (nothing is left behind). */
    static Uri toPhone(Context context, File source, String name) throws IOException {
        String clean = AcpFileTypes.cleanName(name);
        boolean picture = toPictures(clean);
        ContentResolver resolver = context.getContentResolver();
        ContentValues values = new ContentValues();
        values.put(MediaStore.MediaColumns.DISPLAY_NAME, clean);
        values.put(MediaStore.MediaColumns.MIME_TYPE, AcpFileTypes.shareMime(clean));
        values.put(MediaStore.MediaColumns.RELATIVE_PATH, (picture ? Environment.DIRECTORY_PICTURES : Environment.DIRECTORY_DOWNLOADS) + "/" + FOLDER);
        values.put(MediaStore.MediaColumns.IS_PENDING, 1);
        Uri collection = picture ? MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY) : MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
        Uri target = resolver.insert(collection, values);
        if (target == null) throw new IOException("the phone would not make the file");
        boolean done = false;
        try {
            writeTo(context, target, source);
            ContentValues finished = new ContentValues();
            finished.put(MediaStore.MediaColumns.IS_PENDING, 0);
            if (resolver.update(target, finished, null, null) < 1) throw new IOException("the phone would not finish the file");
            done = true;
            return target;
        } finally {
            if (!done) {
                try { resolver.delete(target, null, null); } catch (RuntimeException ignored) { /* nothing more to undo */ }
            }
        }
    }

    /** The system's "save to" screen for {@code name}; the caller sends the intent with {@code startActivityForResult} and gives the result to {@link #writeTo}. */
    static Intent askWhere(String name) {
        String clean = AcpFileTypes.cleanName(name);
        return new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType(AcpFileTypes.shareMime(clean)).putExtra(Intent.EXTRA_TITLE, clean);
    }

    /** Copies {@code source} into {@code destination} (an address the system gave); the stream is closed. */
    static void writeTo(Context context, Uri destination, File source) throws IOException {
        OutputStream out = context.getContentResolver().openOutputStream(destination, "wt");
        if (out == null) throw new IOException("the place would not open");
        try (InputStream in = new FileInputStream(source); OutputStream sink = out) {
            byte[] buffer = new byte[64 * 1024];
            for (int n; (n = in.read(buffer)) > 0; ) sink.write(buffer, 0, n);
        }
    }
}
