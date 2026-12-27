package com.vokativ.phoneagent.authlab;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.ImageFormat;
import android.graphics.Matrix;
import android.graphics.RectF;
import android.graphics.SurfaceTexture;
import android.hardware.camera2.CameraAccessException;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.media.Image;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.net.Uri;
import android.os.Looper;
import android.provider.Settings;
import android.text.Editable;
import android.text.InputFilter;
import android.text.InputType;
import android.text.TextWatcher;
import android.util.Size;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import com.google.zxing.BinaryBitmap;
import com.google.zxing.MultiFormatReader;
import com.google.zxing.NotFoundException;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.Result;
import com.google.zxing.common.HybridBinarizer;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Reads the pairing code (PHONE_CLIENT.md section 6, step A5): Camera2 shows the preview and feeds each frame's brightness plane to
 * ZXing's QR reader, and under it the user can type the 6-digit short code (section 3.1) into six boxes that fill as the digits
 * arrive; the sixth digit pairs by itself. That is also the way in when the camera is refused or missing. The answer of a scan is the
 * code's text in the result extra {@link #EXTRA_URI}, only after it parsed as one of this app's pairing codes; any other QR code is
 * ignored with one plain line. The text is a secret for five minutes and is never logged.
 *
 * The screen is built for the owner's review of 27 November 2026: the viewfinder is at most half the height of an upright screen (it
 * keeps the camera's own proportions, so it gets narrower rather than cropped), the six boxes sit right under it, and the page
 * resizes for the keyboard and scrolls the entry into view, so the keypad never covers what the user needs. On its side the camera
 * is on the left and the entry on the right. The boxes are drawn, and the input is one transparent field over them whose text is
 * masked: no screen dump or screen reader sees the digits.
 *
 * The camera is opened only while the screen is visible and closed in onPause. The permission is asked with its reason on the
 * screen first (Wording.CAMERA_REASON); a refusal leaves the boxes, not a dead end.
 */
public final class ScanActivity extends Activity {
    static final String EXTRA_URI = "uri";
    /** Result extra: true when this screen has already paired the phone with a typed short code (the link holds the pairing); the caller only shows the result. */
    static final String EXTRA_PAIRED = "paired";
    private static final int CAMERA_REQUEST = 7;
    private static final String PREFS = "phone_camera", ASKED = "asked"; // asked: the system question was shown at least once
    /** Frames larger than this gain nothing for a QR code of this size and cost decoding time. */
    private static final int MAX_WIDTH = 1280, MAX_HEIGHT = 960;
    /** The short code's length (docs/PHONE_CLIENT.md section 3.1). */
    private static final int CODE_LENGTH = 6;
    /** The viewfinder's largest height as a share of the screen's: half when upright, most of it beside the entry when on its side. */
    private static final float PREVIEW_SHARE_UPRIGHT = 0.5f, PREVIEW_SHARE_SIDEWAYS = 0.8f;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final AtomicBoolean finished = new AtomicBoolean();
    private Preview preview;
    private FrameLayout frame;
    private TextView cameraNote, status;
    private EditText box, addressBox;
    private CodeBoxes boxes;
    private ScrollView scroll;
    private LinearLayout page, entry;
    private HandlerThread thread;
    private Handler background;
    private CameraDevice camera;
    private CameraCaptureSession session;
    private ImageReader reader;
    private Size previewSize;
    private boolean opening;
    private String lastRefused;
    private android.widget.Button askButton, settingsButton, retryButton, addressButton;
    private TextView addressHelp;
    private final java.util.concurrent.ExecutorService worker = java.util.concurrent.Executors.newSingleThreadExecutor();
    /** The typed pairing under way, if any: leaving this screen cancels it until its finish is sent (critical fix check of #162). */
    private volatile PhoneLink.Cancel typing;
    private boolean busy;
    /** After a failure: whether Try again keeps the six digits (nothing was sent to a device, so the code is untouched) or clears them. */
    private boolean failed, retryKeepsCode;
    /** Set when a failure shows its line and Try again: the next layout puts them in view even if no field has the focus. */
    private boolean revealNext;
    private android.app.Dialog explanation;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Ui.secure(this); // the offer, its QR, its short code and the code typed here must not reach any capture
        boolean sideways = getResources().getConfiguration().orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE;
        int pad = Ui.dp(this, 16);
        page = Ui.column(this);
        page.setPadding(pad, pad, pad, pad);
        TextView title = Ui.text(this, Wording.SCAN_TITLE, 22, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        page.addView(title);

        // The camera: the viewfinder, and what the user can do about the camera when it is off.
        LinearLayout cameraPart = Ui.column(this);
        frame = new FrameLayout(this);
        preview = new Preview(this, Math.round(getResources().getDisplayMetrics().heightPixels * (sideways ? PREVIEW_SHARE_SIDEWAYS : PREVIEW_SHARE_UPRIGHT)));
        frame.addView(preview, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        cameraPart.addView(frame, Ui.wide(this, 0));
        cameraNote = Ui.text(this, Wording.CAMERA_REASON, 14, Ui.MUTED, false);
        cameraNote.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        cameraNote.setVisibility(View.GONE);
        cameraPart.addView(cameraNote, Ui.wide(this, 8));
        // Ask (through the popup, never the system dialog on its own) or open the settings.
        askButton = Ui.button(this, Ui.Kind.PRIMARY, Wording.CONTINUE, new View.OnClickListener() {
            @Override public void onClick(View view) { showExplanation(); }
        });
        settingsButton = Ui.button(this, Ui.Kind.PRIMARY, Wording.OPEN_APP_SETTINGS, new View.OnClickListener() {
            @Override public void onClick(View view) {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
            }
        });
        askButton.setVisibility(View.GONE);
        settingsButton.setVisibility(View.GONE);
        cameraPart.addView(askButton, Ui.wide(this, 8));
        cameraPart.addView(settingsButton, Ui.wide(this, 8));

        // The entry: the label, the six boxes, the line that says what is happening, the way to try again, and the odd ways in.
        entry = Ui.column(this);
        entry.addView(Ui.text(this, Wording.CODE_LABEL, 14, Ui.MUTED, false));
        FrameLayout code = new FrameLayout(this);
        boxes = new CodeBoxes(this);
        code.addView(boxes, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        box = codeField();
        code.addView(box, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        entry.addView(code, Ui.wide(this, 6));

        status = Ui.text(this, "", 14, Ui.MUTED, false);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        status.setVisibility(View.GONE);
        entry.addView(status, Ui.wide(this, 8));
        retryButton = Ui.button(this, Ui.Kind.TONAL, Wording.TRY_AGAIN, new View.OnClickListener() {
            @Override public void onClick(View view) { retry(); }
        });
        retryButton.setVisibility(View.GONE);
        entry.addView(retryButton, Ui.wide(this, 8));

        LinearLayout ways = Ui.row(this);
        // Only if the phone cannot find the device by itself (section 3.1): the address and port the device's Pair screen shows under the code.
        addressButton = Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.TYPE_ADDRESS, new View.OnClickListener() {
            @Override public void onClick(View view) { showAddress(); addressBox.requestFocus(); }
        });
        ways.addView(addressButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        entry.addView(ways, Ui.wide(this, 4));
        addressHelp = Ui.text(this, Wording.ADDRESS_HELP, 14, Ui.MUTED, false);
        addressHelp.setVisibility(View.GONE);
        entry.addView(addressHelp, Ui.wide(this, 4));
        addressBox = new EditText(this);
        addressBox.setHint(Wording.ADDRESS_HINT);
        addressBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        addressBox.setSingleLine(true);
        addressBox.setTextSize(14);
        addressBox.setImeOptions(EditorInfo.IME_FLAG_NO_EXTRACT_UI | EditorInfo.IME_FLAG_NO_FULLSCREEN);
        addressBox.setVisibility(View.GONE);
        addressBox.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override public void onFocusChange(View view, boolean has) { if (has) revealEntry(); }
        });
        entry.addView(addressBox, Ui.wide(this, 4));

        if (sideways) { // the camera on the left, the entry on the right
            LinearLayout beside = Ui.row(this);
            beside.setGravity(Gravity.TOP);
            beside.addView(cameraPart, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
            right.leftMargin = pad;
            beside.addView(entry, right);
            page.addView(beside, Ui.wide(this, 8));
        } else {
            page.addView(cameraPart, Ui.wide(this, 8));
            page.addView(entry, Ui.wide(this, 12));
        }

        scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.addView(page);
        // The keyboard comes or goes as padding (the insets) or as a resize (adjustResize), and the entry grows by a line or a button: either way what is in view
        // changes, and once the layout is done the entry is put back in view (not before: the sizes read would be the old ones).
        scroll.getViewTreeObserver().addOnGlobalLayoutListener(new android.view.ViewTreeObserver.OnGlobalLayoutListener() {
            private int room = -1, height = -1;
            @Override public void onGlobalLayout() {
                int nowRoom = scroll.getHeight() - scroll.getPaddingTop() - scroll.getPaddingBottom(), nowHeight = entry.getHeight();
                boolean changed = nowRoom != room || nowHeight != height;
                boolean first = room < 0;
                room = nowRoom;
                height = nowHeight;
                if (changed && !first && (revealNext || box.hasFocus() || addressBox.hasFocus())) { revealNext = false; showEntry(); }
            }
        });
        Ui.fitSystemBars(scroll);
        setContentView(scroll);

        if (!hasCamera() && !everAsked()) showExplanation(); // the first time: explain before Android asks
    }

    /**
     * The one field that takes the digits: transparent and drawn over the boxes, so a tap on the boxes focuses it and the keypad opens.
     * Its text is masked, and what a screen reader or a dump reads is only how many digits are in. The keypad is what the keyboard is
     * asked to show (setRawInputType); the field keeps a text key listener so that a paste is filtered by {@link #codeFilter} instead.
     */
    /**
     * The six boxes' one input field. It refuses a paste where it enters the widget (see {@link #codeField}): the paste menu and the keyboard's
     * paste key, a drop and autofill each call {@code refuse} and change nothing. A named class, so the input method's dump names it
     * (`ScanActivity$CodeField`) the same way in every build; accessibility still reports it as an EditText.
     */
    static final class CodeField extends EditText {
        private final Runnable refuse;

        CodeField(android.content.Context context, Runnable refuse) { super(context); this.refuse = refuse; }

        @Override public boolean onTextContextMenuItem(int id) {
            if (id == android.R.id.paste || id == android.R.id.pasteAsPlainText) { refuse.run(); return true; }
            return super.onTextContextMenuItem(id);
        }

        /** Takes a drag only to refuse its drop with the reason (fix check 2 of #214, D100): nothing dropped reaches the boxes. Never calls super, which would insert it. */
        @Override public boolean onDragEvent(android.view.DragEvent event) {
            if (event.getAction() == android.view.DragEvent.ACTION_DROP) refuse.run();
            return true;
        }

        @Override public void autofill(android.view.autofill.AutofillValue value) { refuse.run(); }
    }

    private EditText codeField() {
        // Paste is stopped here, where it enters the widget, before Android splits a clip into separate edits (Android 11's TextView.paste and
        // 12's TextViewOnReceiveContentListener insert each clip item on its own, so a clip of six one-digit items would pass the one-character
        // filter below; fix check 1 of PR #214). The paste menu and the keyboard's paste key come through onTextContextMenuItem on every version;
        // a drop, and on Android 12+ any content an input method or another app sends, through the content listener and the drag event; autofill
        // through autofill(). Each is refused with the sentence that says why. The filter stays as the second line for text that arrives some other way.
        final EditText field = new CodeField(this, new Runnable() { @Override public void run() { refusePaste(); } });
        field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        if (android.os.Build.VERSION.SDK_INT >= 31) {
            field.setOnReceiveContentListener(new String[] {android.content.ClipDescription.MIMETYPE_TEXT_PLAIN}, new android.view.OnReceiveContentListener() {
                @Override public android.view.ContentInfo onReceiveContent(View view, android.view.ContentInfo payload) { refusePaste(); return null; }
            });
        }
        field.setBackground(null);
        field.setPadding(0, 0, 0, 0);
        field.setTextColor(android.graphics.Color.TRANSPARENT);
        field.setCursorVisible(false);
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        field.setRawInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        field.setTransformationMethod(new AlwaysMasked()); // the stock password mask shows the last character for a moment when Show passwords is on (the default on Android 11)
        field.setImeOptions(EditorInfo.IME_ACTION_DONE | EditorInfo.IME_FLAG_NO_EXTRACT_UI | EditorInfo.IME_FLAG_NO_FULLSCREEN);
        field.setFilters(new InputFilter[] { codeFilter() });
        field.setLongClickable(false);
        field.setContentDescription(Wording.codeProgress(0));
        field.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence text, int start, int count, int after) { }
            @Override public void onTextChanged(CharSequence text, int start, int before, int count) { }
            @Override public void afterTextChanged(Editable text) { codeChanged(text.toString()); }
        });
        field.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override public void onFocusChange(View view, boolean has) { boxes.setFocused(has); if (has) revealEntry(); }
        });
        field.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) { revealEntry(); } // a tap on the focused field brings the keypad back; the page follows it
        });
        field.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override public boolean onEditorAction(TextView view, int action, KeyEvent event) {
                if (action != EditorInfo.IME_ACTION_DONE && (event == null || event.getKeyCode() != KeyEvent.KEYCODE_ENTER)) return false;
                typeCode(view.getText().toString()); // fewer than six digits: the sentence that says so; six: the same as when the sixth was typed
                return true;
            }
        });
        return field;
    }

    /** Says why nothing pasted is taken (owner, 12 December 2026, D100). */
    private void refusePaste() { say(Wording.CODE_NOT_PASTED, true); }

    /**
     * What the field accepts: digits typed one at a time, at most six. Anything that arrives as more than one character at once (a paste, a
     * suggestion, autofill) is refused whole with a sentence that says why, and nothing is sent: any app can write the clipboard and advertise a
     * pairing service of its own, so a pasted code or link could pair this phone with that app's device (critical pairing review, 11 December
     * 2026, and the review round of PR #214; owner, 12 December 2026). The code comes from the user's eyes or the camera.
     */
    private InputFilter codeFilter() {
        return new InputFilter() {
            @Override public CharSequence filter(CharSequence source, int start, int end, android.text.Spanned dest, int dstart, int dend) {
                final String given = source.subSequence(start, end).toString();
                if (given.length() > 1) { // anything else that is not one key: refused whole, and the user is told why
                    main.post(new Runnable() { @Override public void run() { refusePaste(); } });
                    return "";
                }
                int room = Math.max(0, CODE_LENGTH - (dest.length() - (dend - dstart)));
                String digits = digitsOf(given, room);
                return digits.equals(given) ? null : digits;
            }
        };
    }


    /** Shows a dot for every character, always: no last-digit reveal, so a dump or a screen reader never holds a digit. */
    private static final class AlwaysMasked implements android.text.method.TransformationMethod {
        @Override public CharSequence getTransformation(final CharSequence source, View view) {
            return new CharSequence() {
                @Override public int length() { return source.length(); }
                @Override public char charAt(int index) { return '\u2022'; }
                @Override public CharSequence subSequence(int start, int end) { return new String(new char[end - start]).replace('\0', '\u2022'); }
                @Override public String toString() { return subSequence(0, length()).toString(); }
            };
        }
        @Override public void onFocusChanged(View view, CharSequence sourceText, boolean focused, int direction, android.graphics.Rect previouslyFocusedRect) { }
    }

    /** The ASCII digits of {@code text}, at most {@code max} of them. */
    private static String digitsOf(CharSequence text, int max) {
        StringBuilder digits = new StringBuilder();
        for (int i = 0; i < text.length() && digits.length() < max; i++) {
            char c = text.charAt(i);
            if (c >= '0' && c <= '9') digits.append(c);
        }
        return digits.toString();
    }

    /** The digits changed: the boxes follow, an earlier failure is over, and the sixth digit pairs without a button. */
    private void codeChanged(String digits) {
        boxes.setDigits(digits);
        box.setContentDescription(Wording.codeProgress(digits.length()));
        if (failed) clearFailure();
        if (digits.length() == CODE_LENGTH) typeCode(digits);
    }

    private void showKeypad() {
        box.requestFocus();
        InputMethodManager keyboard = getSystemService(InputMethodManager.class);
        if (keyboard != null) keyboard.showSoftInput(box, 0);
    }

    private void hideKeypad() {
        InputMethodManager keyboard = getSystemService(InputMethodManager.class);
        if (keyboard != null) keyboard.hideSoftInputFromWindow(box.getWindowToken(), 0);
    }

    /** Puts the entry (the boxes, what is said under them, the way to try again) in view, after the layout that is under way: on a focus and a tap. */
    private void revealEntry() {
        scroll.post(new Runnable() { @Override public void run() { showEntry(); } });
    }

    private void showEntry() {
        int visible = scroll.getHeight() - scroll.getPaddingTop() - scroll.getPaddingBottom();
        View target = addressBox.hasFocus() ? addressBox : entry; // the focused address field, else the boxes and what is under them
        int top = 0;
        for (View up = target; up != page && up != null; up = (View) up.getParent()) top += up.getTop();
        int bottom = top + target.getHeight() + page.getPaddingBottom();
        scroll.smoothScrollTo(0, Math.max(0, Math.min(top, bottom - visible))); // all of it if it fits, else from its top
    }

    /** A line under the boxes: what is happening ({@code bad} false) or what went wrong. */
    private void say(String text, boolean bad) {
        status.setTextColor(bad ? Ui.BAD : Ui.MUTED);
        status.setText(text);
        status.setVisibility(View.VISIBLE);
    }

    /** A pairing attempt ended without a pairing: the reason, the boxes in the error colour if the code itself is in question, and Try again. */
    private void fail(String message, boolean keepCode) {
        failed = true;
        retryKeepsCode = keepCode;
        boxes.setError(!keepCode);
        say(message, true);
        retryButton.setVisibility(View.VISIBLE);
        revealNext = true; // what went wrong and the way to try again are put in view once they are laid out, keyboard or not
    }

    private void clearFailure() {
        failed = false;
        boxes.setError(false);
        status.setVisibility(View.GONE);
        retryButton.setVisibility(View.GONE);
    }

    /** Try again: with the same six digits when nothing reached a device (the address was missing or wrong), else with empty boxes and the keypad. */
    private void retry() {
        if (busy) return;
        boolean keep = retryKeepsCode && box.length() == CODE_LENGTH;
        clearFailure();
        lastRefused = null;
        if (keep) { typeCode(box.getText().toString()); return; }
        box.setText("");
        showKeypad();
    }

    // --- the permission: explain, then ask ------------------------------------------------------------------------------------------

    private boolean everAsked() { return getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(ASKED, false); }

    /**
     * The explanation is a modal of its own, closed before the system question is asked, so two permission windows never stack and the reason is
     * never hidden under Android's dialog. Continue is the only way to the system question; Not now, Back and a tap outside close it and ask nothing.
     */
    private void showExplanation() {
        if (explanation != null && explanation.isShowing()) return;
        final android.app.Dialog dialog = new android.app.Dialog(this);
        dialog.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE);
        LinearLayout card = Ui.column(this);
        int pad = Ui.dp(this, 24);
        card.setPadding(pad, pad, pad, Ui.dp(this, 12));
        android.graphics.drawable.GradientDrawable shape = new android.graphics.drawable.GradientDrawable();
        shape.setColor(Ui.SURFACE);
        shape.setCornerRadius(Ui.dp(this, Ui.RADIUS_CARD + 4));
        card.setBackground(shape);
        TextView title = Ui.text(this, Wording.SCAN_CODE, Ui.SP_HEADING + 2, Ui.TEXT, true);
        title.setAccessibilityHeading(true);
        card.addView(title);
        card.addView(Ui.text(this, Wording.CAMERA_REASON, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 12));
        card.addView(Ui.text(this, Wording.ANDROID_WILL_ASK, Ui.SP_BODY, Ui.TEXT, false), Ui.wide(this, 8));
        card.addView(Ui.button(this, Ui.Kind.PRIMARY, Wording.CONTINUE, new View.OnClickListener() {
            @Override public void onClick(View view) {
                dialog.dismiss(); // gone before Android's own question is asked
                main.post(new Runnable() { @Override public void run() { askAndroid(); } });
            }
        }), Ui.wide(this, 20));
        card.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.NOT_NOW, new View.OnClickListener() {
            @Override public void onClick(View view) { dialog.cancel(); }
        }), Ui.wide(this, 4));
        card.setForceDarkAllowed(false);
        dialog.setContentView(card);
        dialog.setCanceledOnTouchOutside(true);
        dialog.setOnCancelListener(new android.content.DialogInterface.OnCancelListener() {
            @Override public void onCancel(android.content.DialogInterface closed) { showCameraState(); }
        });
        if (dialog.getWindow() != null) {
            dialog.getWindow().setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(android.graphics.Color.TRANSPARENT));
            dialog.getWindow().setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        }
        explanation = dialog;
        dialog.show();
    }

    private void askAndroid() {
        if (isFinishing() || hasCamera()) { showCameraState(); return; }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean(ASKED, true).apply(); // from now on "refused for good" can be told from "never asked"
        requestPermissions(new String[] {Manifest.permission.CAMERA}, CAMERA_REQUEST);
    }

    /**
     * What the screen says and offers for the camera now: only the viewfinder when it works; the reason and a way to ask while it was never asked or the
     * user said Not now; "not allowed" with a way to ask again after one refusal; "not allowed" with the app's settings after a refusal for good
     * (Android no longer shows its question). The six boxes are there in every case.
     */
    private void showCameraState() {
        if (hasCamera()) {
            cameraNote.setVisibility(View.GONE);
            askButton.setVisibility(View.GONE);
            settingsButton.setVisibility(View.GONE);
            frame.setVisibility(View.VISIBLE);
            return;
        }
        frame.setVisibility(View.GONE);
        boolean asked = everAsked();
        boolean forGood = asked && !shouldShowRequestPermissionRationale(Manifest.permission.CAMERA);
        cameraNote.setText(asked ? Wording.CAMERA_NOT_ALLOWED : Wording.CAMERA_REASON);
        cameraNote.setVisibility(View.VISIBLE);
        askButton.setVisibility(forGood ? View.GONE : View.VISIBLE);
        settingsButton.setVisibility(forGood ? View.VISIBLE : View.GONE);
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code != CAMERA_REQUEST) return;
        showCameraState();
        if (hasCamera() && preview.isAvailable()) openCamera();
    }

    @Override protected void onResume() {
        super.onResume();
        if (explanation == null || !explanation.isShowing()) showCameraState(); // back from the app's settings, or from anywhere: ask Android again what is allowed
        thread = new HandlerThread("scan-camera");
        thread.start();
        background = new Handler(thread.getLooper());
        if (hasCamera()) {
            if (preview.isAvailable()) openCamera();
            else preview.setSurfaceTextureListener(new TextureView.SurfaceTextureListener() {
                @Override public void onSurfaceTextureAvailable(SurfaceTexture surface, int width, int height) { openCamera(); }
                @Override public void onSurfaceTextureSizeChanged(SurfaceTexture surface, int width, int height) { preview.fit(ScanActivity.this, previewSize); }
                @Override public boolean onSurfaceTextureDestroyed(SurfaceTexture surface) { return true; }
                @Override public void onSurfaceTextureUpdated(SurfaceTexture surface) { }
            });
        }
    }

    @Override protected void onDestroy() {
        PhoneLink.Cancel running = typing;
        if (running != null) running.cancel(); // Back, a rotation: an unfinished typed pairing stops here and holds nothing up
        worker.shutdownNow();
        super.onDestroy();
    }

    @Override protected void onPause() {
        if (explanation != null && explanation.isShowing()) explanation.dismiss();
        closeCamera();
        if (thread != null) { thread.quitSafely(); thread = null; background = null; }
        super.onPause();
    }

    private boolean hasCamera() { return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED; }

    // --- the other way in: the address --------------------------------------------------------------------------------------

    private void showAddress() {
        addressButton.setVisibility(View.GONE);
        addressHelp.setVisibility(View.VISIBLE);
        addressBox.setVisibility(View.VISIBLE);
    }

    /**
     * Pairs with the short code typed in the boxes (docs/PHONE_CLIENT.md section 3.1): looks for the device by mDNS, or at the address typed
     * under it, and runs the exchange off the main thread. On success the result tells the caller the link already holds the pairing; on a
     * failure this screen stays, says why in plain words, offers Try again and, if the device could not be found, the address field.
     */
    private void typeCode(final String typed) {
        if (busy || finished.get()) return; // one pairing at a time: a scanned code already ended this screen
        final String code;
        try {
            code = ShortCode.normalise(typed);
        } catch (IOException notACode) {
            say(Wording.sentence(notACode.getMessage()), true);
            return;
        }
        final String address = addressBox.getText().toString().trim();
        final List<PhoneLink.Target> typedPlace = new ArrayList<>();
        if (!address.isEmpty()) {
            PhoneLink.Target place = PhoneLink.Target.parse(address);
            if (place == null) {
                showAddress();
                fail(Wording.BAD_ADDRESS, true);
                return;
            }
            typedPlace.add(place);
        }
        busy = true;
        box.setEnabled(false);
        hideKeypad();
        say(Wording.FINDING, false);
        final android.content.Context app = getApplicationContext();
        final String phoneName = android.os.Build.MODEL == null || android.os.Build.MODEL.trim().isEmpty() ? Wording.PHONE_NAME_FALLBACK : android.os.Build.MODEL.trim();
        final PhoneLink.Cancel cancel = new PhoneLink.Cancel();
        typing = cancel;
        worker.submit(new Runnable() { @Override public void run() {
            final List<PhoneLink.Target> places = typedPlace.isEmpty() ? PairFinder.find(app, 6000, PhoneLink.MAX_TARGETS) : typedPlace;
            if (places.isEmpty()) { ended(null, Wording.NOT_FOUND, true); return; }
            main.post(new Runnable() { @Override public void run() { say(Wording.PAIRING, false); } });
            try {
                Link.App.get(app).pairWithCode(code, places, phoneName, cancel);
                ended(Boolean.TRUE, null, false);
            } catch (IOException error) {
                ended(null, Wording.sentence(error.getMessage()), false);
            }
        } });
    }

    /** Back on the main thread: the pairing is done (finish with the result) or the screen says why not and can be used again. */
    private void ended(final Boolean paired, final String message, final boolean offerAddress) {
        main.post(new Runnable() { @Override public void run() {
            busy = false;
            box.setEnabled(true);
            if (paired != null) {
                if (!finished.compareAndSet(false, true)) return;
                setResult(RESULT_OK, new Intent().putExtra(EXTRA_PAIRED, true));
                finish();
                return;
            }
            fail(message, offerAddress);
            if (offerAddress) showAddress();
        } });
    }

    /**
     * Returns the text if it is one of this app's pairing codes; otherwise says so and keeps scanning. While a typed code is pairing
     * ({@link #busy}) a scanned link is ignored (review of #162): one pairing at a time, so the phone never ends up with a second
     * device in place of the one the screen reports.
     */
    private void offer(String text) {
        if (busy) return;
        String trimmed = text == null ? "" : text.trim();
        try {
            PhoneLink.Offer.parse(trimmed);
        } catch (IOException notOurs) {
            if (!trimmed.equals(lastRefused)) { lastRefused = trimmed; say(Wording.NOT_OUR_CODE, true); }
            return;
        }
        if (!finished.compareAndSet(false, true)) return;
        setResult(RESULT_OK, new Intent().putExtra(EXTRA_URI, trimmed));
        finish();
    }

    // --- the camera ---------------------------------------------------------------------------------------------------------------

    private synchronized void openCamera() {
        if (opening || camera != null || background == null || !hasCamera()) return;
        try {
            CameraManager manager = getSystemService(CameraManager.class);
            String id = chooseCamera(manager);
            if (id == null) { cameraUnavailable(); return; }
            CameraCharacteristics characteristics = manager.getCameraCharacteristics(id);
            StreamConfigurationMap map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
            if (map == null) { cameraUnavailable(); return; }
            previewSize = chooseSize(map.getOutputSizes(SurfaceTexture.class), map.getOutputSizes(ImageFormat.YUV_420_888));
            if (previewSize == null) { cameraUnavailable(); return; }
            preview.setAspect(previewSize);
            preview.fit(this, previewSize);
            reader = ImageReader.newInstance(previewSize.getWidth(), previewSize.getHeight(), ImageFormat.YUV_420_888, 2);
            reader.setOnImageAvailableListener(new FrameListener(), background);
            opening = true;
            manager.openCamera(id, new CameraDevice.StateCallback() {
                @Override public void onOpened(CameraDevice opened) {
                    synchronized (ScanActivity.this) {
                        opening = false;
                        if (reader == null) { opened.close(); return; } // paused while the camera was opening
                        camera = opened;
                    }
                    startSession(opened);
                }
                @Override public void onDisconnected(CameraDevice lost) { lost.close(); opening = false; camera = null; }
                @Override public void onError(CameraDevice broken, int error) { broken.close(); opening = false; camera = null; main.post(new Runnable() { @Override public void run() { cameraUnavailable(); } }); }
            }, background);
        } catch (CameraAccessException | SecurityException | IllegalArgumentException unavailable) {
            opening = false;
            cameraUnavailable();
        }
    }

    /** The back camera if there is one, else the first one; null if the device has none. */
    private static String chooseCamera(CameraManager manager) throws CameraAccessException {
        String first = null;
        for (String id : manager.getCameraIdList()) {
            Integer facing = manager.getCameraCharacteristics(id).get(CameraCharacteristics.LENS_FACING);
            if (facing != null && facing == CameraCharacteristics.LENS_FACING_BACK) return id;
            if (first == null) first = id;
        }
        return first;
    }

    /** The largest size within the limits that both the preview surface and the frame reader offer. */
    private static Size chooseSize(Size[] forPreview, Size[] forFrames) {
        List<Size> common = new ArrayList<>();
        if (forPreview == null || forFrames == null) return null;
        for (Size size : forPreview) {
            if (size.getWidth() > MAX_WIDTH || size.getHeight() > MAX_HEIGHT) continue;
            for (Size other : forFrames) if (other.equals(size)) { common.add(size); break; }
        }
        if (common.isEmpty()) return null;
        return Collections.max(common, new Comparator<Size>() {
            @Override public int compare(Size a, Size b) { return Long.compare((long) a.getWidth() * a.getHeight(), (long) b.getWidth() * b.getHeight()); }
        });
    }

    private synchronized void startSession(final CameraDevice opened) {
        if (camera != opened || reader == null) { opened.close(); return; }
        try {
            SurfaceTexture texture = preview.getSurfaceTexture();
            if (texture == null) { opened.close(); camera = null; return; }
            texture.setDefaultBufferSize(previewSize.getWidth(), previewSize.getHeight());
            final Surface shown = new Surface(texture);
            final Surface frameSurface = reader.getSurface();
            final CaptureRequest.Builder request = opened.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
            request.addTarget(shown);
            request.addTarget(frameSurface);
            request.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE);
            opened.createCaptureSession(java.util.Arrays.asList(shown, frameSurface), new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession configured) {
                    synchronized (ScanActivity.this) {
                        if (camera != opened) { configured.close(); return; } // closed while configuring
                        session = configured;
                    }
                    try { configured.setRepeatingRequest(request.build(), null, background); }
                    catch (CameraAccessException | IllegalStateException closed) { /* the camera went away: onPause or onDisconnected handles it */ }
                }
                @Override public void onConfigureFailed(CameraCaptureSession failed) { main.post(new Runnable() { @Override public void run() { cameraUnavailable(); } }); }
            }, background);
        } catch (CameraAccessException | IllegalStateException failed) {
            main.post(new Runnable() { @Override public void run() { cameraUnavailable(); } });
        }
    }

    private synchronized void closeCamera() {
        if (session != null) { session.close(); session = null; }
        if (camera != null) { camera.close(); camera = null; }
        if (reader != null) { reader.close(); reader = null; }
        opening = false;
    }

    private void cameraUnavailable() {
        frame.setVisibility(View.GONE);
        cameraNote.setText(Wording.CAMERA_UNAVAILABLE);
        cameraNote.setVisibility(View.VISIBLE);
    }

    /** Decodes the newest frame on the camera thread; a frame without a code is dropped. */
    private final class FrameListener implements ImageReader.OnImageAvailableListener {
        private final MultiFormatReader decoder = Qr.reader();

        @Override public void onImageAvailable(ImageReader source) {
            Image image = null;
            try {
                image = source.acquireLatestImage();
                if (image == null || finished.get()) return;
                Image.Plane luminance = image.getPlanes()[0]; // the Y plane of YUV_420_888 is the grey image
                ByteBuffer buffer = luminance.getBuffer();
                int rowStride = luminance.getRowStride(), width = image.getWidth(), height = image.getHeight();
                byte[] data = new byte[buffer.remaining()];
                buffer.get(data);
                if (data.length < rowStride * (height - 1) + width) return; // a short plane: skip the frame
                BinaryBitmap bitmap = new BinaryBitmap(new HybridBinarizer(new PlanarYUVLuminanceSource(data, rowStride, height, 0, 0, width, height, false)));
                final Result result = decoder.decodeWithState(bitmap);
                main.post(new Runnable() { @Override public void run() { offer(result.getText()); } });
            } catch (NotFoundException none) {
                // no code in this frame
            } catch (RuntimeException unreadable) {
                // a damaged frame or a code that does not decode: wait for the next
            } finally {
                decoder.reset();
                if (image != null) image.close();
            }
        }
    }

    /**
     * A texture view that keeps the camera's aspect ratio and turns the picture with the screen (the Camera2 sample's way). It is as wide as
     * its parent allows and no taller than {@code maxHeight}: when the height is the limit it gets narrower, so the whole frame the
     * reader decodes stays in view.
     */
    private static final class Preview extends TextureView {
        private final int maxHeight;
        private int ratioWidth, ratioHeight;

        Preview(Context context, int maxHeight) { super(context); this.maxHeight = maxHeight; }

        void setAspect(Size size) { ratioWidth = size.getWidth(); ratioHeight = size.getHeight(); requestLayout(); }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            boolean landscape = getResources().getConfiguration().orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE;
            float aspect; // width over height, as the screen shows it
            if (ratioWidth == 0 || ratioHeight == 0) aspect = landscape ? 4f / 3f : 3f / 4f; // before the camera says: the usual 4:3
            else aspect = landscape ? (float) ratioWidth / ratioHeight : (float) ratioHeight / ratioWidth; // upright swaps the sensor's sides
            int available = MeasureSpec.getSize(widthSpec);
            int height = Math.min(Math.round(available / aspect), maxHeight);
            setMeasuredDimension(Math.min(available, Math.round(height * aspect)), height);
        }

        void fit(Activity activity, Size size) {
            if (size == null || getWidth() == 0 || getHeight() == 0) return;
            android.view.Display display = android.os.Build.VERSION.SDK_INT >= 30 ? activity.getDisplay()
                    : activity.getWindowManager().getDefaultDisplay(); // Android 10 (the client's minSdk, D24): Activity.getDisplay is API 30
            int rotation = display == null ? Surface.ROTATION_0 : display.getRotation();
            Matrix matrix = new Matrix();
            RectF view = new RectF(0, 0, getWidth(), getHeight());
            RectF buffer = new RectF(0, 0, size.getHeight(), size.getWidth());
            float cx = view.centerX(), cy = view.centerY();
            if (rotation == Surface.ROTATION_90 || rotation == Surface.ROTATION_270) {
                buffer.offset(cx - buffer.centerX(), cy - buffer.centerY());
                matrix.setRectToRect(view, buffer, Matrix.ScaleToFit.FILL);
                float scale = Math.max((float) getHeight() / size.getHeight(), (float) getWidth() / size.getWidth());
                matrix.postScale(scale, scale, cx, cy);
                matrix.postRotate(90 * (rotation - 2), cx, cy);
            } else if (rotation == Surface.ROTATION_180) {
                matrix.postRotate(180, cx, cy);
            }
            setTransform(matrix);
        }
    }

    /**
     * The six boxes: drawn, never text, so the digits are on no accessibility node and in no dump (the field over them holds the real
     * text, masked). Three and three; the box to be filled next has the heavy ring while the field is focused; a refused code is red.
     */
    private static final class CodeBoxes extends View {
        private final android.graphics.Paint paint = new android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG);
        private final float maxBox, gap, group, height, radius, line, ring;
        private String digits = "";
        private boolean focused, error;

        CodeBoxes(Context context) {
            super(context);
            maxBox = Ui.dp(context, 48);
            gap = Ui.dp(context, 8);
            group = Ui.dp(context, 20);
            height = Ui.dp(context, 56);
            radius = Ui.dp(context, Ui.RADIUS_BUTTON);
            line = Ui.dp(context, 2);
            ring = Ui.dp(context, 3);
            paint.setTypeface(android.graphics.Typeface.DEFAULT_BOLD);
            paint.setTextAlign(android.graphics.Paint.Align.CENTER);
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        void setDigits(String value) { digits = value; invalidate(); }

        void setFocused(boolean value) { focused = value; invalidate(); }

        void setError(boolean value) { error = value; invalidate(); }

        @Override protected void onMeasure(int widthSpec, int heightSpec) { setMeasuredDimension(MeasureSpec.getSize(widthSpec), Math.round(height)); }

        @Override protected void onDraw(android.graphics.Canvas canvas) {
            float box = Math.min(maxBox, (getWidth() - 4 * gap - group) / CODE_LENGTH);
            float x = (getWidth() - (CODE_LENGTH * box + 4 * gap + group)) / 2f;
            float size = Math.min(android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP, 26, getResources().getDisplayMetrics()), box * 0.9f);
            paint.setTextSize(size);
            float baseline = height / 2f - (paint.ascent() + paint.descent()) / 2f;
            for (int i = 0; i < CODE_LENGTH; i++) {
                boolean next = focused && i == digits.length() && !error;
                float stroke = next ? ring : line;
                android.graphics.RectF rect = new android.graphics.RectF(x + stroke / 2, stroke / 2, x + box - stroke / 2, height - stroke / 2);
                paint.setStyle(android.graphics.Paint.Style.FILL);
                paint.setColor(Ui.SURFACE);
                canvas.drawRoundRect(rect, radius, radius, paint);
                paint.setStyle(android.graphics.Paint.Style.STROKE);
                paint.setStrokeWidth(stroke);
                paint.setColor(error ? Ui.BAD : next ? Ui.FOCUS : Ui.BORDER_STRONG);
                canvas.drawRoundRect(rect, radius, radius, paint);
                if (i < digits.length()) {
                    paint.setStyle(android.graphics.Paint.Style.FILL);
                    paint.setColor(error ? Ui.BAD : Ui.TEXT);
                    canvas.drawText(digits, i, i + 1, x + box / 2f, baseline, paint);
                }
                x += box + (i == CODE_LENGTH / 2 - 1 ? group : gap);
            }
        }
    }
}
