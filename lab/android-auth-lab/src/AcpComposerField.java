package com.vokativ.phoneagent.authlab;

import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.ContentInfo;
import android.view.OnReceiveContentListener;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import android.view.inputmethod.InputConnectionWrapper;
import android.view.inputmethod.InputContentInfo;
import android.widget.EditText;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;

/**
 * The message box, which also takes a picture: pasted from the clipboard or sent by the keyboard (its clipboard strip, a sticker or GIF key, a copied
 * screenshot). The owner, 12 November 2026 (R4-11) and have it go through Add photo. The picture is
 * handed to the screen as bytes, and the screen prepares it as it prepares a picked photo (turned upright, scaled, made a JPEG that fits the request): this
 * class only receives.
 *
 * <p>Android 12 and later (API 31): the platform's receive-content listener takes pasted and keyboard content alike; text goes on to the box as before.
 * Android 10 and 11 (the client's minSdk is 29): there is no such listener, so the keyboard's {@code commitContent} is answered through the input
 * connection, and a Paste of an image clip is caught in {@link #onTextContextMenuItem}.
 *
 * <p>The bytes are read at once, in the callback: a keyboard grants its picture's address only until the callback returns. A picture bigger than
 * {@link #MAX_BYTES} is refused as too large without being read further.
 */
final class AcpComposerField extends EditText {
    /** What the box accepts besides text: any picture. The keyboard is told these types (the platform adds text itself). */
    private static final String[] IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/heic", "image/heif", "image/bmp"};
    /** A picture bigger than this is not read: it could not be sent anyway (the request limit is a few MiB, and a photo is made smaller first). */
    static final int MAX_BYTES = 24 << 20;

    interface Receiver {
        /** A picture arrived. {@code data} is the file as it is (any format a keyboard or the clipboard offers); the screen decodes it. Main thread. */
        void image(byte[] data);

        /** A picture arrived but is too big to read, or cannot be read. Main thread. */
        void unreadable(boolean tooBig);
    }

    private Receiver receiver;

    AcpComposerField(Context context) {
        super(context);
        if (Build.VERSION.SDK_INT >= 31) {
            setOnReceiveContentListener(new String[] {"text/*", "image/*"}, new OnReceiveContentListener() {
                @Override public ContentInfo onReceiveContent(View view, ContentInfo payload) {
                    ClipData clip = payload.getClip();
                    ClipData rest = null; // what is not a picture goes on to the box as usual (text)
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        ClipData.Item item = clip.getItemAt(i);
                        if (item.getUri() != null && isImage(clip.getDescription(), item)) {
                            take(item.getUri());
                        } else if (rest == null) {
                            rest = new ClipData(clip.getDescription(), item);
                        } else {
                            rest.addItem(item);
                        }
                    }
                    if (rest == null) return null;
                    return rest.getItemCount() == clip.getItemCount() ? payload : new ContentInfo.Builder(payload).setClip(rest).build();
                }
            });
        }
    }

    void onImage(Receiver receiver) { this.receiver = receiver; }

    /** True when the clip item is a picture: the clip says an image type, or the address's own type does. */
    private boolean isImage(ClipDescription description, ClipData.Item item) {
        if (description != null && description.hasMimeType("image/*")) return true;
        String type = getContext().getContentResolver().getType(item.getUri());
        return type != null && type.startsWith("image/");
    }

    /** Reads the picture behind {@code uri} now and gives it to the screen. */
    private void take(Uri uri) {
        if (receiver == null || uri == null) return;
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (InputStream in = getContext().getContentResolver().openInputStream(uri)) {
            if (in == null) { receiver.unreadable(false); return; }
            byte[] buffer = new byte[16384];
            int n;
            while ((n = in.read(buffer)) > 0) {
                out.write(buffer, 0, n);
                if (out.size() > MAX_BYTES) { receiver.unreadable(true); return; }
            }
        } catch (IOException | RuntimeException unreadable) { // a revoked or missing address
            receiver.unreadable(false);
            return;
        }
        if (out.size() > 0) receiver.image(out.toByteArray()); else receiver.unreadable(false);
    }

    /** Android 10 and 11: the keyboard's picture arrives as commitContent; the box says which types it takes. */
    @Override public InputConnection onCreateInputConnection(EditorInfo info) {
        InputConnection base = super.onCreateInputConnection(info);
        if (base == null || Build.VERSION.SDK_INT >= 31) return base; // 31 and later: the platform wraps the connection for the listener
        info.contentMimeTypes = IMAGE_TYPES;
        return new InputConnectionWrapper(base, false) {
            @Override public boolean commitContent(InputContentInfo content, int flags, Bundle options) {
                boolean granted = (flags & InputConnection.INPUT_CONTENT_GRANT_READ_URI_PERMISSION) != 0;
                try {
                    if (granted) content.requestPermission();
                    take(content.getContentUri());
                    return true;
                } catch (RuntimeException refused) {
                    return false; // the keyboard's address cannot be used: the keyboard may try its own fallback
                } finally {
                    if (granted) { try { content.releasePermission(); } catch (RuntimeException already) { /* released */ } }
                }
            }
        };
    }

    /** Android 10 and 11: a Paste of a picture on the clipboard. Later versions go through the listener. */
    @Override public boolean onTextContextMenuItem(int id) {
        if (Build.VERSION.SDK_INT < 31 && (id == android.R.id.paste || id == android.R.id.pasteAsPlainText)) {
            ClipboardManager clipboard = (ClipboardManager) getContext().getSystemService(Context.CLIPBOARD_SERVICE);
            ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
            if (clip != null && clip.getItemCount() > 0 && clip.getItemAt(0).getUri() != null && isImage(clip.getDescription(), clip.getItemAt(0))) {
                take(clip.getItemAt(0).getUri());
                return true;
            }
        }
        return super.onTextContextMenuItem(id);
    }
}
