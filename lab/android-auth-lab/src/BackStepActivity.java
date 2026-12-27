package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.os.Build;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

/**
 * The one place that talks to Android's Back for a screen with steps inside it. A subclass overrides {@link #onBackStep} and calls {@link #backStep}
 * with whether Back means "the previous step" right now; nothing else.
 *
 * <p>Android 13 and later (API 33): an {@link OnBackInvokedCallback} is registered with the window's dispatcher only while a step exists and removed
 * at the screen's root, so there the system's own predictive back-to-home or back-to-previous-screen animation plays and a step shows the system's
 * in-app preview. The manifest enables it ({@code android:enableOnBackInvokedCallback="true"}). Android 10 to 12: no dispatcher, so
 * {@link #onBackPressed} asks the same {@link StepBack}. No AndroidX; the two paths share the one state.
 *
 * <p>Back closes an open keyboard first, as everywhere else on Android. From API 33 a step callback registered while the keyboard is
 * already up (typing into a search box makes "out of the search" a step) sits above the keyboard's own callback, so it checks the
 * keyboard itself (the Files screen cleared the search instead, Android 17 emulator, 25 November 2026; Android 11 was right).
 */
abstract class BackStepActivity extends Activity {
    private final StepBack back = new StepBack(new Runnable() { @Override public void run() { onBackStep(); } }, new StepBack.Change() {
        @Override public void changed(boolean active) { register(active); }
    });
    private OnBackInvokedCallback callback; // API 33 and later: set while a step exists

    /** What Back does while {@link #backStep} said true. */
    protected void onBackStep() { }

    /** Declares whether Back is an in-app step now; call it whenever that changes (or on every render). */
    protected final void backStep(boolean wanted) { back.active(wanted); }

    @Override public void onBackPressed() { // below API 33 only: from 33 the callback takes Back, and with none registered the system leaves the screen
        if (!back.handle()) super.onBackPressed();
    }

    @Override protected void onDestroy() {
        register(false);
        super.onDestroy();
    }

    private void register(boolean active) {
        if (Build.VERSION.SDK_INT < 33) return;
        OnBackInvokedDispatcher dispatcher = getOnBackInvokedDispatcher();
        if (active && callback == null) {
            callback = new OnBackInvokedCallback() { @Override public void onBackInvoked() { if (!closeKeyboard()) back.handle(); } };
            dispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
        } else if (!active && callback != null) {
            dispatcher.unregisterOnBackInvokedCallback(callback);
            callback = null;
        }
    }

    /** Closes the on-screen keyboard if it is showing; true if it was. API 33 and later only (the caller). */
    private boolean closeKeyboard() {
        android.view.View root = getWindow().getDecorView();
        android.view.WindowInsets insets = root.getRootWindowInsets();
        if (insets == null || !insets.isVisible(android.view.WindowInsets.Type.ime())) return false;
        android.view.WindowInsetsController controller = root.getWindowInsetsController();
        if (controller != null) controller.hide(android.view.WindowInsets.Type.ime());
        return true;
    }
}
